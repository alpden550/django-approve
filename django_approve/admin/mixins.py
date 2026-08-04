from collections import Counter
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from django.contrib import messages
from django.contrib.admin.actions import delete_selected
from django.contrib.admin.options import InlineModelAdmin
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Model
from django.db.models.fields.files import FileField
from django.forms.formsets import BaseFormSet
from django.forms.models import BaseInlineFormSet, _get_foreign_key
from django.http import HttpResponse, HttpResponseRedirect
from django.urls import reverse

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.fields import (
    get_m2m_fields,
    get_row_set_fields,
    get_tracked_fields,
    resolve_row_set_rel,
    tracks_create,
    tracks_delete,
)
from django_approve.files import discard_payload_files, stage_file_value
from django_approve.models import ChangeRequestField
from django_approve.registry import registry
from django_approve.serializers import (
    collect_row_changes,
    compute_payload_hash,
    format_change_rows,
    serialize_m2m_value,
    serialize_object,
    serialize_row_set,
    serialize_value,
)
from django_approve.services import build_create_instance
from django_approve.signals import emit_on_commit, request_created

_Base = object
if TYPE_CHECKING:
    from django.contrib import admin

    _Base = admin.ModelAdmin

INLINE_ON_CREATE_ERROR = (
    "Inline rows are not supported when creation requires approval: submit the object first, "
    "then add the rows once the create request is approved."
)


def _refuse_inline_rows_on_create(formset_class: type[BaseFormSet]) -> type[BaseFormSet]:
    """Wrap an add-form inline formset so filled rows fail validation instead of being lost.

    A diverted create writes no parent, so `save_related` never saves the rows and they have
    nowhere to go. Failing validation here re-renders the add form with the typed data still
    in it and files no request at all.
    """

    class CreateGuardFormSet(formset_class):
        def clean(self) -> None:
            super().clean()
            if self.has_changed():
                raise ValidationError(INLINE_ON_CREATE_ERROR)

    return CreateGuardFormSet


class ApprovalAdminMixin(_Base):
    """Diverts admin edits to tracked fields into pending `ChangeRequestField` rows.

    Only intercepts saves made through this admin; calling `.save()` directly
    from code bypasses the approval flow entirely.
    """

    change_form_template = "django_approve/target_change_form.html"

    @staticmethod
    def _pending_qs(obj: Model | None):
        if obj is None or obj.pk is None:
            return ChangeRequestField.objects.none()

        content_type = ContentType.objects.get_for_model(obj.__class__)
        return ChangeRequestField.objects.filter(
            content_type=content_type,
            object_id=obj.pk,
            status=ApprovalStatusChoices.PENDING,
        )

    def _locked_fields(self, obj: Model | None) -> set[str]:
        return set(self._pending_qs(obj).values_list("field_name", flat=True))

    def _locked_row_sets(self, obj: Model | None) -> set[str]:
        """Row-set field names (`rel.name`) with a pending request against `obj`."""
        if obj is None:
            return set()
        row_set_names = set(get_row_set_fields(obj.__class__))
        return self._locked_fields(obj) & row_set_names

    @staticmethod
    def _has_pending_parent_lock(field, parent_id) -> bool:
        related_model = field.related_model
        rel_name = field.remote_field.name  # pyrefly: ignore [missing-attribute]
        if rel_name not in get_row_set_fields(related_model):
            return False
        return ChangeRequestField.objects.filter(
            content_type=ContentType.objects.get_for_model(related_model),
            object_id=parent_id,
            field_name=rel_name,
            status=ApprovalStatusChoices.PENDING,
        ).exists()

    @classmethod
    def _has_pending_parent_row_set(cls, obj: Model | None) -> bool:
        """True if `obj` is a row-set child whose parent has a pending request covering it."""
        if obj is None or obj.pk is None:
            return False
        for field in obj.__class__._meta.fields:  # pyrefly: ignore [missing-attribute]
            if not field.is_relation or not field.many_to_one or field.related_model is None:
                continue
            parent_id = getattr(obj, field.attname)
            if parent_id is not None and cls._has_pending_parent_lock(field, parent_id):
                return True
        return False

    def _has_pending_delete(self, obj: Model | None) -> bool:
        if obj is None or obj.pk is None:
            return False
        return self._pending_qs(obj).filter(change_type=ChangeTypeChoices.DELETE).exists()

    def _has_pending_updates(self, obj: Model | None) -> bool:
        if obj is None or obj.pk is None:
            return False
        return self._pending_qs(obj).exclude(change_type=ChangeTypeChoices.DELETE).exists()

    def _pending_rows(self, obj: Model | None) -> list[dict[str, object]]:
        """Pending (non-delete) requests for `obj`, each as the rows the banner lists."""
        if obj is None:
            return []
        model = obj.__class__
        return [
            {
                "field_name": cr.field_name,
                "rows": format_change_rows(model, cr.field_name, cr.old_value, cr.new_value),
                "status": cr.get_status_display(),
                "requested_by": cr.requested_by,
            }
            for cr in self._pending_qs(obj).exclude(change_type=ChangeTypeChoices.DELETE)
        ]

    def _submit_button_context(self, obj: Model | None) -> dict[str, bool]:
        """Submit-row flags that hide the buttons the approval rules forbid for `obj`.

        A pending delete freezes the object (no save, no delete); pending field changes
        block deletion, so only the delete button is hidden. Empty otherwise.
        """
        if self._has_pending_delete(obj):
            return {
                "show_save": False,
                "show_save_and_continue": False,
                "show_save_and_add_another": False,
                "show_delete": False,
            }
        if self._has_pending_updates(obj):
            return {"show_delete": False}
        return {}

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if self._has_pending_delete(obj) or self._has_pending_parent_row_set(obj):
            frozen = [
                field.name
                for field in obj.__class__._meta.concrete_fields  # pyrefly: ignore [missing-attribute]
                if field.editable and not field.primary_key
            ]
            readonly += [name for name in frozen if name not in readonly]
            return tuple(readonly)
        # A row-set name (`rel.name`) locks the child inline, not a field of this form —
        # leaving it in would add a bogus readonly entry to the parent's own change form.
        row_set_names = set(get_row_set_fields(obj.__class__)) if obj is not None else set()
        locked = self._locked_fields(obj) - row_set_names
        readonly += [name for name in sorted(locked) if name not in readonly]
        return tuple(readonly)

    def save_model(self, request, obj, form, change) -> None:
        if not change:
            if self._tracks_create(obj.__class__):
                request._approval_diverted = True
                request._pending_create = (obj, form)
                return
            super().save_model(request, obj, form, change)
            return

        tracked = set(get_tracked_fields(model=obj.__class__))
        changed_tracked = [name for name in form.changed_data if name in tracked]
        if not changed_tracked:
            super().save_model(request, obj, form, change)
            return

        self._divert_tracked_fields(request, obj, form, changed_tracked)
        super().save_model(request, obj, form, change)

    def _divert_tracked_fields(self, request, obj, form, changed_tracked: list[str]) -> None:
        original = obj.__class__.objects.get(pk=obj.pk)
        request._diverted_field_names = set(changed_tracked)
        m2m_fields = set(get_m2m_fields(obj.__class__))

        submitted: list[str] = []
        conflicted: list[str] = []
        for name in changed_tracked:
            is_m2m = name in m2m_fields
            created = self._create_pending(request, obj, form, original, name)
            (submitted if created else conflicted).append(name)
            if is_m2m:
                # Keep the old set so `save_related`'s `form.save_m2m()` writes back a no-op.
                form.cleaned_data[name] = list(getattr(original, name).all())
            else:
                # Keep the old value so Django's save doesn't write the new one to the row.
                setattr(obj, name, getattr(original, name))

        if submitted:
            self.message_user(request, f"Submitted for approval: {', '.join(submitted)}")
        if conflicted:
            self.message_user(
                request,
                f"Already awaiting approval, not resubmitted: {', '.join(conflicted)}",
                level=messages.WARNING,
            )

    @staticmethod
    def _create_pending(request, obj, form, original, name: str) -> bool:
        """Create a pending request for one field; return False if one already exists.

        A pending request for this field may already exist (concurrent edit); the partial
        unique constraint rejects the duplicate. The insert runs in its own savepoint, so a
        conflict on one field doesn't poison the others or the admin transaction.
        """
        field = obj.__class__._meta.get_field(name)
        if name in get_m2m_fields(obj.__class__):
            old_value = serialize_m2m_value(getattr(original, name).all())
            new_value = serialize_m2m_value(form.cleaned_data[name])
        elif isinstance(field, FileField):
            old_value = serialize_value(obj.__class__, name, getattr(original, name))
            new_value = stage_file_value(field, obj, form.cleaned_data[name])
        else:
            old_value = serialize_value(obj.__class__, name, getattr(original, name))
            new_value = serialize_value(obj.__class__, name, form.cleaned_data[name])
        try:
            with transaction.atomic():
                change_request = ChangeRequestField.objects.create(
                    content_type=ContentType.objects.get_for_model(obj.__class__),
                    object_id=obj.pk,
                    field_name=name,
                    change_type=ChangeTypeChoices.UPDATE,
                    old_value=old_value,
                    new_value=new_value,
                    status=ApprovalStatusChoices.PENDING,
                    requested_by=request.user,
                )
        except IntegrityError:
            if isinstance(field, FileField) and new_value:
                field.storage.delete(new_value)  # pyrefly: ignore [bad-argument-type]
            return False
        emit_on_commit(request_created, change_request)
        return True

    @staticmethod
    def _tracks_create(model: type[Model]) -> bool:
        return registry.is_registered(model) and tracks_create(model)

    @staticmethod
    def _tracks_delete(model: type[Model]) -> bool:
        return registry.is_registered(model) and tracks_delete(model)

    @staticmethod
    def _row_set_names_by_child(model: type[Model]) -> dict[tuple[type[Model], str], str]:
        """Map (child model, FK field name) -> `rel.name`, for matching formsets to payload keys."""
        names: dict[tuple[type[Model], str], str] = {}
        for name in get_row_set_fields(model):
            rel = resolve_row_set_rel(model, name)
            if rel is not None:
                names[(rel.related_model, rel.field.name)] = name
        return names

    @classmethod
    def _row_set_formsets(cls, model: type[Model], formsets) -> Iterator[tuple[BaseInlineFormSet, str]]:
        """Yield each formset backing a row set of `model`, paired with that set's `rel.name`.

        A formset without `.fk` (generic inline) backs no row set, and neither does one
        whose child model and FK don't match a row set of `model`; both are skipped.
        """
        row_set_names = cls._row_set_names_by_child(model)
        for formset in formsets:
            fk = getattr(formset, "fk", None)
            if fk is None:
                continue
            name = row_set_names.get((formset.model, fk.name))
            if name is not None:
                yield formset, name

    @classmethod
    def _row_set_create_payload(cls, model: type[Model], formsets) -> dict[str, list[dict[str, Any]]]:
        """Collect every touched row, keyed by `rel.name`, for a create's payload.

        All rows go in regardless of `tracked_fields`: `track_create` already
        snapshots the object whole.
        """
        payload: dict[str, list[dict[str, Any]]] = {}
        for formset, name in cls._row_set_formsets(model, formsets):
            deleted_forms = set(formset.deleted_forms)
            rows = [
                row_form.instance
                for row_form in formset.forms
                if row_form.has_changed() and row_form not in deleted_forms
            ]
            payload[name] = serialize_row_set(
                formset.model,  # pyrefly: ignore [bad-argument-type]
                rows,
                fk_name=formset.fk.name,
            )
        return payload

    def _divert_create(self, request, obj, form, formsets) -> None:
        m2m_values = {
            name: form.cleaned_data[name] for name in get_m2m_fields(obj.__class__) if name in form.cleaned_data
        }
        payload = serialize_object(obj.__class__, obj, m2m_values=m2m_values)
        payload.update(self._row_set_create_payload(obj.__class__, formsets))
        try:
            build_create_instance(obj.__class__, payload)
        except (ValidationError, ObjectDoesNotExist) as exc:
            discard_payload_files(obj.__class__, payload)
            request._approval_error = True
            self.message_user(
                request,
                f"Cannot submit for approval: {exc}",
                level=messages.ERROR,
            )
            return
        try:
            with transaction.atomic():
                change_request = ChangeRequestField.objects.create(
                    content_type=ContentType.objects.get_for_model(obj.__class__),
                    object_id=None,
                    field_name="",
                    change_type=ChangeTypeChoices.CREATE,
                    payload=payload,
                    payload_hash=compute_payload_hash(payload),
                    status=ApprovalStatusChoices.PENDING,
                    requested_by=request.user,
                )
        except IntegrityError:
            discard_payload_files(obj.__class__, payload)
            self.message_user(
                request,
                "An identical creation is already awaiting approval.",
                level=messages.WARNING,
            )
            return
        emit_on_commit(request_created, change_request)
        self.message_user(request, f"Submitted for approval (create): {obj.__class__.__name__}")

    def _create_delete_request(self, request, obj) -> bool:
        """Create a pending delete request for one object; return False if one already exists.

        Reuses the per-object pending lock `(content_type, object_id, field_name="")` so a
        second delete of the same object hits the unique constraint. The insert runs in its own
        savepoint so a conflict on one object does not poison a bulk run or the admin transaction.
        """
        try:
            with transaction.atomic():
                change_request = ChangeRequestField.objects.create(
                    content_type=ContentType.objects.get_for_model(obj.__class__),
                    object_id=obj.pk,
                    field_name="",
                    change_type=ChangeTypeChoices.DELETE,
                    payload=serialize_object(obj.__class__, obj),
                    payload_hash=None,
                    status=ApprovalStatusChoices.PENDING,
                    requested_by=request.user,
                )
        except IntegrityError:
            return False
        emit_on_commit(request_created, change_request)
        return True

    def delete_model(self, request, obj) -> None:
        if not self._tracks_delete(obj.__class__):
            super().delete_model(request, obj)
            return

        request._approval_diverted = True
        if self._has_pending_updates(obj):
            self.message_user(
                request,
                "Cannot delete: this object has field changes awaiting approval.",
                level=messages.WARNING,
            )
            return
        if self._create_delete_request(request, obj):
            self.message_user(request, f"Submitted for approval (delete): {obj.__class__.__name__}")
        else:
            self.message_user(
                request,
                "An identical deletion is already awaiting approval.",
                level=messages.WARNING,
            )

    def response_delete(self, request, obj_display, obj_id):
        if getattr(request, "_approval_diverted", False):
            url_name = f"{self.admin_site.name}:{self.model._meta.app_label}_{self.model._meta.model_name}_changelist"
            return HttpResponseRedirect(reverse(url_name))
        return super().response_delete(request, obj_display, obj_id)

    def _delete_selected_for_approval(self, request, queryset) -> HttpResponse | None:
        """Divert the bulk "delete selected" action to per-object approval requests.

        On the first POST (no `post` flag) defers to Django's `delete_selected` to render the
        standard confirmation page. On the confirmed POST it creates one delete request per object,
        deletes nothing, and emits a single message instead of the built-in "Successfully deleted".

        Returns:
            Django's confirmation `TemplateResponse` on the unconfirmed POST, otherwise None so
            the admin redirects back to the changelist.
        """
        if not request.POST.get("post"):
            return delete_selected(self, request, queryset)

        request._approval_diverted = True
        outcomes = Counter(self._file_bulk_delete(request, obj) for obj in queryset)

        message = f"Submitted {outcomes['submitted']} for deletion approval"
        if outcomes["skipped"]:
            message += f"; skipped {outcomes['skipped']} (already pending)"
        if outcomes["blocked"]:
            message += f"; blocked {outcomes['blocked']} (field changes awaiting approval)"
        self.message_user(request, message)
        return None

    def _file_bulk_delete(self, request, obj) -> str:
        if self._has_pending_updates(obj):
            return "blocked"
        if self._create_delete_request(request, obj):
            return "submitted"
        return "skipped"

    _DELETE_ACTION_DESCRIPTION = "Delete selected (requires approval)"

    def get_actions(self, request):
        actions = super().get_actions(request)
        gated = self._tracks_delete(self.model)
        if gated and "delete_selected" in actions:
            actions["delete_selected"] = (  # pyrefly: ignore [unsupported-operation]
                type(self)._delete_selected_for_approval,
                "delete_selected",
                self._DELETE_ACTION_DESCRIPTION,
            )
        return actions

    @staticmethod
    def _inline_fk_name(inline: InlineModelAdmin) -> str | None:
        fk = _get_foreign_key(inline.parent_model, inline.model, fk_name=inline.fk_name, can_fail=True)
        return fk.name if fk is not None else None

    @staticmethod
    def _freeze_inline(inline: InlineModelAdmin) -> None:
        """Make an inline's formset readonly: no new rows, no deletions, fields shown but not editable."""
        inline.can_delete = False
        inline.max_num = 0
        inline.extra = 0
        inline.readonly_fields = [  # pyrefly: ignore [read-only]
            field.name
            for field in inline.model._meta.fields  # pyrefly: ignore [missing-attribute]
            if field.editable and not field.primary_key
        ]

    def get_formsets_with_inlines(
        self,
        request,
        obj: Model | None = None,
    ) -> Iterator[tuple[type[BaseFormSet], InlineModelAdmin]]:
        diverts_create = obj is None and self._tracks_create(self.model)
        locked = self._locked_row_sets(obj)
        row_set_names = self._row_set_names_by_child(self.model)

        for inline in self.get_inline_instances(request, obj):
            fk_name = self._inline_fk_name(inline)
            row_set_name = row_set_names.get((inline.model, fk_name)) if fk_name is not None else None
            if row_set_name is not None and row_set_name in locked:
                self._freeze_inline(inline)

            formset_class = inline.get_formset(request, obj)
            refuses = diverts_create and row_set_name is None
            yield (_refuse_inline_rows_on_create(formset_class) if refuses else formset_class), inline

    @staticmethod
    def _create_row_set_pending(request, obj, name: str, old_value, new_value) -> bool:
        """Create a pending request for one touched row set; return False if one already exists.

        Same per-object pending lock as `_create_pending`, keyed by `field_name = rel.name`.
        """
        try:
            with transaction.atomic():
                change_request = ChangeRequestField.objects.create(
                    content_type=ContentType.objects.get_for_model(obj.__class__),
                    object_id=obj.pk,
                    field_name=name,
                    change_type=ChangeTypeChoices.UPDATE,
                    old_value=old_value,
                    new_value=new_value,
                    status=ApprovalStatusChoices.PENDING,
                    requested_by=request.user,
                )
        except IntegrityError:
            return False
        emit_on_commit(request_created, change_request)
        return True

    def _divert_one_row_set(self, request, obj, formset, name: str) -> bool | None:
        """File a pending request for one touched row set; None if nothing on it was touched."""
        fk = formset.fk
        touched = collect_row_changes(formset)
        if not any(touched.values()):
            return None
        current_rows = formset.model._default_manager.filter(**{fk.name: obj.pk})
        old_value = serialize_row_set(formset.model, current_rows, fk_name=fk.name)
        return self._create_row_set_pending(request, obj, name, old_value, touched)

    def _message_row_set_outcome(self, request, submitted: list[str], conflicted: list[str]) -> None:
        if submitted:
            self.message_user(request, f"Submitted for approval: {', '.join(submitted)}")
        if conflicted:
            self.message_user(
                request,
                f"Already awaiting approval, not resubmitted: {', '.join(conflicted)}",
                level=messages.WARNING,
            )

    def _divert_row_sets(self, request, form, formsets) -> set[BaseInlineFormSet]:
        """Divert every touched, tracked row-set formset to a pending request.

        An untracked row set, or a tracked one nothing was touched on, is left for
        `save_formset` to write straight to the database. Returns the formsets that
        were diverted, so `save_formset` can skip re-persisting them directly.
        """
        obj = form.instance
        tracked = set(get_tracked_fields(obj.__class__))

        diverted: set[BaseInlineFormSet] = set()
        submitted: list[str] = []
        conflicted: list[str] = []
        for formset, name in self._row_set_formsets(obj.__class__, formsets):
            if name not in tracked:
                continue
            created = self._divert_one_row_set(request, obj, formset, name)
            if created is None:
                continue
            diverted.add(formset)
            (submitted if created else conflicted).append(name)

        self._message_row_set_outcome(request, submitted, conflicted)
        return diverted

    def save_related(self, request, form, formsets, change) -> None:
        if getattr(request, "_approval_diverted", False):
            pending_create = getattr(request, "_pending_create", None)
            if pending_create is not None:
                obj, create_form = pending_create
                self._divert_create(request, obj, create_form, formsets)
            return
        if change:
            request._diverted_row_set_formsets = self._divert_row_sets(request, form, formsets)
        super().save_related(request, form, formsets, change)

    def save_formset(self, request, form, formset, change) -> None:
        if formset in getattr(request, "_diverted_row_set_formsets", ()):
            return
        super().save_formset(request, form, formset, change)

    def log_addition(self, request, obj, message):  # pyrefly: ignore [bad-override]
        if getattr(request, "_approval_diverted", False):
            return None
        return super().log_addition(request, obj, message)

    def log_deletions(self, request, queryset):  # pyrefly: ignore [bad-override]
        if self._tracks_delete(self.model):
            return None
        return super().log_deletions(request, queryset)

    def log_change(self, request, obj, message):  # pyrefly: ignore [bad-override]
        # An empty message here means everything was diverted; Django would otherwise log
        # its "No fields changed." fallback for an object that was not touched.
        diverted = getattr(request, "_diverted_field_names", None) or getattr(
            request, "_diverted_row_set_formsets", None
        )
        if diverted and not message:
            return None
        return super().log_change(request, obj, message)

    def construct_change_message(
        self,
        request,
        form,
        formsets,
        add=False,  # noqa: FBT002
    ):  # pyrefly: ignore [bad-override]
        if getattr(request, "_approval_diverted", False):
            return []

        # A diverted formset still holds the submitted rows, so Django's builder would log
        # additions and deletions that were only filed for approval, never written.
        diverted_formsets = getattr(request, "_diverted_row_set_formsets", None)
        if diverted_formsets:
            formsets = [formset for formset in formsets if formset not in diverted_formsets]

        diverted = getattr(request, "_diverted_field_names", None)
        if add or not diverted:
            return super().construct_change_message(request, form, formsets, add)

        original_changed_data = form.changed_data
        form.changed_data = [name for name in original_changed_data if name not in diverted]
        try:
            return super().construct_change_message(request, form, formsets, add)
        finally:
            form.changed_data = original_changed_data

    def response_add(self, request, obj, post_url_continue=None):
        if getattr(request, "_approval_diverted", False):
            if getattr(request, "_approval_error", False):
                return HttpResponseRedirect(request.path)
            url_name = f"{self.admin_site.name}:{obj._meta.app_label}_{obj._meta.model_name}_changelist"
            return HttpResponseRedirect(reverse(url_name))
        return super().response_add(request, obj, post_url_continue=post_url_continue)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        extra_context = extra_context or {}
        obj = self.get_object(request, object_id)
        extra_context["approval_pending"] = self._pending_rows(obj)
        extra_context["approval_pending_delete"] = self._has_pending_delete(obj)
        extra_context.update(self._submit_button_context(obj))
        return super().change_view(request, object_id, form_url, extra_context)

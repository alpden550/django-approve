from collections import Counter

from django.contrib import admin, messages
from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet, Value
from django.db.models.functions import Coalesce
from django.forms import ModelForm
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils import timezone

from django_approve.admin.dashboard import QueueDashboard
from django_approve.admin.filters import TargetModelFilter
from django_approve.config import conf
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError, SelfApprovalError
from django_approve.models.change_request import ChangeRequestField
from django_approve.serializers import (
    describe_change,
    nonempty_items,
    resolve_display_value,
)
from django_approve.services import apply_change
from django_approve.signals import (
    emit_on_commit,
    request_approved,
    request_cancelled,
    request_rejected,
)


@admin.register(ChangeRequestField)
class ChangeRequestFieldAdmin(admin.ModelAdmin):
    list_display = (
        "content_type__model",
        "target",
        "change_type",
        "status",
        "assignee",
        "summary",
        "field_name",
        "old_value",
        "new_value",
        "requested_by",
        "approved_by",
    )
    list_filter = ("status", "change_type", "assignee", TargetModelFilter, ("created", admin.DateFieldListFilter))
    readonly_fields = (
        "created",
        "content_type",
        "object_id",
        "target",
        "field_name",
        "change_type",
        "old_value",
        "new_value",
        "payload",
        "payload_hash",
        "requested_by",
        "approved_by",
        "assignee",
    )
    actions = ("approve", "reject", "claim", "release")
    list_select_related = ("content_type", "requested_by", "approved_by", "assignee")
    change_form_template = "django_approve/changerequest_change_form.html"
    change_list_template = "django_approve/changerequest_change_list.html"
    dashboard_class = QueueDashboard

    class Media:
        css = {"all": ("django_approve/change_request.css",)}  # noqa: RUF012

    _META_FIELDS = (
        "content_type",
        "object_id",
        "target",
        "change_type",
        "requested_by",
        "assignee",
        "approved_by",
        "created",
    )
    _PAYLOAD_CHANGE_TYPES = (ChangeTypeChoices.CREATE, ChangeTypeChoices.DELETE)
    _SUMMARY_MAX_LEN = 80

    def get_queryset(self, request: HttpRequest) -> QuerySet[ChangeRequestField]:
        return super().get_queryset(request).prefetch_related("target")

    def get_urls(self) -> list[URLPattern]:
        dashboard = self.admin_site.admin_view(self.dashboard_view)
        return [
            path("dashboard/", dashboard, name="django_approve_changerequestfield_dashboard"),
            *super().get_urls(),
        ]

    def dashboard_view(self, request: HttpRequest) -> TemplateResponse:
        if not self.has_view_permission(request):
            raise PermissionDenied
        return TemplateResponse(request, "django_approve/queue_dashboard.html", self._dashboard_context(request))

    def _dashboard_context(self, request: HttpRequest) -> dict[str, object]:
        dashboard = self.dashboard_class(request.user)  # pyrefly: ignore [bad-argument-type]
        total, *tiles = dashboard.tiles()
        return {
            **self.admin_site.each_context(request),
            "title": "Review queue",
            "opts": self.opts,
            "total": total,
            "tiles": tiles,
            "composition": dashboard.composition(),
            "trend": dashboard.trend(),
            "trend_days": dashboard.TREND_DAYS,
            "oldest": dashboard.oldest(),
            "is_empty": not total["count"],
            "arrivals": dashboard.arrivals(),
            "needs_attention": dashboard.needs_attention(),
            "attention_note": f"waiting over {dashboard.attention_after()} days",
            "mine": dashboard.mine(),
            "throughput": dashboard.throughput(),
            "by_assignee": dashboard.by_assignee(),
            "by_target_model": dashboard.by_target_model(),
            "by_age": dashboard.by_age(),
            "changelist_url": reverse("admin:django_approve_changerequestfield_changelist"),
        }

    def get_fieldsets(self, request, obj=None):
        if obj is not None and obj.change_type in self._PAYLOAD_CHANGE_TYPES:
            return (
                (None, {"fields": ("status", "decision_note")}),
                ("Request", {"fields": self._META_FIELDS}),
                ("Raw payload", {"classes": ("collapse",), "fields": ("payload", "payload_hash")}),
            )
        return (
            (None, {"fields": ("status", "decision_note")}),
            ("Request", {"fields": self._META_FIELDS}),
        )

    @staticmethod
    def _status_context(obj: ChangeRequestField) -> dict[str, object]:
        """Lets the card headline say what happened instead of always promising approval."""
        return {"is_pending": obj.is_pending, "status_label": obj.status_label}

    @staticmethod
    def _payload_context(obj: ChangeRequestField | None) -> dict[str, object]:
        if obj is None or obj.change_type not in ChangeRequestFieldAdmin._PAYLOAD_CHANGE_TYPES or not obj.payload:
            return {}
        model_cls = obj.target_model
        model = obj.content_type.name if obj.content_type else "object"
        items = [(name, resolve_display_value(model_cls, name, value)) for name, value in nonempty_items(obj.payload)]
        return {
            "payload_items": items,
            "payload_model": model,
            "payload_is_delete": obj.change_type == ChangeTypeChoices.DELETE,
            **ChangeRequestFieldAdmin._status_context(obj),
        }

    @staticmethod
    def _update_context(obj: ChangeRequestField | None) -> dict[str, object]:
        if obj is None or obj.change_type != ChangeTypeChoices.UPDATE:
            return {}
        model_cls = obj.target_model
        return {
            "update_field": obj.field_name,
            "update_old": resolve_display_value(model_cls, obj.field_name, obj.old_value),
            "update_new": resolve_display_value(model_cls, obj.field_name, obj.new_value),
            **ChangeRequestFieldAdmin._status_context(obj),
        }

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        extra_context = {**(extra_context or {}), **self._payload_context(obj), **self._update_context(obj)}
        return super().change_view(request, object_id, form_url, extra_context)

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    @staticmethod
    def _allowed_statuses(obj: ChangeRequestField, user: AbstractBaseUser) -> list[tuple[str, str]]:
        """Status choices selectable in the form for the given user.

        A terminal request is locked to its current status. For a `pending`
        request: `rejected` is the reviewer's verb (hidden from the author,
        whose withdrawal verb is `cancelled`); `approved` is also hidden from
        the author while four-eyes is on; `cancelled` is hidden from reviewers.
        `deleted` is system-only and never offered.
        """
        if obj.status != ApprovalStatusChoices.PENDING:
            return [(obj.status, ApprovalStatusChoices(obj.status).label)]

        excluded = {ApprovalStatusChoices.DELETED.value}
        is_author = obj.requested_by_id == user.pk  # pyrefly: ignore [missing-attribute]
        if is_author:
            excluded.add(ApprovalStatusChoices.REJECTED.value)
            if conf.REQUIRE_DIFFERENT_USER:
                excluded.add(ApprovalStatusChoices.APPROVED.value)
        else:
            excluded.add(ApprovalStatusChoices.CANCELLED.value)

        return [choice for choice in ApprovalStatusChoices.choices if choice[0] not in excluded]

    @admin.display(description="Summary")
    def summary(self, obj: ChangeRequestField) -> str:
        text = describe_change(obj)
        if len(text) <= self._SUMMARY_MAX_LEN:
            return text
        return f"{text[: self._SUMMARY_MAX_LEN - 3]}…"

    def get_form(self, request, obj=None, change=False, **kwargs):  # noqa: FBT002
        form_class = super().get_form(request, obj, change=change, **kwargs)
        if obj is None:
            return form_class
        return self._restrict_decision(form_class, self._allowed_statuses(obj, request.user))

    @staticmethod
    def _restrict_decision(form_class: type[ModelForm], allowed: list[tuple[str, str]]) -> type[ModelForm]:
        """Narrow the status choices to `allowed` and demand a reason on reject.

        Both are skipped when the field in question is absent, which is how a
        terminal request arrives here: everything on it is readonly.
        """

        class RestrictedStatusForm(form_class):
            def __init__(self, *args, **inner_kwargs):
                super().__init__(*args, **inner_kwargs)
                if "status" in self.fields:
                    self.fields["status"].choices = allowed  # pyrefly: ignore [missing-attribute]

            def clean(self):
                cleaned = super().clean() or {}
                if (
                    "decision_note" in self.fields
                    and cleaned.get("status") == ApprovalStatusChoices.REJECTED
                    and not cleaned.get("decision_note")
                ):
                    self.add_error("decision_note", "A reason is required to reject.")
                return cleaned

        return RestrictedStatusForm

    def get_readonly_fields(self, request, obj=None):
        """A terminal request is history: nothing on it stays editable, the decision included."""
        base = super().get_readonly_fields(request, obj)
        if obj is not None and obj.stored_status() not in (None, ApprovalStatusChoices.PENDING):
            return (*base, "decision_note", "status")
        return base

    @staticmethod
    def _is_withdrawal(obj: ChangeRequestField, form) -> bool:
        """The author's `cancelled` withdraws their own request — the lock governs decisions, not withdrawal."""
        return "status" in form.changed_data and obj.status == ApprovalStatusChoices.CANCELLED

    @staticmethod
    def _decidable_under_lock(obj: ChangeRequestField, user: AbstractBaseUser) -> bool:
        """Re-read the row under `select_for_update` so the claim check cannot race a concurrent claim."""
        stored = ChangeRequestField.objects.select_for_update().filter(pk=obj.pk).first()
        return stored is None or stored.can_be_decided_by(user)

    def _save_and_emit(self, request: HttpRequest, obj: ChangeRequestField, form, change) -> None:
        super().save_model(request, obj, form, change)
        self._emit_status_change(obj)

    def save_model(self, request, obj, form, change) -> None:
        if self._is_withdrawal(obj, form):
            obj.approved_by = request.user
            self._save_and_emit(request, obj, form, change)
            return

        with transaction.atomic():
            if not self._decidable_under_lock(obj, request.user):  # pyrefly: ignore [bad-argument-type]
                self.message_user(request, "This request is claimed by another reviewer.", level=messages.ERROR)
                return
            if "status" not in form.changed_data:
                super().save_model(request, obj, form, change)
                return

            self._claim_for(obj, request.user)  # pyrefly: ignore [bad-argument-type]
            if not self._apply_if_approved(request, obj):
                return
            self._save_and_emit(request, obj, form, change)

    @staticmethod
    def _claim_for(obj: ChangeRequestField, reviewer: AbstractBaseUser) -> list[str]:
        """Claim `obj` for `reviewer` when it is unclaimed and attribute the decision to them.

        Args:
            obj: The request being decided; mutated in place.
            reviewer: The user making the decision.

        Returns:
            The field names to pass to `save(update_fields=...)`, so a bulk path persists
            the claim only when one was actually taken.
        """
        fields = ["status", "approved_by", "updated"]
        obj.approved_by = reviewer  # pyrefly: ignore [bad-assignment]
        if obj.assignee_id is None:  # pyrefly: ignore [missing-attribute]
            obj.assignee = reviewer  # pyrefly: ignore [bad-assignment]
            fields.append("assignee")
        return fields

    def _apply_if_approved(self, request: HttpRequest, obj: ChangeRequestField) -> bool:
        """Apply the change when the decision is `approved`; message and fail on conflict/self-approval."""
        if obj.status != ApprovalStatusChoices.APPROVED:
            return True
        try:
            apply_change(change_request=obj, reviewer=request.user)  # pyrefly: ignore [bad-argument-type]
        except (ConflictError, SelfApprovalError) as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
            return False
        return True

    @staticmethod
    def _emit_status_change(change_request: ChangeRequestField) -> None:
        match change_request.status:
            case ApprovalStatusChoices.APPROVED:
                emit_on_commit(request_approved, change_request)
            case ApprovalStatusChoices.REJECTED:
                emit_on_commit(request_rejected, change_request)
            case ApprovalStatusChoices.CANCELLED:
                emit_on_commit(request_cancelled, change_request)

    @staticmethod
    def _apply_one(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> str:
        try:
            with transaction.atomic():
                if not ChangeRequestFieldAdmin._decidable_under_lock(change_request, reviewer):
                    return "locked"
                apply_change(change_request=change_request, reviewer=reviewer)
                change_request.status = ApprovalStatusChoices.APPROVED
                updated_fields = ChangeRequestFieldAdmin._claim_for(change_request, reviewer)
                change_request.save(update_fields=updated_fields)
                emit_on_commit(request_approved, change_request)
        except ConflictError:
            return "conflict"
        except SelfApprovalError:
            return "blocked"
        return "applied"

    @admin.action(description="Approve selected change requests")
    def approve(self, request: HttpRequest, queryset: QuerySet[ChangeRequestField]) -> None:
        outcomes = Counter(
            self._apply_one(change_request, request.user)  # pyrefly: ignore [bad-argument-type]
            for change_request in queryset.filter(status=ApprovalStatusChoices.PENDING)
        )
        msg = f"Approved & applied: {outcomes['applied']}"
        if outcomes["conflict"]:
            msg += f"; skipped (conflict): {outcomes['conflict']}"
        if outcomes["blocked"]:
            msg += f"; skipped (self-approval): {outcomes['blocked']}"
        if outcomes["locked"]:
            msg += f"; skipped (claimed by another reviewer): {outcomes['locked']}"
        self.message_user(request, msg)

    @admin.action(description="Claim selected change requests")
    def claim(self, request: HttpRequest, queryset: QuerySet[ChangeRequestField]) -> None:
        claimable = queryset.filter(status=ApprovalStatusChoices.PENDING, assignee__isnull=True)
        updated = claimable.update(assignee=request.user, updated=timezone.now())
        self.message_user(request, f"Claimed: {updated}")

    @admin.action(description="Release selected change requests")
    def release(self, request: HttpRequest, queryset: QuerySet[ChangeRequestField]) -> None:
        releasable = queryset.filter(status=ApprovalStatusChoices.PENDING)
        if not request.user.is_superuser:  # pyrefly: ignore [missing-attribute]
            releasable = releasable.filter(assignee=request.user)
        updated = releasable.update(assignee=None, updated=timezone.now())
        self.message_user(request, f"Released: {updated}")

    def _apply_reject(self, request: HttpRequest, ids: list[int], note: str) -> tuple[int, int]:
        """Reject every selected request the reviewer may decide, claiming the unclaimed ones.

        Returns:
            How many requests were rejected, and how many were left alone because another
            reviewer holds them.
        """
        with transaction.atomic():
            locked = list(
                ChangeRequestField.objects.select_for_update().filter(
                    pk__in=ids,
                    status=ApprovalStatusChoices.PENDING,
                )
            )
            allowed = [
                change_request
                for change_request in locked
                if change_request.can_be_decided_by(request.user)  # pyrefly: ignore [bad-argument-type]
            ]
            unclaimed = {
                change_request.pk
                for change_request in allowed
                if change_request.assignee_id is None  # pyrefly: ignore [missing-attribute]
            }
            ChangeRequestField.objects.filter(pk__in=[change_request.pk for change_request in allowed]).update(
                status=ApprovalStatusChoices.REJECTED,
                approved_by=request.user,
                decision_note=note,
                assignee=Coalesce("assignee", Value(request.user.pk)),
                updated=timezone.now(),
            )
            for change_request in allowed:
                change_request.status = ApprovalStatusChoices.REJECTED
                change_request.approved_by = request.user  # pyrefly: ignore [bad-assignment]
                change_request.decision_note = note
                if change_request.pk in unclaimed:
                    change_request.assignee = request.user  # pyrefly: ignore [bad-assignment]
                emit_on_commit(request_rejected, change_request)
        return len(allowed), len(locked) - len(allowed)

    def _reject_confirmation(
        self,
        request: HttpRequest,
        queryset: QuerySet[ChangeRequestField],
        error: str = "",
    ) -> TemplateResponse:
        context = {
            **self.admin_site.each_context(request),
            "title": "Reject change requests",
            "queryset": queryset,
            "decision_note": request.POST.get("decision_note", ""),
            "error": error,
        }
        return TemplateResponse(request, "django_approve/reject_confirmation.html", context)

    @admin.action(description="Reject selected change requests")
    def reject(self, request: HttpRequest, queryset: QuerySet[ChangeRequestField]) -> TemplateResponse | None:
        pending = queryset.filter(status=ApprovalStatusChoices.PENDING)
        if not request.POST.get("confirm_reject"):
            return self._reject_confirmation(request, pending)

        note = request.POST.get("decision_note", "").strip()
        if not note:
            return self._reject_confirmation(request, pending, error="A reason is required to reject.")

        rejected, skipped = self._apply_reject(request, list(pending.values_list("pk", flat=True)), note)
        msg = f"Rejected: {rejected}"
        if skipped:
            msg += f"; skipped (claimed by another reviewer): {skipped}"
        self.message_user(request, msg)
        return None

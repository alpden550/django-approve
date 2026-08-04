from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, models, transaction
from django.utils.text import capfirst

from django_approve.config import conf
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError, SelfApprovalError
from django_approve.fields import (
    get_row_set_fields,
    is_row_set_rel,
    resolve_row_set_rel,
)
from django_approve.serializers import (
    deserialize_m2m,
    deserialize_object,
    deserialize_value,
    serialize_m2m_value,
    serialize_row,
    serialize_value,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser
    from django.db.models.fields.reverse_related import ManyToOneRel

    from django_approve.models import ChangeRequestField


def _log_target_action(
    change_request: ChangeRequestField,
    obj: models.Model,
    action_flag: int,
    change_message: list[dict[str, Any]] | str,
) -> None:
    """Record a target admin `LogEntry`, attributed to the requester.

    The `apply_*` functions write the target directly, bypassing the target
    `ModelAdmin`'s own `log_addition` / `log_change` / `log_deletions`, so its
    admin history would otherwise miss changes applied through approval. The
    entry is credited to `requested_by` (the maker), not the reviewer. Skipped
    when the requester's account is gone, since `requested_by` is `SET_NULL`.
    """
    user_id = change_request.requested_by_id  # pyrefly: ignore [missing-attribute]
    if user_id is None:
        return

    LogEntry.objects.log_actions(
        user_id=user_id,
        queryset=[obj],
        action_flag=action_flag,
        change_message=change_message,
        single_object=True,
    )


def _lock_target(target_cls: type[models.Model], object_id: int | None, field_name: str) -> models.Model:
    try:
        return target_cls.objects.select_for_update().get(pk=object_id)
    except ObjectDoesNotExist as exc:
        msg = f"Target of field '{field_name}' no longer exists." if field_name else "Target object no longer exists."
        raise ConflictError(msg) from exc


def _guard(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> None:
    persisted_status = (
        type(change_request)
        .objects.select_for_update()
        .filter(pk=change_request.pk)
        .values_list("status", flat=True)
        .first()
    )
    if persisted_status != ApprovalStatusChoices.PENDING:
        msg = f"Change request {change_request.pk} is no longer pending."
        raise ConflictError(msg)

    requester_id = change_request.requested_by_id  # pyrefly: ignore [missing-attribute]
    if conf.REQUIRE_DIFFERENT_USER and requester_id == reviewer.pk:
        msg = f"Change request {change_request.pk} cannot be approved by its own requester."
        raise SelfApprovalError(msg)


def _apply_m2m_field(change_request: ChangeRequestField, obj: models.Model, field: models.Field[Any, Any]) -> None:
    current = serialize_m2m_value(getattr(obj, field.name).all())
    if current != change_request.old_value:
        msg = f"Field '{field.name}' changed since the request was made."
        raise ConflictError(msg)

    try:
        related = deserialize_m2m(type(obj), {field.name: change_request.new_value})
    except ObjectDoesNotExist as exc:
        msg = f"Field '{field.name}' references a target that no longer exists."
        raise ConflictError(msg) from exc

    getattr(obj, field.name).set(related.get(field.name, []))
    _log_target_action(change_request, obj, CHANGE, [{"changed": {"fields": [capfirst(field.verbose_name)]}}])


def _touched_row_pks(new_value: dict[str, Any]) -> set[Any]:
    return {row["pk"] for row in new_value.get("changed", [])} | set(new_value.get("removed", []))


def _deserialize_row(child_model: type[models.Model], row: dict[str, Any]) -> dict[str, Any]:
    return deserialize_object(child_model, {name: value for name, value in row.items() if name != "pk"})


def _guard_row_set_conflicts(
    rel: ManyToOneRel,
    old_rows: dict[Any, dict[str, Any]],
    touched_instances: dict[Any, models.Model],
    touched_pks: set[Any],
) -> None:
    for pk in touched_pks:
        instance = touched_instances.get(pk)
        current = serialize_row(rel.related_model, instance, fk_name=rel.field.name) if instance is not None else None
        if current != old_rows.get(pk):
            msg = f"Row {pk} of '{rel.name}' changed since the request was made."
            raise ConflictError(msg)


def _apply_touched_rows(
    rel: ManyToOneRel,
    obj: models.Model,
    touched_instances: dict[Any, models.Model],
    new_value: dict[str, Any],
) -> None:
    child_model = rel.related_model
    fk_name = rel.field.name

    for pk in new_value.get("removed", []):
        touched_instances[pk].delete()

    for row in new_value.get("changed", []):
        instance = touched_instances[row["pk"]]
        for name, value in _deserialize_row(child_model, row).items():
            setattr(instance, name, value)
        instance.full_clean(exclude=[fk_name])
        instance.save()

    create_rows(obj, rel, new_value.get("added", []))


def apply_row_set(change_request: ChangeRequestField, obj: models.Model, rel: ManyToOneRel) -> None:
    """Apply a row set's touched rows: create the added, update the changed, delete the removed.

    The conflict check only looks at touched rows (`new_value`'s `changed`/`removed` pks) against
    their `old_value` snapshot — an untouched row edited by someone else since the request was
    made isn't a conflict.
    """
    old_rows = {row["pk"]: row for row in (change_request.old_value or []) if "pk" in row}
    new_value: dict[str, Any] = change_request.new_value or {}
    touched_pks = _touched_row_pks(new_value)

    touched_instances = {
        instance.pk: instance
        for instance in rel.related_model._default_manager.select_for_update().filter(
            pk__in=touched_pks,
            **{rel.field.name: obj.pk},
        )
    }
    _guard_row_set_conflicts(rel, old_rows, touched_instances, touched_pks)

    try:
        _apply_touched_rows(rel, obj, touched_instances, new_value)
    except ObjectDoesNotExist as exc:
        msg = f"Row set '{rel.name}' references a target that no longer exists."
        raise ConflictError(msg) from exc
    except (ValidationError, IntegrityError) as exc:
        msg = f"Row set '{rel.name}' could not be applied: {exc}"
        raise ConflictError(msg) from exc

    _log_target_action(change_request, obj, CHANGE, [{"changed": {"fields": [capfirst(rel.name)]}}])


@transaction.atomic
def apply_field(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> None:
    _guard(change_request, reviewer)

    target_cls = change_request.content_type.model_class()  # pyrefly: ignore [missing-attribute]
    obj = _lock_target(target_cls, change_request.object_id, change_request.field_name)

    field = target_cls._meta.get_field(change_request.field_name)
    if is_row_set_rel(field):
        apply_row_set(change_request, obj, field)
        return
    if field.many_to_many:
        _apply_m2m_field(change_request, obj, field)
        return

    attr = field.attname if field.is_relation else field.name

    current = serialize_value(target_cls, field.name, getattr(obj, attr))
    if current != change_request.old_value:
        msg = f"Field '{field.name}' changed since the request was made."
        raise ConflictError(msg)

    try:
        value = deserialize_value(target_cls, change_request.field_name, change_request.new_value)
    except ObjectDoesNotExist as exc:
        msg = f"Field '{field.name}' references a target that no longer exists."
        raise ConflictError(msg) from exc
    setattr(obj, attr, value)
    obj.save(update_fields=[attr])
    _log_target_action(change_request, obj, CHANGE, [{"changed": {"fields": [capfirst(field.verbose_name)]}}])


def build_create_instance(model: type[models.Model], payload: dict[str, Any]) -> models.Model:
    """Reconstruct and validate a model instance from a create payload.

    Raises:
        ObjectDoesNotExist: a referenced relation no longer exists.
        ValidationError: the rebuilt instance fails `full_clean` (e.g. a
            required field the snapshot could not capture).
    """
    obj = model(**deserialize_object(model, payload))
    obj.full_clean()
    return obj


def create_rows(parent: models.Model, rel: ManyToOneRel, rows: list[dict[str, Any]]) -> None:
    """Create every row of a row set on `parent`, in the caller's transaction."""
    child_model = rel.related_model
    fk_name = rel.field.name
    for row in rows:
        kwargs = _deserialize_row(child_model, row)
        kwargs[fk_name] = parent
        instance = child_model(**kwargs)  # pyrefly: ignore [not-callable]
        instance.full_clean(exclude=[fk_name])
        instance.save()


def _create_payload_rows(obj: models.Model, model: type[models.Model], payload: dict[str, Any]) -> None:
    for name in get_row_set_fields(model):
        if name not in payload:
            continue
        rel = resolve_row_set_rel(model, name)
        if rel is not None:
            create_rows(obj, rel, payload[name])


@transaction.atomic
def apply_create(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> None:
    _guard(change_request, reviewer)

    model = change_request.content_type.model_class()  # pyrefly: ignore [missing-attribute]
    payload: dict[str, Any] = change_request.payload  # pyrefly: ignore [bad-assignment]
    try:
        obj = build_create_instance(model, payload)
        obj.save()
        for name, related in deserialize_m2m(model, payload).items():
            getattr(obj, name).set(related)
        _create_payload_rows(obj, model, payload)
    except ObjectDoesNotExist as exc:
        msg = "Create request references a target that no longer exists."
        raise ConflictError(msg) from exc
    except (ValidationError, IntegrityError) as exc:
        msg = f"Object could not be created: {exc}"
        raise ConflictError(msg) from exc

    change_request.object_id = obj.pk
    change_request.save(update_fields=["object_id", "updated"])
    _log_target_action(change_request, obj, ADDITION, [{"added": {}}])


@transaction.atomic
def apply_delete(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> None:
    _guard(change_request, reviewer)

    target_cls = change_request.content_type.model_class()  # pyrefly: ignore [missing-attribute]
    obj = _lock_target(target_cls, change_request.object_id, "")
    _log_target_action(change_request, obj, DELETION, "")
    obj.delete()


def apply_change(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> None:
    if change_request.change_type == ChangeTypeChoices.CREATE:
        apply_create(change_request, reviewer)
    elif change_request.change_type == ChangeTypeChoices.DELETE:
        apply_delete(change_request, reviewer)
    else:
        apply_field(change_request, reviewer)

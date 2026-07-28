from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, models, transaction
from django.utils.text import capfirst

from django_approve.config import conf
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError, SelfApprovalError
from django_approve.serializers import (
    deserialize_m2m,
    deserialize_object,
    deserialize_value,
    serialize_m2m_value,
    serialize_value,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser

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


@transaction.atomic
def apply_field(change_request: ChangeRequestField, reviewer: AbstractBaseUser) -> None:
    _guard(change_request, reviewer)

    target_cls = change_request.content_type.model_class()  # pyrefly: ignore [missing-attribute]
    obj = _lock_target(target_cls, change_request.object_id, change_request.field_name)

    field = target_cls._meta.get_field(change_request.field_name)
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

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeGuard

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db.models.fields.reverse_related import ManyToOneRel

from django_approve.cons import ObjectApprovalFlags
from django_approve.models import ApprovalConfig
from django_approve.registry import registry

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db import models
    from django.db.models import Field


def _is_eligible(field: Field[Any, Any]) -> bool:
    if field.primary_key or not field.editable:
        return False
    return not (getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False))


def _is_m2m_eligible(field: models.ManyToManyField[Any, Any]) -> bool:
    if not field.editable:
        return False
    return bool(field.remote_field.through._meta.auto_created)  # pyrefly: ignore [missing-attribute]


def get_scalar_fields(model: type[models.Model]) -> list[str]:
    return [field.name for field in model._meta.concrete_fields if _is_eligible(field=field)]


def get_m2m_fields(model: type[models.Model]) -> list[str]:
    return [field.name for field in model._meta.many_to_many if _is_m2m_eligible(field=field)]


def is_row_set_rel(field: object) -> TypeGuard[ManyToOneRel]:
    """True for a plain reverse FK. `type(...) is` on purpose: `OneToOneRel` subclasses it."""
    return type(field) is ManyToOneRel


def _is_row_set_eligible(rel: ManyToOneRel) -> bool:
    if rel.hidden or rel.parent_link:
        return False
    return rel.field.editable


def get_row_set_fields(model: type[models.Model]) -> list[str]:
    return [rel.name for rel in model._meta.related_objects if is_row_set_rel(rel) and _is_row_set_eligible(rel)]


def resolve_row_set_rel(model: type[models.Model], name: str) -> ManyToOneRel | None:
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    return field if is_row_set_rel(field) else None


def get_candidate_fields(model: type[models.Model]) -> list[str]:
    return get_scalar_fields(model) + get_m2m_fields(model) + get_row_set_fields(model)


def get_approvable_fields(model: type[models.Model]) -> list[str]:
    """Intersect a model's eligible fields with the developer whitelist; "__all__" means every candidate."""
    candidates = get_candidate_fields(model)
    whitelist = registry.get_whitelist(model)

    if whitelist == "__all__":
        return candidates

    return [name for name in candidates if name in whitelist]


def prune_tracked_fields(model: type[models.Model], tracked_fields: Iterable[str]) -> list[str]:
    valid = set(get_approvable_fields(model))
    return [name for name in tracked_fields if name in valid]


def get_tracked_fields(model: type[models.Model]) -> list[str]:
    """Return the model's pruned tracked fields or an empty list if no enabled config exists."""

    ct = ContentType.objects.get_for_model(model)
    config = ApprovalConfig.objects.filter(content_type=ct, is_enabled=True).only("tracked_fields").first()
    if config is None:
        return []

    return prune_tracked_fields(model=model, tracked_fields=config.tracked_fields)


def _get_object_approval_flags(model: type[models.Model]) -> ObjectApprovalFlags:
    """Return the model's create/delete approval flags from its enabled config, else all-False."""

    ct = ContentType.objects.get_for_model(model)
    config = (
        ApprovalConfig.objects.filter(content_type=ct, is_enabled=True).only("track_create", "track_delete").first()
    )
    if config is None:
        return ObjectApprovalFlags(track_create=False, track_delete=False)

    return ObjectApprovalFlags(track_create=config.track_create, track_delete=config.track_delete)


def tracks_create(model: type[models.Model]) -> bool:
    return _get_object_approval_flags(model).track_create


def tracks_delete(model: type[models.Model]) -> bool:
    return _get_object_approval_flags(model).track_delete

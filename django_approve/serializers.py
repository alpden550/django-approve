import hashlib
import json
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from django.core.exceptions import FieldDoesNotExist
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Field, Model
from django.db.models.fields.files import FileField
from django.db.models.fields.reverse_related import ManyToOneRel

from django_approve.cons import ChangeTypeChoices
from django_approve.fields import (
    get_m2m_fields,
    get_row_set_fields,
    get_scalar_fields,
    is_row_set_rel,
    resolve_row_set_rel,
)
from django_approve.files import stage_file_value

if TYPE_CHECKING:
    from django.forms.models import BaseInlineFormSet

    from django_approve.models import ChangeRequestField


def serialize_value(model: type[Model], field_name: str, value: Any) -> Any:
    field: Field = model._meta.get_field(field_name)  # pyrefly: ignore [bad-assignment]
    if value is None:
        return None

    if field.is_relation:
        return value.pk if isinstance(value, Model) else value

    return json.loads(json.dumps(field.get_prep_value(value), cls=DjangoJSONEncoder))


def deserialize_value(model: type[Model], field_name: str, raw: Any) -> Any:
    field: Field = model._meta.get_field(field_name)  # pyrefly: ignore [bad-assignment]
    if raw is None:
        return None

    if field.is_relation:
        related_model = field.related_model
        if related_model is None:
            return raw
        return related_model._base_manager.get(pk=raw)

    return field.to_python(raw)


def serialize_m2m_value(values: Iterable[Model | int]) -> list[int]:
    return sorted(value.pk if isinstance(value, Model) else int(value) for value in values)


def deserialize_m2m(model: type[Model], payload: dict[str, Any]) -> dict[str, list[Model]]:
    result: dict[str, list[Model]] = {}
    for name in get_m2m_fields(model):
        if name not in payload:
            continue
        pks = payload[name] or []
        related_model = model._meta.get_field(name).related_model
        objs = list(related_model._base_manager.filter(pk__in=pks))  # pyrefly: ignore [missing-attribute]
        if len(objs) != len(set(pks)):
            msg = f"Some related objects for '{name}' no longer exist."
            raise related_model.DoesNotExist(msg)  # pyrefly: ignore [missing-attribute]
        result[name] = objs
    return result


def _serialize_scalar(model: type[Model], instance: Model, name: str) -> Any:
    field = model._meta.get_field(name)
    value = getattr(instance, name)
    if isinstance(field, FileField):
        return stage_file_value(field, instance, value)
    return serialize_value(model, name, value)


def serialize_row(model: type[Model], instance: Model, *, fk_name: str) -> dict[str, Any]:
    """Serialize one row of a row set: scalars minus the parent FK, plus `pk` if it exists."""
    row = {name: _serialize_scalar(model, instance, name) for name in get_scalar_fields(model) if name != fk_name}
    if instance.pk is not None:
        row["pk"] = instance.pk
    return row


def serialize_row_set(model: type[Model], rows: Iterable[Model], *, fk_name: str) -> list[dict[str, Any]]:
    return [serialize_row(model, row, fk_name=fk_name) for row in rows]


def collect_row_changes(formset: "BaseInlineFormSet") -> dict[str, list[Any]]:
    """Split a validated inline formset into what was actually touched.

    Marking comes from the formset itself (`form.has_changed()`, `deleted_forms`),
    not a diff of serialized values, since formatting noise (`"10.00"` vs `"10.0"`)
    would otherwise show up as a spurious change.
    """
    model = formset.model
    fk_name = formset.fk.name
    deleted_forms = set(formset.deleted_forms)

    added: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    removed: list[Any] = []

    for form in formset.forms:
        instance = form.instance
        if form in deleted_forms:
            if instance.pk is not None:
                removed.append(instance.pk)
            continue
        if not form.has_changed():
            continue
        row = serialize_row(model, instance, fk_name=fk_name)  # pyrefly: ignore [bad-argument-type]
        (changed if instance.pk is not None else added).append(row)

    return {"added": added, "changed": changed, "removed": removed}


def serialize_object(
    model: type[Model],
    instance: Model,
    *,
    m2m_values: dict[str, Iterable[Model | int]] | None = None,
) -> dict[str, Any]:
    m2m_values = m2m_values or {}
    payload: dict[str, Any] = {name: _serialize_scalar(model, instance, name) for name in get_scalar_fields(model)}
    for name in get_m2m_fields(model):
        if name in m2m_values:
            source = m2m_values[name]
        elif instance.pk is not None:
            source = getattr(instance, name).all()
        else:
            source = []
        payload[name] = serialize_m2m_value(source)
    return payload


def deserialize_object(model: type[Model], payload: dict[str, Any]) -> dict[str, Any]:
    excluded = set(get_m2m_fields(model)) | set(get_row_set_fields(model))
    return {name: deserialize_value(model, name, raw) for name, raw in payload.items() if name not in excluded}


def compute_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _resolve_fk_display(related_model: type[Model], raw: Any) -> Any:
    if raw is None or isinstance(raw, (list, dict)):
        return raw
    obj = related_model._base_manager.filter(pk=raw).first()
    return str(obj) if obj is not None else f"id={raw} (deleted)"


def _resolve_m2m_display(related_model: type[Model], raw: Any) -> Any:
    if not raw or not isinstance(raw, list):
        return raw
    labels = {obj.pk: str(obj) for obj in related_model._base_manager.filter(pk__in=raw)}
    return ", ".join(labels.get(pk, f"id={pk} (deleted)") for pk in raw)


def _resolve_field(model: type[Model], field_name: str) -> Field | None:
    try:
        return model._meta.get_field(field_name)  # pyrefly: ignore [bad-return]
    except FieldDoesNotExist:
        return None


def _resolve_row_set_display(rel: ManyToOneRel, raw: Any) -> str:
    count = len(raw) if isinstance(raw, list) else 0
    meta = rel.related_model._meta
    return f"{count} {meta.verbose_name if count == 1 else meta.verbose_name_plural}"


def resolve_display_value(model: type[Model] | None, field_name: str, raw: Any) -> Any:
    """Resolve a stored FK/M2M value (pk, or list of pks) to a human-readable label.

    Falls back to the raw stored value whenever resolution isn't possible: no model
    (e.g. the request's content type was deleted), an unknown/renamed field, or a
    non-relation field. A related object deleted since the request was made is shown
    as `id=<pk> (deleted)` instead of being silently dropped. A row set holds a list
    of row dicts rather than pks, so it is summarized by count instead of being
    printed as raw JSON.
    """
    field = _resolve_field(model, field_name) if model is not None else None
    if field is None:
        return raw
    if is_row_set_rel(field):
        return _resolve_row_set_display(field, raw)
    if not field.is_relation or field.related_model is None:
        return raw

    if field.many_to_many:
        return _resolve_m2m_display(field.related_model, raw)
    return _resolve_fk_display(field.related_model, raw)


_EMPTY_DISPLAY_VALUES = (None, "", [], {})


def nonempty_items(payload: dict[str, Any] | None) -> list[tuple[str, Any]]:
    """Payload entries worth showing: drops unset values but keeps falsy data such as `0` or `False`."""
    return [(name, value) for name, value in (payload or {}).items() if value not in _EMPTY_DISPLAY_VALUES]


def _describe_payload(change_request: "ChangeRequestField", model_cls: type[Model] | None, sign: str) -> str:
    model = change_request.content_type.name if change_request.content_type else "object"
    items = ", ".join(
        f"{name}={resolve_display_value(model_cls, name, value)}"
        for name, value in nonempty_items(change_request.payload)
    )
    return f"{sign} {model} ({items})"


def describe_row_set(rel: ManyToOneRel, new_value: Any) -> str:
    """Summarize a row set's touched rows as `{label}: +added, ~changed, −removed`."""
    touched = new_value or {}
    added = len(touched.get("added", []))
    changed = len(touched.get("changed", []))
    removed = len(touched.get("removed", []))
    return f"{rel.related_model._meta.verbose_name_plural}: +{added}, ~{changed}, −{removed}"


def format_row(row: dict[str, Any]) -> str:
    return ", ".join(f"{name}={value!r}" for name, value in row.items() if name != "pk")


def format_payload_rows(model: type[Model] | None, field_name: str, raw: Any) -> list[str] | None:
    """Render a create/delete payload's row set as one line per row, or `None` if it isn't a row set."""
    rel = resolve_row_set_rel(model, field_name) if model is not None else None
    if rel is None or not isinstance(raw, list):
        return None
    return [format_row(row) for row in raw]


def format_row_set_change(old_value: Any, new_value: Any) -> list[tuple[str, str]]:
    """Render a row set's touched rows as `(action, text)` pairs, one per row.

    The action is `added` / `changed` / `removed`, spelled out so a reviewer reads what
    happens to the row rather than decoding a sign. `new_value` stores removed rows as
    bare pks, so their content is looked up in `old_value` — the snapshot of the set as
    it was when the request was filed.
    """
    touched = new_value or {}
    by_pk = {row["pk"]: row for row in (old_value or []) if "pk" in row}

    rows = [("added", format_row(row)) for row in touched.get("added", [])]
    rows += [("changed", format_row(row)) for row in touched.get("changed", [])]
    rows += [("removed", format_row(by_pk[pk]) if pk in by_pk else f"id={pk}") for pk in touched.get("removed", [])]
    return rows


_ABSENT_VALUES = (None, "")


def _label_pk(labels: dict[Any, str], pk: Any) -> str:
    return labels.get(pk, f"id={pk} (deleted)")


def _format_m2m_change(related_model: type[Model], old_value: Any, new_value: Any) -> list[tuple[str, str]]:
    old_pks, new_pks = list(old_value or []), list(new_value or [])
    labels = {obj.pk: str(obj) for obj in related_model._base_manager.filter(pk__in=set(old_pks) | set(new_pks))}

    rows = [("added", _label_pk(labels, pk)) for pk in new_pks if pk not in old_pks]
    rows += [("removed", _label_pk(labels, pk)) for pk in old_pks if pk not in new_pks]
    return rows


def _scalar_action(old_value: Any, new_value: Any) -> str:
    if old_value in _ABSENT_VALUES:
        return "added"
    if new_value in _ABSENT_VALUES:
        return "removed"
    return "changed"


def format_change_rows(
    model: type[Model] | None,
    field_name: str,
    old_value: Any,
    new_value: Any,
) -> list[tuple[str, str]]:
    """Render a pending change as `(action, text)` pairs — one per touched element.

    Row sets and m2m sets are split element by element so a reviewer reads what happens
    to each one instead of diffing two lists by eye. A plain field yields a single pair
    whose action says whether the value was set, cleared or replaced.
    """
    rel = resolve_row_set_rel(model, field_name) if model is not None else None
    if rel is not None:
        return format_row_set_change(old_value, new_value)

    field = _resolve_field(model, field_name) if model is not None else None
    if field is not None and field.many_to_many and field.related_model is not None:
        return _format_m2m_change(field.related_model, old_value, new_value)

    action = _scalar_action(old_value, new_value)
    old = resolve_display_value(model, field_name, old_value)
    new = resolve_display_value(model, field_name, new_value)
    if action == "added":
        return [(action, f"{new}")]
    if action == "removed":
        return [(action, f"{old}")]
    return [(action, f"{old} → {new}")]


def describe_change(change_request: "ChangeRequestField") -> str:
    """Human-readable one-line summary of a change request, untruncated.

    Creates read `+ {model} ({items})`, deletions `− {model} ({items})`, row-set
    updates `{label}: +added, ~changed, −removed`, and other updates
    `{field}: {old} → {new}`, with FK/M2M values resolved to labels.
    """
    model_cls = change_request.target_model

    if change_request.change_type == ChangeTypeChoices.CREATE:
        return _describe_payload(change_request, model_cls, "+")
    if change_request.change_type == ChangeTypeChoices.DELETE:
        return _describe_payload(change_request, model_cls, "−")

    rel = resolve_row_set_rel(model_cls, change_request.field_name) if model_cls is not None else None
    if rel is not None:
        return describe_row_set(rel, change_request.new_value)

    old = resolve_display_value(model_cls, change_request.field_name, change_request.old_value)
    new = resolve_display_value(model_cls, change_request.field_name, change_request.new_value)
    return f"{change_request.field_name}: {old} → {new}"

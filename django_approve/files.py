from typing import TYPE_CHECKING, Any

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model
from django.db.models.fields.files import FieldFile, FileField

from django_approve.cons import ChangeTypeChoices
from django_approve.fields import get_row_set_fields, resolve_row_set_rel

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django_approve.models import ChangeRequestField


def stage_file_value(field: FileField, instance: Model, value: Any) -> str:
    """Persist a file-field value to storage if needed and return its stored name.

    An already-committed `FieldFile` (a value already in storage) is returned by
    name without re-saving. A fresh upload — a raw `UploadedFile` or an
    uncommitted `FieldFile` wrapping one — is written to the field's storage under
    its normal `upload_to` path. Falsy values (`None`, `""`, or a `False` "clear")
    return `""`.
    """
    if not value:
        return ""
    if isinstance(value, FieldFile) and getattr(value, "_committed", False):
        return value.name or ""
    content = value.file if isinstance(value, FieldFile) else value
    name = field.generate_filename(instance, value.name)
    return field.storage.save(name, content)


def _delete_field_file(model: type[Model], field_name: str, value: Any) -> None:
    """Delete the storage file named by `value`, but only for a live `FileField`.

    Callers pass raw payload entries of any field type, so anything that is not a
    non-empty storage name on a still-existing file field (a non-string value, a
    renamed/removed field, a non-file field) is skipped.
    """
    if not value or not isinstance(value, str):
        return
    try:
        field = model._meta.get_field(field_name)
    except FieldDoesNotExist:
        return
    if isinstance(field, FileField):
        field.storage.delete(value)


def discard_row_files(
    model: type[Model],
    rows: "Iterable[dict[str, Any]]",
    snapshot: "dict[Any, dict[str, Any]] | None" = None,
) -> None:
    """Delete every staged file-field value across a row set's rows.

    A row is serialized whole, so a touched row carries the values of the fields nobody
    edited too — and for a file field already in storage that value is the live file's
    name, not a staged copy. `snapshot` (the row set as it was when the request was
    filed, keyed by pk) tells the two apart: a value the row already had is left alone.
    """
    by_pk = snapshot or {}
    for row in rows:
        live = by_pk.get(row.get("pk"), {})
        for name, value in row.items():
            if name != "pk" and value != live.get(name):
                _delete_field_file(model, name, value)


def discard_payload_files(model: type[Model], payload: dict[str, Any] | None) -> None:
    """Delete every staged file-field value in a create/delete payload, including row sets."""
    row_set_rels = {name: resolve_row_set_rel(model, name) for name in get_row_set_fields(model)}
    for name, value in (payload or {}).items():
        rel = row_set_rels.get(name)
        if rel is not None:
            discard_row_files(rel.related_model, value or [])
            continue
        _delete_field_file(model, name, value)


def _discard_update_files(model: type[Model], change_request: "ChangeRequestField") -> None:
    rel = resolve_row_set_rel(model, change_request.field_name)
    if rel is None:
        _delete_field_file(model, change_request.field_name, change_request.new_value)
        return
    changes = change_request.new_value or {}
    snapshot = {row["pk"]: row for row in (change_request.old_value or []) if "pk" in row}
    discard_row_files(
        rel.related_model,
        [*changes.get("added", []), *changes.get("changed", [])],
        snapshot,
    )


def discard_staged_files(change_request: "ChangeRequestField") -> None:
    """Delete files this library staged for a request that is leaving `pending` unapplied.

    Only removes files the approval flow itself wrote to storage: an update's
    `new_value` upload (or, for a row set, the files staged in its added and
    changed rows), or every file-field value in a create `payload`. A delete
    request's payload references the live object's files, so it is a no-op — as is
    a request whose model or field no longer resolves.
    """
    content_type = change_request.content_type
    if content_type is None:
        return
    model = content_type.model_class()  # pyrefly: ignore [missing-attribute]
    if model is None:
        return

    if change_request.change_type == ChangeTypeChoices.UPDATE:
        _discard_update_files(model, change_request)
    elif change_request.change_type == ChangeTypeChoices.CREATE:
        discard_payload_files(model, change_request.payload)

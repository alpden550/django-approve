from typing import TYPE_CHECKING, Any

from django_approve.registry import register

if TYPE_CHECKING:
    from django_approve.admin import ApprovalAdminMixin
    from django_approve.recipients import reviewer_recipients
    from django_approve.serializers import describe_change, resolve_display_value

__all__ = [
    "ApprovalAdminMixin",
    "describe_change",
    "register",
    "resolve_display_value",
    "reviewer_recipients",
]

_SERIALIZER_EXPORTS = ("describe_change", "resolve_display_value")


def __getattr__(name: str) -> Any:
    """Lazily expose the package's public surface."""
    if name == "ApprovalAdminMixin":
        from django_approve.admin import ApprovalAdminMixin  # noqa: PLC0415

        return ApprovalAdminMixin
    if name == "reviewer_recipients":
        from django_approve.recipients import reviewer_recipients  # noqa: PLC0415

        return reviewer_recipients
    if name in _SERIALIZER_EXPORTS:
        from django_approve import serializers  # noqa: PLC0415

        return getattr(serializers, name)

    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)

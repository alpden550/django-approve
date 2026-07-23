from importlib import import_module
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

_LAZY_EXPORTS = {
    "ApprovalAdminMixin": "django_approve.admin",
    "describe_change": "django_approve.serializers",
    "resolve_display_value": "django_approve.serializers",
    "reviewer_recipients": "django_approve.recipients",
}


def __getattr__(name: str) -> Any:
    """Lazily expose the package's public surface."""
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg)
    return getattr(import_module(module_path), name)

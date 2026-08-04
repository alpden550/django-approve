from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory

from django_approve.admin.mixins import ApprovalAdminMixin
from django_approve.cons import ApprovalStatusChoices
from tests.models import OrderAudit, OrderComment, OrderLine

S = ApprovalStatusChoices

OLD_AMOUNT = 10
NEW_AMOUNT = 20


class SampleAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


class WidgetAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


class TeamAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


class OrderLineInline(admin.TabularInline):
    model = OrderLine


class OrderAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    inlines = [OrderLineInline]


class OrderAuditInline(admin.TabularInline):
    model = OrderAudit


class OrderWithNonEditableFkInlineAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    """An inline on a non-editable FK — has `.fk`, but is never a row set, so refused on create."""

    inlines = [OrderAuditInline]


class OrderCommentInline(GenericTabularInline):
    model = OrderComment


class OrderWithGenericInlineAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    """A formset without `.fk` (generic-inline) — the refusal from 0.9.2 still applies here."""

    inlines = [OrderCommentInline]


class FakeForm:
    def __init__(self, changed_data, cleaned_data):
        self.changed_data = changed_data
        self.cleaned_data = cleaned_data

    def save_m2m(self) -> None:
        pass


def _authenticated(request, user):
    request.user = user
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


def request_as(user, path="/"):
    return _authenticated(RequestFactory().get(path), user)


def post_request(user, data=None, path="/"):
    return _authenticated(RequestFactory().post(path, data or {}), user)


def bind_change_formset(admin_obj, request, order, rows, *, initial_count, row_files=None):
    ((formset_cls, _inline),) = admin_obj.get_formsets_with_inlines(request, order)
    prefix = formset_cls.get_default_prefix()
    data = {
        f"{prefix}-TOTAL_FORMS": str(len(rows)),
        f"{prefix}-INITIAL_FORMS": str(initial_count),
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }
    for index, row in enumerate(rows):
        for name, value in row.items():
            data[f"{prefix}-{index}-{name}"] = value
    files = {
        f"{prefix}-{index}-{name}": upload for index, row in enumerate(row_files or []) for name, upload in row.items()
    }
    return formset_cls(data=data, files=files, instance=order, prefix=prefix)

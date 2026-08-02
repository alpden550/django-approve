from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory

from django_approve.admin.mixins import ApprovalAdminMixin
from django_approve.cons import ApprovalStatusChoices
from tests.models import OrderComment, OrderLine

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

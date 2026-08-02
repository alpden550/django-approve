import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType

from django_approve.admin.forms import ApprovalConfigForm
from django_approve.models import ApprovalConfig
from django_approve.registry import ApprovalRegistry
from tests.helpers import OrderLineInline
from tests.models import Order, OrderLine


@pytest.mark.django_db
class TestRowSetChoices:
    @pytest.fixture
    def tracked_order(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Order)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return ApprovalConfig.objects.create(content_type=ContentType.objects.get_for_model(Order))

    def test_choice_is_labelled_by_child_verbose_name_plural(self, tracked_order):
        site = AdminSite()
        site.register(Order, inlines=[OrderLineInline])

        form = ApprovalConfigForm(instance=tracked_order, admin_site=site)

        choices = dict(form.fields["tracked_fields"].choices)
        assert choices["orderline"] == str(OrderLine._meta.verbose_name_plural)

    def test_row_set_without_inline_is_not_offered(self, tracked_order):
        site = AdminSite()
        site.register(Order)

        form = ApprovalConfigForm(instance=tracked_order, admin_site=site)

        assert "orderline" not in dict(form.fields["tracked_fields"].choices)

    def test_defaults_to_the_global_admin_site(self, tracked_order):
        from django.contrib import admin  # noqa: PLC0415

        admin.site._registry.pop(Order, None)
        admin.site.register(Order, inlines=[OrderLineInline])
        try:
            form = ApprovalConfigForm(instance=tracked_order)
            assert "orderline" in dict(form.fields["tracked_fields"].choices)
        finally:
            admin.site.unregister(Order)

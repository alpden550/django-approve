from http import HTTPStatus

import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from tests.helpers import OrderAdmin, request_as
from tests.models import Order, OrderLine


def bind_inline_formset(admin_obj, request, rows):
    """Bind the add-form inline formset the way `_create_formsets` does, with `rows` filled in."""
    ((formset_cls, _inline),) = admin_obj.get_formsets_with_inlines(request)
    prefix = formset_cls.get_default_prefix()
    data = {
        f"{prefix}-TOTAL_FORMS": str(len(rows)),
        f"{prefix}-INITIAL_FORMS": "0",
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }
    for index, row in enumerate(rows):
        for name, value in row.items():
            data[f"{prefix}-{index}-{name}"] = value
    return formset_cls(data=data, instance=Order(number="A-1"), prefix=prefix)


@pytest.mark.django_db
class TestInlineRowsOnDivertedCreate:
    @pytest.fixture
    def order_admin(self):
        return OrderAdmin(Order, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User", is_staff=True, is_superuser=True)

    @pytest.fixture
    def tracked_order(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Order)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Order),
            tracked_fields=["number"],
            is_enabled=True,
            track_create=True,
        )

    def test_filled_rows_are_refused_instead_of_silently_dropped(self, order_admin, tracked_order, maker):
        formset = bind_inline_formset(
            order_admin,
            request_as(maker),
            rows=[{"sku": "SKU-1", "price": "10.00"}],
        )

        assert formset.is_valid() is False
        assert any("approv" in str(error).lower() for error in formset.non_form_errors())

    def test_blank_extra_rows_do_not_block_the_create(self, order_admin, tracked_order, maker):
        formset = bind_inline_formset(
            order_admin,
            request_as(maker),
            rows=[{"sku": "", "price": ""}] * 3,
        )

        assert formset.is_valid() is True

    def test_rows_are_allowed_when_create_is_not_tracked(self, order_admin, monkeypatch, maker):
        reg = ApprovalRegistry()
        reg.register(Order)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            tracked_fields=["number"],
            is_enabled=True,
            track_create=False,
        )

        formset = bind_inline_formset(
            order_admin,
            request_as(maker),
            rows=[{"sku": "SKU-1", "price": "10.00"}],
        )

        assert formset.is_valid() is True

    def test_add_view_redisplays_the_typed_rows_and_files_nothing(self, client, tracked_order, maker):
        client.force_login(maker)

        response = client.post(
            "/admin/tests/order/add/",
            data={
                "number": "A-1",
                "orderline_set-TOTAL_FORMS": "1",
                "orderline_set-INITIAL_FORMS": "0",
                "orderline_set-MIN_NUM_FORMS": "0",
                "orderline_set-MAX_NUM_FORMS": "1000",
                "orderline_set-0-sku": "SKU-1",
                "orderline_set-0-price": "10.00",
            },
        )

        assert response.status_code == HTTPStatus.OK
        assert not Order.objects.exists()
        assert not OrderLine.objects.exists()
        assert not ChangeRequestField.objects.exists()
        assert "SKU-1" in response.content.decode()

    def test_add_view_files_a_create_request_when_no_rows_were_typed(self, client, tracked_order, maker):
        client.force_login(maker)

        response = client.post(
            "/admin/tests/order/add/",
            data={
                "number": "A-1",
                "orderline_set-TOTAL_FORMS": "3",
                "orderline_set-INITIAL_FORMS": "0",
                "orderline_set-MIN_NUM_FORMS": "0",
                "orderline_set-MAX_NUM_FORMS": "1000",
            },
        )

        assert response.status_code == HTTPStatus.FOUND
        assert not Order.objects.exists()
        assert ChangeRequestField.objects.count() == 1

    def test_rows_are_allowed_on_the_change_form(self, order_admin, tracked_order, maker):
        order = Order.objects.create(number="A-1")
        ((formset_cls, _inline),) = order_admin.get_formsets_with_inlines(request_as(maker), order)
        prefix = formset_cls.get_default_prefix()
        formset = formset_cls(
            data={
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-MIN_NUM_FORMS": "0",
                f"{prefix}-MAX_NUM_FORMS": "1000",
                f"{prefix}-0-sku": "SKU-1",
                f"{prefix}-0-price": "10.00",
            },
            instance=order,
            prefix=prefix,
        )

        assert formset.is_valid() is True

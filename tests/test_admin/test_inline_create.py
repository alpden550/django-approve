from http import HTTPStatus

import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from tests.helpers import (
    OrderAdmin,
    OrderWithGenericInlineAdmin,
    OrderWithNonEditableFkInlineAdmin,
    request_as,
)
from tests.models import Order, OrderComment, OrderLine


def bind_inline_formset(admin_obj, request, rows, *, field="sku"):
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


@pytest.fixture
def maker(db):
    return mixer.blend("auth.User", is_staff=True, is_superuser=True)


@pytest.fixture
def tracked_order(db, monkeypatch):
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


@pytest.mark.django_db
class TestGenericInlineStillRefusedOnCreate:
    """Formsets without `.fk` (generic-inline, custom `through`) keep the 0.9.2 refusal."""

    @pytest.fixture
    def generic_order_admin(self):
        return OrderWithGenericInlineAdmin(Order, AdminSite())

    def test_filled_rows_are_refused_instead_of_silently_dropped(self, generic_order_admin, tracked_order, maker):
        formset = bind_inline_formset(generic_order_admin, request_as(maker), rows=[{"text": "hi"}], field="text")

        assert formset.is_valid() is False
        assert any("approv" in str(error).lower() for error in formset.non_form_errors())

    def test_blank_extra_rows_do_not_block_the_create(self, generic_order_admin, tracked_order, maker):
        formset = bind_inline_formset(generic_order_admin, request_as(maker), rows=[{"text": ""}] * 3, field="text")

        assert formset.is_valid() is True


@pytest.mark.django_db
class TestNonRowSetFkInlineRefusedOnCreate:
    """An inline whose FK exists but is not row-set eligible must not silently lose its rows."""

    @pytest.fixture
    def audit_order_admin(self):
        return OrderWithNonEditableFkInlineAdmin(Order, AdminSite())

    def test_filled_rows_are_refused_instead_of_silently_dropped(self, audit_order_admin, tracked_order, maker):
        formset = bind_inline_formset(audit_order_admin, request_as(maker), rows=[{"text": "hi"}], field="text")

        assert formset.is_valid() is False
        assert any("approv" in str(error).lower() for error in formset.non_form_errors())

    def test_blank_extra_rows_do_not_block_the_create(self, audit_order_admin, tracked_order, maker):
        formset = bind_inline_formset(audit_order_admin, request_as(maker), rows=[{"text": ""}] * 3, field="text")

        assert formset.is_valid() is True


@pytest.mark.django_db
class TestFkInlineRowsAllowedOnCreate:
    @pytest.fixture
    def order_admin(self):
        return OrderAdmin(Order, AdminSite())

    def test_filled_rows_no_longer_fail_validation(self, order_admin, tracked_order, maker):
        formset = bind_inline_formset(
            order_admin,
            request_as(maker),
            rows=[{"sku": "SKU-1", "price": "10.00"}],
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


@pytest.mark.django_db
class TestAddViewFilesOneCreateRequestWithRows:
    def _post(self, client, rows):
        data = {
            "number": "A-1",
            "orderline_set-TOTAL_FORMS": str(len(rows)),
            "orderline_set-INITIAL_FORMS": "0",
            "orderline_set-MIN_NUM_FORMS": "0",
            "orderline_set-MAX_NUM_FORMS": "1000",
        }
        for index, row in enumerate(rows):
            for name, value in row.items():
                data[f"orderline_set-{index}-{name}"] = value
        return client.post("/admin/tests/order/add/", data=data)

    def test_rows_land_in_payload_and_nothing_is_written_directly(self, client, tracked_order, maker):
        client.force_login(maker)

        response = self._post(client, [{"sku": "SKU-1", "price": "10.00"}])

        assert response.status_code == HTTPStatus.FOUND
        assert not Order.objects.exists()
        assert not OrderLine.objects.exists()
        change_request = ChangeRequestField.objects.get()
        assert change_request.payload["orderline"] == [{"sku": "SKU-1", "price": "10.00", "receipt": ""}]

    def test_a_row_marked_for_deletion_is_left_out_of_the_payload(self, client, tracked_order, maker):
        client.force_login(maker)

        response = self._post(
            client,
            [{"sku": "KEEP", "price": "10.00"}, {"sku": "DROP", "price": "20.00", "DELETE": "on"}],
        )

        assert response.status_code == HTTPStatus.FOUND
        change_request = ChangeRequestField.objects.get()
        assert change_request.payload["orderline"] == [{"sku": "KEEP", "price": "10.00", "receipt": ""}]

    def test_no_rows_typed_files_a_request_with_an_empty_row_set(self, client, tracked_order, maker):
        client.force_login(maker)

        response = self._post(client, [{"sku": "", "price": ""}] * 3)

        assert response.status_code == HTTPStatus.FOUND
        assert not Order.objects.exists()
        change_request = ChangeRequestField.objects.get()
        assert change_request.payload["orderline"] == []

    def test_rows_are_filed_even_when_the_row_set_is_not_tracked(self, client, tracked_order, maker):
        """`track_create` snapshots the whole object; `tracked_fields` only gates per-field updates."""
        client.force_login(maker)

        response = self._post(client, [{"sku": "SKU-1", "price": "10.00"}])

        assert response.status_code == HTTPStatus.FOUND
        change_request = ChangeRequestField.objects.get()
        assert "orderline" not in tracked_order.tracked_fields
        assert len(change_request.payload["orderline"]) == 1

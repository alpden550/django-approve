import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from tests.helpers import FakeForm, OrderAdmin, request_as
from tests.models import Order, OrderLine


def bind_change_formset(admin_obj, request, order, rows, *, initial_count):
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
    return formset_cls(data=data, instance=order, prefix=prefix)


@pytest.mark.django_db
class TestDivertRowSetsOnChange:
    @pytest.fixture
    def order_admin(self):
        return OrderAdmin(Order, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User", is_staff=True, is_superuser=True)

    @pytest.fixture
    def order(self):
        return mixer.blend(Order, number="A-1")

    @staticmethod
    def _track(monkeypatch, *, tracked_fields):
        reg = ApprovalRegistry()
        reg.register(Order)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            tracked_fields=tracked_fields,
            is_enabled=True,
        )

    def test_touched_tracked_row_set_files_one_request(self, order_admin, order, monkeypatch, maker):
        self._track(monkeypatch, tracked_fields=["orderline"])
        line = mixer.blend(OrderLine, order=order, sku="OLD", price="1.00", receipt="")
        request = request_as(maker)
        formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "NEW", "price": "1.00", "receipt": ""}],
            initial_count=1,
        )
        assert formset.is_valid(), formset.errors
        form = FakeForm([], {})
        form.instance = order

        order_admin.save_related(request, form, [formset], change=True)

        change_request = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.UPDATE)
        assert change_request.field_name == "orderline"
        assert OrderLine.objects.get(pk=line.pk).sku == "OLD"

    def test_untouched_row_set_files_nothing(self, order_admin, order, monkeypatch, maker):
        self._track(monkeypatch, tracked_fields=["orderline"])
        line = mixer.blend(OrderLine, order=order, sku="SAME", price="1.00", receipt="")
        request = request_as(maker)
        formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "SAME", "price": "1.00", "receipt": ""}],
            initial_count=1,
        )
        assert formset.is_valid(), formset.errors
        form = FakeForm([], {})
        form.instance = order

        order_admin.save_related(request, form, [formset], change=True)

        assert not ChangeRequestField.objects.exists()

    def test_untracked_row_set_is_saved_directly(self, order_admin, order, monkeypatch, maker):
        self._track(monkeypatch, tracked_fields=["number"])
        line = mixer.blend(OrderLine, order=order, sku="OLD", price="1.00", receipt="")
        request = request_as(maker)
        formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "NEW", "price": "1.00", "receipt": ""}],
            initial_count=1,
        )
        assert formset.is_valid(), formset.errors
        form = FakeForm([], {})
        form.instance = order

        order_admin.save_related(request, form, [formset], change=True)

        assert not ChangeRequestField.objects.exists()
        assert OrderLine.objects.get(pk=line.pk).sku == "NEW"

    def test_second_submit_for_same_row_set_is_blocked_by_pending_lock(self, order_admin, order, monkeypatch, maker):
        self._track(monkeypatch, tracked_fields=["orderline"])
        line = mixer.blend(OrderLine, order=order, sku="OLD", price="1.00", receipt="")
        request = request_as(maker)
        first_formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "FIRST", "price": "1.00", "receipt": ""}],
            initial_count=1,
        )
        assert first_formset.is_valid(), first_formset.errors
        form = FakeForm([], {})
        form.instance = order
        order_admin.save_related(request, form, [first_formset], change=True)
        assert ChangeRequestField.objects.count() == 1

        second_formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "SECOND", "price": "1.00", "receipt": ""}],
            initial_count=1,
        )
        assert second_formset.is_valid(), second_formset.errors

        order_admin.save_related(request, form, [second_formset], change=True)

        assert ChangeRequestField.objects.count() == 1
        assert OrderLine.objects.get(pk=line.pk).sku == "OLD"

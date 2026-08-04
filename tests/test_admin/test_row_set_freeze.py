import pytest
from django.contrib import admin
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_delete
from mixer.backend.django import mixer

from django_approve.admin.mixins import ApprovalAdminMixin
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.signals import cleanup_orphan_requests
from tests.helpers import OrderAdmin, request_as
from tests.models import Order, OrderLine


class OrderLineAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


class PlainOrderLineAdmin(admin.ModelAdmin):
    pass


def _track_order(monkeypatch, *, track_delete=False):
    reg = ApprovalRegistry()
    reg.register(Order)
    monkeypatch.setattr("django_approve.fields.registry", reg)
    monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
    monkeypatch.setattr("django_approve.signals.registry", reg)
    return ApprovalConfig.objects.create(
        content_type=ContentType.objects.get_for_model(Order),
        tracked_fields=["orderline"],
        is_enabled=True,
        track_delete=track_delete,
    )


def _pending_row_set(order, requester):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Order),
        object_id=order.pk,
        field_name="orderline",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=[],
        new_value={"added": [], "changed": [], "removed": []},
        status=ApprovalStatusChoices.PENDING,
        requested_by=requester,
    )


@pytest.mark.django_db
class TestFreezeParentFormset:
    @pytest.fixture
    def order_admin(self):
        return OrderAdmin(Order, AdminSite())

    @pytest.fixture
    def order(self):
        return mixer.blend(Order, number="A-1")

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User", is_staff=True, is_superuser=True)

    def test_locked_row_set_formset_is_frozen(self, order_admin, order, monkeypatch, maker):
        _track_order(monkeypatch)
        _pending_row_set(order, maker)

        ((_formset_cls, inline),) = order_admin.get_formsets_with_inlines(request_as(maker), order)

        assert inline.can_delete is False
        assert inline.max_num == 0
        assert "sku" in inline.readonly_fields

    def test_unlocked_row_set_formset_is_not_frozen(self, order_admin, order, monkeypatch, maker):
        _track_order(monkeypatch)

        ((_formset_cls, inline),) = order_admin.get_formsets_with_inlines(request_as(maker), order)

        assert inline.can_delete is True

    def test_thaws_once_the_request_is_decided(self, order_admin, order, monkeypatch, maker):
        _track_order(monkeypatch)
        cr = _pending_row_set(order, maker)
        cr.status = ApprovalStatusChoices.APPROVED
        cr.save(update_fields=["status"])

        ((_formset_cls, inline),) = order_admin.get_formsets_with_inlines(request_as(maker), order)

        assert inline.can_delete is True


@pytest.mark.django_db
class TestFreezeChildPage:
    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    @pytest.fixture
    def order(self):
        return mixer.blend(Order)

    def test_row_page_is_readonly_while_parent_row_set_is_locked(self, order, monkeypatch, maker):
        _track_order(monkeypatch)
        line = mixer.blend(OrderLine, order=order)
        _pending_row_set(order, maker)
        line_admin = OrderLineAdmin(OrderLine, AdminSite())

        readonly = line_admin.get_readonly_fields(request_as(maker), line)

        assert "sku" in readonly

    def test_row_page_is_editable_without_a_pending_parent_lock(self, order, monkeypatch, maker):
        _track_order(monkeypatch)
        line = mixer.blend(OrderLine, order=order)
        line_admin = OrderLineAdmin(OrderLine, AdminSite())

        readonly = line_admin.get_readonly_fields(request_as(maker), line)

        assert "sku" not in readonly

    def test_child_admin_without_the_mixin_is_unaffected(self, order, monkeypatch, maker):
        _track_order(monkeypatch)
        line = mixer.blend(OrderLine, order=order)
        _pending_row_set(order, maker)
        plain_admin = PlainOrderLineAdmin(OrderLine, AdminSite())

        readonly = plain_admin.get_readonly_fields(request_as(maker), line)

        assert "sku" not in readonly


@pytest.mark.django_db
class TestParentDeleteWithPendingRowSet:
    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    @pytest.fixture(autouse=True)
    def orphan_cleanup(self):
        post_delete.connect(cleanup_orphan_requests, sender=Order)
        yield
        post_delete.disconnect(cleanup_orphan_requests, sender=Order)

    def test_delete_with_track_delete_is_blocked_by_pending_row_set(self, monkeypatch, maker):
        _track_order(monkeypatch, track_delete=True)
        order = mixer.blend(Order)
        _pending_row_set(order, maker)
        order_admin = OrderAdmin(Order, AdminSite())

        order_admin.delete_model(request_as(maker), order)

        assert Order.objects.filter(pk=order.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()

    def test_delete_without_track_delete_removes_parent_and_marks_request_deleted(self, monkeypatch, maker):
        _track_order(monkeypatch, track_delete=False)
        order = mixer.blend(Order)
        cr = _pending_row_set(order, maker)
        order_admin = OrderAdmin(Order, AdminSite())

        order_admin.delete_model(request_as(maker), order)

        assert not Order.objects.filter(pk=order.pk).exists()
        cr.refresh_from_db()
        assert cr.status == ApprovalStatusChoices.DELETED

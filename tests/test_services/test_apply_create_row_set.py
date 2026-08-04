import pytest
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError
from django_approve.models import ChangeRequestField
from django_approve.serializers import compute_payload_hash, serialize_object
from django_approve.services import apply_create
from tests.models import Order, OrderLine


def _create_request(payload, requested_by):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Order),
        object_id=None,
        field_name="",
        change_type=ChangeTypeChoices.CREATE,
        old_value=None,
        new_value=None,
        payload=payload,
        payload_hash=compute_payload_hash(payload),
        status=ApprovalStatusChoices.PENDING,
        requested_by=requested_by,
        approved_by=None,
    )


@pytest.mark.django_db
class TestApplyCreateRowSet:
    def test_parent_and_rows_are_created_in_one_call(self):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        payload = serialize_object(Order, Order(number="A-1"))
        payload["orderline"] = [
            {"sku": "SKU-1", "price": "10.00", "receipt": ""},
            {"sku": "SKU-2", "price": "20.00", "receipt": ""},
        ]
        cr = _create_request(payload, requested_by=maker)

        apply_create(change_request=cr, reviewer=checker)

        order = Order.objects.get(number="A-1")
        assert order.pk == cr.object_id
        assert sorted(OrderLine.objects.filter(order=order).values_list("sku", flat=True)) == ["SKU-1", "SKU-2"]

    def test_failing_row_leaves_no_parent_behind(self):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        payload = serialize_object(Order, Order(number="A-1"))
        payload["orderline"] = [{"sku": "SKU-1", "price": "not-a-number", "receipt": ""}]
        cr = _create_request(payload, requested_by=maker)

        with pytest.raises(ConflictError):
            apply_create(change_request=cr, reviewer=checker)

        assert not Order.objects.exists()
        assert not OrderLine.objects.exists()

    def test_rows_created_even_when_row_set_absent_from_tracked_fields(self):
        """`track_create` snapshots everything; per-field `tracked_fields` plays no role here."""
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        payload = serialize_object(Order, Order(number="A-1"))
        payload["orderline"] = [{"sku": "SKU-1", "price": "10.00", "receipt": ""}]
        cr = _create_request(payload, requested_by=maker)

        apply_create(change_request=cr, reviewer=checker)

        assert OrderLine.objects.count() == 1

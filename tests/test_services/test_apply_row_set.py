import pytest
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError
from django_approve.models import ChangeRequestField
from django_approve.serializers import serialize_row_set
from django_approve.services import apply_field
from tests.models import Order, OrderLine


def _make_request(order, requested_by, *, old_value, new_value):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Order),
        object_id=order.pk,
        field_name="orderline",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=old_value,
        new_value=new_value,
        status=ApprovalStatusChoices.PENDING,
        requested_by=requested_by,
        approved_by=None,
    )


@pytest.mark.django_db
class TestApplyRowSet:
    @pytest.fixture
    def order(self):
        return mixer.blend(Order)

    def _snapshot(self, order):
        return serialize_row_set(OrderLine, OrderLine.objects.filter(order=order), fk_name="order")

    def test_applies_added_changed_and_removed_rows(self, order):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        kept = mixer.blend(OrderLine, order=order, sku="KEEP", price="1.00", receipt="")
        to_change = mixer.blend(OrderLine, order=order, sku="OLD", price="2.00", receipt="")
        to_remove = mixer.blend(OrderLine, order=order, sku="GONE", price="3.00", receipt="")
        old_value = self._snapshot(order)
        new_value = {
            "added": [{"sku": "NEW", "price": "9.00", "receipt": ""}],
            "changed": [{"pk": to_change.pk, "sku": "CHANGED", "price": "5.00", "receipt": ""}],
            "removed": [to_remove.pk],
        }
        cr = _make_request(order, requested_by=maker, old_value=old_value, new_value=new_value)

        apply_field(change_request=cr, reviewer=checker)

        skus = set(OrderLine.objects.filter(order=order).values_list("sku", flat=True))
        assert skus == {"KEEP", "CHANGED", "NEW"}
        assert OrderLine.objects.get(pk=to_change.pk).sku == "CHANGED"
        assert not OrderLine.objects.filter(pk=to_remove.pk).exists()
        assert OrderLine.objects.filter(pk=kept.pk).exists()

    def test_change_to_an_untouched_row_is_not_a_conflict(self, order):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        touched = mixer.blend(OrderLine, order=order, sku="OLD", price="2.00", receipt="")
        untouched = mixer.blend(OrderLine, order=order, sku="OTHER", price="1.00", receipt="")
        old_value = self._snapshot(order)
        untouched.sku = "SOMEONE-ELSE-CHANGED-THIS"
        untouched.save()
        new_value = {
            "added": [],
            "changed": [{"pk": touched.pk, "sku": "CHANGED", "price": "5.00", "receipt": ""}],
            "removed": [],
        }
        cr = _make_request(order, requested_by=maker, old_value=old_value, new_value=new_value)

        apply_field(change_request=cr, reviewer=checker)

        assert OrderLine.objects.get(pk=touched.pk).sku == "CHANGED"

    def test_an_invalid_added_row_raises_conflict_not_validation_error(self, order):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        kept = mixer.blend(OrderLine, order=order, sku="KEEP", price="1.00", receipt="")
        new_value = {
            "added": [{"sku": "X" * 50, "price": "9.00", "receipt": ""}],
            "changed": [],
            "removed": [kept.pk],
        }
        cr = _make_request(order, requested_by=maker, old_value=self._snapshot(order), new_value=new_value)

        with pytest.raises(ConflictError):
            apply_field(change_request=cr, reviewer=checker)

        assert OrderLine.objects.filter(pk=kept.pk).exists()

    def test_an_invalid_changed_row_raises_conflict_not_validation_error(self, order):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        touched = mixer.blend(OrderLine, order=order, sku="OLD", price="2.00", receipt="")
        new_value = {
            "added": [],
            "changed": [{"pk": touched.pk, "sku": "X" * 50, "price": "5.00", "receipt": ""}],
            "removed": [],
        }
        cr = _make_request(order, requested_by=maker, old_value=self._snapshot(order), new_value=new_value)

        with pytest.raises(ConflictError):
            apply_field(change_request=cr, reviewer=checker)

        assert OrderLine.objects.get(pk=touched.pk).sku == "OLD"

    def test_change_to_a_touched_row_raises_conflict(self, order):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        touched = mixer.blend(OrderLine, order=order, sku="OLD", price="2.00", receipt="")
        old_value = self._snapshot(order)
        touched.sku = "SOMEONE-ELSE-CHANGED-THIS"
        touched.save()
        new_value = {
            "added": [],
            "changed": [{"pk": touched.pk, "sku": "CHANGED", "price": "5.00", "receipt": ""}],
            "removed": [],
        }
        cr = _make_request(order, requested_by=maker, old_value=old_value, new_value=new_value)

        with pytest.raises(ConflictError):
            apply_field(change_request=cr, reviewer=checker)

        assert OrderLine.objects.get(pk=touched.pk).sku == "SOMEONE-ELSE-CHANGED-THIS"

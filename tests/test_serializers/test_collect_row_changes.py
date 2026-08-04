import pytest
from django.forms.models import inlineformset_factory
from mixer.backend.django import mixer

from django_approve.serializers import collect_row_changes
from tests.models import Order, OrderLine

RowFormSet = inlineformset_factory(
    Order,
    OrderLine,
    fields=["sku", "price"],
    can_delete=True,
    extra=1,
)


def _bind(order, rows, *, extra=1):
    prefix = "orderline_set"
    data = {
        f"{prefix}-TOTAL_FORMS": str(len(rows) + extra),
        f"{prefix}-INITIAL_FORMS": str(len(rows)),
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }
    for index, row in enumerate(rows):
        data[f"{prefix}-{index}-id"] = str(row["pk"]) if row.get("pk") else ""
        for name, value in row.items():
            if name == "pk":
                continue
            data[f"{prefix}-{index}-{name}"] = value
    return RowFormSet(data=data, instance=order, prefix=prefix)


@pytest.mark.django_db
class TestCollectRowChanges:
    def test_untouched_row_is_dropped(self):
        order = mixer.blend(Order)
        line = mixer.blend(OrderLine, order=order, sku="SKU-1", price="10.00")

        formset = _bind(order, [{"pk": line.pk, "sku": "SKU-1", "price": "10.00"}], extra=0)
        assert formset.is_valid(), formset.errors

        result = collect_row_changes(formset)
        assert result == {"added": [], "changed": [], "removed": []}

    def test_changed_row_carries_its_pk(self):
        order = mixer.blend(Order)
        line = mixer.blend(OrderLine, order=order, sku="SKU-1", price="10.00")

        formset = _bind(order, [{"pk": line.pk, "sku": "SKU-2", "price": "10.00"}], extra=0)
        assert formset.is_valid(), formset.errors

        result = collect_row_changes(formset)
        assert len(result["changed"]) == 1
        assert result["changed"][0]["pk"] == line.pk
        assert result["changed"][0]["sku"] == "SKU-2"

    def test_new_row_is_added_without_pk(self):
        order = mixer.blend(Order)

        formset = _bind(order, [], extra=1)
        formset.data = dict(formset.data)
        formset.data["orderline_set-0-sku"] = "SKU-1"
        formset.data["orderline_set-0-price"] = "10.00"
        assert formset.is_valid(), formset.errors

        result = collect_row_changes(formset)
        assert result["added"] == [{"sku": "SKU-1", "price": "10.00", "receipt": ""}]

    def test_deleted_row_goes_to_removed(self):
        order = mixer.blend(Order)
        line = mixer.blend(OrderLine, order=order, sku="SKU-1", price="10.00")

        formset = _bind(order, [{"pk": line.pk, "sku": "SKU-1", "price": "10.00"}], extra=0)
        formset.data = dict(formset.data)
        formset.data["orderline_set-0-DELETE"] = "on"
        assert formset.is_valid(), formset.errors

        result = collect_row_changes(formset)
        assert result["removed"] == [line.pk]

    def test_blank_extra_forms_are_ignored(self):
        order = mixer.blend(Order)

        formset = _bind(order, [], extra=3)
        assert formset.is_valid(), formset.errors

        result = collect_row_changes(formset)
        assert result == {"added": [], "changed": [], "removed": []}

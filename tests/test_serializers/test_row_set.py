import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer

from django_approve.serializers import serialize_row, serialize_row_set
from tests.models import Order, OrderLine


@pytest.mark.django_db
class TestSerializeRow:
    def test_parent_fk_is_excluded(self):
        order = mixer.blend(Order)
        line = mixer.blend(OrderLine, order=order, sku="SKU-1", price="10.00", receipt="")

        row = serialize_row(OrderLine, line, fk_name="order")

        assert "order" not in row

    def test_existing_row_carries_its_pk(self):
        order = mixer.blend(Order)
        line = mixer.blend(OrderLine, order=order, receipt="")

        row = serialize_row(OrderLine, line, fk_name="order")

        assert row["pk"] == line.pk

    def test_new_row_has_no_pk(self):
        order = mixer.blend(Order)
        line = OrderLine(order=order, sku="SKU-1", price="10.00")

        row = serialize_row(OrderLine, line, fk_name="order")

        assert "pk" not in row

    def test_empty_value_is_kept_not_dropped(self):
        order = mixer.blend(Order)
        line = OrderLine(order=order, sku="", price="0.00")

        row = serialize_row(OrderLine, line, fk_name="order")

        assert row["sku"] == ""

    def test_file_field_is_staged_and_stored_by_name(self):
        order = mixer.blend(Order)
        line = OrderLine(order=order, sku="SKU-1", price="10.00")
        line.receipt = SimpleUploadedFile("r.txt", b"hi")

        row = serialize_row(OrderLine, line, fk_name="order")

        field = OrderLine._meta.get_field("receipt")
        assert row["receipt"].endswith(".txt")
        assert field.storage.exists(row["receipt"])


@pytest.mark.django_db
class TestSerializeRowSet:
    def test_serializes_every_row(self):
        order = mixer.blend(Order)
        line_a = mixer.blend(OrderLine, order=order, receipt="")
        line_b = mixer.blend(OrderLine, order=order, receipt="")

        rows = serialize_row_set(OrderLine, [line_a, line_b], fk_name="order")

        assert [row["pk"] for row in rows] == [line_a.pk, line_b.pk]

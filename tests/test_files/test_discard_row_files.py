import pytest
from django.core.files.base import ContentFile

from django_approve.files import discard_payload_files, discard_row_files
from tests.models import Order, OrderLine


class TestDiscardRowFiles:
    def _field(self):
        return OrderLine._meta.get_field("receipt")

    def test_deletes_every_row_file(self):
        field = self._field()
        first = field.storage.save("receipts/a.txt", ContentFile(b"a"))
        second = field.storage.save("receipts/b.txt", ContentFile(b"b"))

        discard_row_files(OrderLine, [{"sku": "A", "receipt": first}, {"sku": "B", "receipt": second}])

        assert not field.storage.exists(first)
        assert not field.storage.exists(second)

    def test_pk_key_is_not_treated_as_a_field(self):
        discard_row_files(OrderLine, [{"pk": 1, "sku": "A", "receipt": ""}])

    def test_keeps_a_value_the_row_already_carried(self):
        field = self._field()
        live = field.storage.save("receipts/live.txt", ContentFile(b"live"))
        staged = field.storage.save("receipts/staged.txt", ContentFile(b"staged"))

        discard_row_files(
            OrderLine,
            [{"pk": 1, "sku": "A", "receipt": live}, {"pk": 2, "sku": "B", "receipt": staged}],
            {1: {"pk": 1, "sku": "OLD", "receipt": live}, 2: {"pk": 2, "sku": "B", "receipt": ""}},
        )

        assert field.storage.exists(live)
        assert not field.storage.exists(staged)

    def test_a_snapshotless_row_keeps_nothing(self):
        field = self._field()
        staged = field.storage.save("receipts/new.txt", ContentFile(b"new"))

        discard_row_files(OrderLine, [{"sku": "A", "receipt": staged}], {1: {"pk": 1, "receipt": staged}})

        assert not field.storage.exists(staged)


@pytest.mark.django_db
class TestDiscardPayloadFilesWithRowSet:
    def test_discards_files_nested_under_a_row_set_key(self):
        field = OrderLine._meta.get_field("receipt")
        staged = field.storage.save("receipts/c.txt", ContentFile(b"c"))
        payload = {"number": "A-1", "orderline": [{"sku": "A", "receipt": staged}]}

        discard_payload_files(Order, payload)

        assert not field.storage.exists(staged)

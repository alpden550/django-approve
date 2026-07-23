import pytest
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ChangeRequestField
from django_approve.serializers import describe_change, nonempty_items
from tests.models import Sample


class TestNonemptyItems:
    def test_keeps_falsy_data_and_drops_empties(self):
        payload = {"a": None, "b": "", "c": [], "d": {}, "zero": 0, "flag": False, "text": "x"}

        assert nonempty_items(payload) == [("zero", 0), ("flag", False), ("text", "x")]

    def test_missing_payload_is_empty(self):
        assert nonempty_items(None) == []


@pytest.mark.django_db
class TestDescribeChange:
    def _change_request(self, **extra):
        sample = mixer.blend(Sample)
        return ChangeRequestField(
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            **extra,
        )

    def test_update(self):
        change_request = self._change_request(
            change_type=ChangeTypeChoices.UPDATE,
            field_name="amount",
            old_value=10,
            new_value=20,
        )

        assert describe_change(change_request) == "amount: 10 → 20"

    def test_create(self):
        change_request = self._change_request(
            change_type=ChangeTypeChoices.CREATE,
            payload={"name": "Foo", "amount": 5},
        )

        result = describe_change(change_request)

        assert result.startswith("+ ")
        assert "name=Foo" in result
        assert "amount=5" in result

    def test_delete(self):
        change_request = self._change_request(
            change_type=ChangeTypeChoices.DELETE,
            payload={"name": "Bar"},
        )

        result = describe_change(change_request)

        assert result.startswith("− ")  # noqa: RUF001
        assert "name=Bar" in result

    def test_empty_payload_values_are_skipped(self):
        change_request = self._change_request(
            change_type=ChangeTypeChoices.CREATE,
            payload={"name": "Foo", "note": "", "tags": []},
        )

        assert describe_change(change_request) == "+ sample (name=Foo)"

    def test_is_not_truncated(self):
        change_request = self._change_request(
            change_type=ChangeTypeChoices.UPDATE,
            field_name="name",
            old_value="x" * 100,
            new_value="y" * 100,
        )

        assert describe_change(change_request).endswith("y" * 100)

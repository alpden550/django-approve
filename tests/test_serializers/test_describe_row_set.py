import pytest
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.fields import resolve_row_set_rel
from django_approve.models import ChangeRequestField
from django_approve.serializers import (
    describe_change,
    describe_row_set,
    resolve_display_value,
)
from tests.models import Order, OrderLine


class TestDescribeRowSet:
    def test_reads_as_a_count_summary_not_json(self):
        rel = resolve_row_set_rel(Order, "orderline")
        new_value = {
            "added": [{"sku": "A"}, {"sku": "B"}, {"sku": "C"}],
            "changed": [{"pk": 1, "sku": "D"}],
            "removed": [2],
        }

        result = describe_row_set(rel, new_value=new_value)

        assert result == f"{OrderLine._meta.verbose_name_plural}: +3, ~1, −1"

    def test_missing_new_value_reads_as_all_zero(self):
        rel = resolve_row_set_rel(Order, "orderline")

        result = describe_row_set(rel, new_value=None)

        assert result == f"{OrderLine._meta.verbose_name_plural}: +0, ~0, −0"


@pytest.mark.django_db
class TestDescribeChangeForRowSet:
    def test_update_on_a_row_set_field_uses_describe_row_set(self):
        order = mixer.blend(Order)
        change_request = ChangeRequestField(
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            change_type=ChangeTypeChoices.UPDATE,
            field_name="orderline",
            old_value=[],
            new_value={"added": [{"sku": "A"}], "changed": [], "removed": []},
        )

        result = describe_change(change_request)

        assert result == f"{OrderLine._meta.verbose_name_plural}: +1, ~0, −0"
        assert "{" not in result

    def test_create_payload_row_set_reads_as_a_count_not_json(self):
        order = mixer.blend(Order)
        change_request = ChangeRequestField(
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            change_type=ChangeTypeChoices.CREATE,
            field_name="",
            payload={"number": "A-1", "orderline": [{"sku": "A"}, {"sku": "B"}]},
        )

        result = describe_change(change_request)

        assert f"orderline=2 {OrderLine._meta.verbose_name_plural}" in result
        assert "{" not in result


class TestResolveDisplayValueForRowSet:
    def test_single_row_uses_the_singular_verbose_name(self):
        assert resolve_display_value(Order, "orderline", [{"sku": "A"}]) == f"1 {OrderLine._meta.verbose_name}"

    def test_missing_value_reads_as_zero(self):
        assert resolve_display_value(Order, "orderline", None) == f"0 {OrderLine._meta.verbose_name_plural}"

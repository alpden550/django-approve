import pytest
from django.contrib.auth.models import Group
from mixer.backend.django import mixer

from django_approve.serializers import format_change_rows
from tests.models import Order, Sample


class TestPlainField:
    def test_replacing_a_value_reads_as_changed(self):
        assert format_change_rows(Order, "number", "A-1", "A-2") == [("changed", "A-1 → A-2")]

    def test_setting_an_empty_value_reads_as_added(self):
        assert format_change_rows(Order, "number", "", "A-2") == [("added", "A-2")]

    def test_clearing_a_value_reads_as_removed(self):
        assert format_change_rows(Order, "number", "A-1", "") == [("removed", "A-1")]

    def test_a_falsy_but_present_value_is_not_mistaken_for_empty(self):
        assert format_change_rows(Order, "number", 0, 1) == [("changed", "0 → 1")]

    def test_an_unknown_model_falls_back_to_the_raw_values(self):
        assert format_change_rows(None, "number", "A-1", "A-2") == [("changed", "A-1 → A-2")]


@pytest.mark.django_db
class TestForeignKey:
    def test_a_replaced_fk_is_labelled_by_its_targets(self):
        old_owner = mixer.blend("auth.User", username="old-owner")
        new_owner = mixer.blend("auth.User", username="new-owner")

        rows = format_change_rows(Sample, "owner", old_owner.pk, new_owner.pk)

        assert rows == [("changed", f"{old_owner} → {new_owner}")]

    def test_a_cleared_fk_reads_as_removed_and_shows_what_goes(self):
        old_owner = mixer.blend("auth.User", username="old-owner")

        assert format_change_rows(Sample, "owner", old_owner.pk, None) == [("removed", str(old_owner))]

    def test_a_newly_set_fk_reads_as_added(self):
        new_owner = mixer.blend("auth.User", username="new-owner")

        assert format_change_rows(Sample, "owner", None, new_owner.pk) == [("added", str(new_owner))]


@pytest.mark.django_db
class TestManyToMany:
    @pytest.fixture
    def groups(self):
        return [mixer.blend(Group, name=name) for name in ("alpha", "beta", "gamma")]

    def test_only_the_touched_members_are_listed(self, groups):
        alpha, beta, gamma = groups

        rows = format_change_rows(Sample, "tags", [alpha.pk, beta.pk], [alpha.pk, gamma.pk])

        assert rows == [("added", "gamma"), ("removed", "beta")]

    def test_an_untouched_set_lists_nothing(self, groups):
        alpha, beta, _ = groups

        assert format_change_rows(Sample, "tags", [alpha.pk, beta.pk], [alpha.pk, beta.pk]) == []

    def test_a_member_deleted_since_the_request_is_named_by_id(self, groups):
        alpha, _, _ = groups

        rows = format_change_rows(Sample, "tags", [alpha.pk, 404], [alpha.pk])

        assert rows == [("removed", "id=404 (deleted)")]


@pytest.mark.django_db
class TestRowSet:
    def test_a_row_set_is_split_row_by_row(self):
        old_value = [{"sku": "A", "price": "1.00", "pk": 3}]
        new_value = {"added": [], "changed": [], "removed": [3]}

        rows = format_change_rows(Order, "orderline", old_value, new_value)

        assert rows == [("removed", "sku='A', price='1.00'")]

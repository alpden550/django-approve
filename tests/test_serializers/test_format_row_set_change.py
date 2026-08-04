from django_approve.serializers import format_row, format_row_set_change


class TestFormatRow:
    def test_drops_the_pk_and_keeps_the_scalar_fields(self):
        assert format_row({"sku": "A-1", "quantity": 2, "pk": 7}) == "sku='A-1', quantity=2"

    def test_a_row_with_only_a_pk_reads_as_empty(self):
        assert format_row({"pk": 7}) == ""


class TestFormatRowSetChange:
    OLD = [
        {"sku": "1", "quantity": 1, "pk": 4},
        {"sku": "2", "quantity": 2, "pk": 5},
        {"sku": "3", "quantity": 3, "pk": 6},
    ]

    def test_removed_pks_are_resolved_against_the_old_snapshot(self):
        new_value = {"added": [], "changed": [], "removed": [5, 6]}

        result = format_row_set_change(self.OLD, new_value)

        assert result == [("removed", "sku='2', quantity=2"), ("removed", "sku='3', quantity=3")]

    def test_a_removed_pk_missing_from_the_snapshot_falls_back_to_its_id(self):
        new_value = {"added": [], "changed": [], "removed": [99]}

        assert format_row_set_change(self.OLD, new_value) == [("removed", "id=99")]

    def test_added_changed_and_removed_are_labelled_in_that_order(self):
        new_value = {
            "added": [{"sku": "4", "quantity": 4}],
            "changed": [{"sku": "1", "quantity": 9, "pk": 4}],
            "removed": [5],
        }

        result = format_row_set_change(self.OLD, new_value)

        assert [action for action, _ in result] == ["added", "changed", "removed"]
        assert result[0][1] == "sku='4', quantity=4"
        assert result[1][1] == "sku='1', quantity=9"

    def test_an_empty_request_renders_no_rows(self):
        assert format_row_set_change(self.OLD, None) == []

    def test_a_missing_old_snapshot_still_renders_the_added_rows(self):
        new_value = {"added": [{"sku": "4", "quantity": 4}], "changed": [], "removed": [5]}

        assert format_row_set_change(None, new_value) == [("added", "sku='4', quantity=4"), ("removed", "id=5")]

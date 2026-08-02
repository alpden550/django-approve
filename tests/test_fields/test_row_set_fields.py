from django_approve.fields import (
    get_approvable_fields,
    get_candidate_fields,
    get_row_set_fields,
    resolve_row_set_rel,
)
from django_approve.registry import ApprovalRegistry
from tests.models import Order, OrderLine, PremiumOrder


class TestRowSetFields:
    def test_reverse_fk_is_a_candidate(self):
        assert "orderline" in get_candidate_fields(Order)

    def test_reverse_fk_with_hidden_related_name_is_excluded(self):
        assert "ordernote" not in get_row_set_fields(Order)

    def test_reverse_fk_with_non_editable_fk_is_excluded(self):
        assert "orderaudit" not in get_row_set_fields(Order)

    def test_parent_link_reverse_is_excluded(self):
        assert "premiumorder" not in get_row_set_fields(Order)


class TestResolveRowSetRel:
    def test_resolves_reverse_fk_by_rel_name(self):
        rel = resolve_row_set_rel(Order, "orderline")

        assert rel is not None
        assert rel.related_model is OrderLine

    def test_returns_none_for_scalar_field(self):
        assert resolve_row_set_rel(Order, "number") is None

    def test_returns_none_for_unknown_name(self):
        assert resolve_row_set_rel(Order, "missing") is None


class TestApprovableRowSetFields:
    def test_whitelist_without_rel_name_excludes_it(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Order, fields=["number"])
        monkeypatch.setattr("django_approve.fields.registry", reg)

        assert "orderline" not in get_approvable_fields(Order)

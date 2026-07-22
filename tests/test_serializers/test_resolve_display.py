import pytest
from django.contrib.auth.models import Group, User
from mixer.backend.django import mixer

from tests.models import Sample


@pytest.mark.django_db
class TestResolveDisplayValue:
    def test_scalar_field_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "amount", 7) == 7

    def test_unknown_field_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "nonexistent", "x") == "x"

    def test_none_model_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(None, "owner", 5) == 5

    def test_fk_resolves_to_str(self):
        from django_approve.serializers import resolve_display_value

        owner = mixer.blend(User, username="alice")

        assert resolve_display_value(Sample, "owner", owner.pk) == str(owner)

    def test_fk_none_returns_none(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "owner", None) is None

    def test_fk_missing_target_returns_deleted_marker(self):
        from django_approve.serializers import resolve_display_value

        owner = mixer.blend(User)
        owner_pk = owner.pk
        owner.delete()

        assert resolve_display_value(Sample, "owner", owner_pk) == f"id={owner_pk} (deleted)"

    def test_m2m_resolves_to_joined_labels_in_order(self):
        from django_approve.serializers import resolve_display_value

        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")

        result = resolve_display_value(Sample, "tags", [group_a.pk, group_b.pk])

        assert result == "alpha, beta"

    def test_m2m_empty_list_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "tags", []) == []

    def test_m2m_missing_target_uses_deleted_marker(self):
        from django_approve.serializers import resolve_display_value

        group = mixer.blend(Group, name="alpha")
        missing_pk = group.pk + 1000

        result = resolve_display_value(Sample, "tags", [group.pk, missing_pk])

        assert result == f"alpha, id={missing_pk} (deleted)"

    def test_m2m_field_with_scalar_raw_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "tags", 5) == 5

    def test_fk_field_with_list_raw_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "owner", [1, 2]) == [1, 2]

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from django_approve.fields import get_approvable_fields, prune_tracked_fields
from django_approve.registry import ApprovalRegistry
from tests.models import Sample
from tests.test_fields.helpers import FIELD_NAME_POOL


class TestPruneTrackedFields:
    @pytest.fixture
    def registered_sample(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return reg

    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(tracked_fields=st.lists(st.sampled_from(FIELD_NAME_POOL)))
    def test_prune_tracked_fields_keeps_only_approvable_names_in_order(self, registered_sample, tracked_fields):
        valid = set(get_approvable_fields(Sample))

        pruned = prune_tracked_fields(Sample, tracked_fields)

        assert pruned == [name for name in tracked_fields if name in valid]

    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(tracked_fields=st.lists(st.sampled_from(FIELD_NAME_POOL)))
    def test_prune_tracked_fields_is_idempotent(self, registered_sample, tracked_fields):
        once = prune_tracked_fields(Sample, tracked_fields)

        assert prune_tracked_fields(Sample, once) == once

import pytest
from django.contrib.contenttypes.models import ContentType
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from django_approve.fields import (
    get_approvable_fields,
    get_candidate_fields,
    prune_tracked_fields,
    tracks_create,
    tracks_delete,
)
from django_approve.models import ApprovalConfig
from django_approve.registry import ApprovalRegistry
from tests.models import Crew, Photo, Sample

EXPECTED_CANDIDATES = ["name", "amount", "owner", "attachment", "event_date", "price", "tags"]
FIELD_NAME_POOL = [*EXPECTED_CANDIDATES, "invalid", "missing", "unknown"]


def test_candidate_fields_are_concrete_editable_supported():
    assert get_candidate_fields(Sample) == EXPECTED_CANDIDATES


@pytest.mark.parametrize("excluded", ["id", "created", "updated", "readonly"])
def test_candidate_fields_exclude(excluded):
    assert excluded not in get_candidate_fields(Sample)


def test_candidate_fields_include_auto_created_m2m():
    assert "tags" in get_candidate_fields(Sample)


def test_candidate_fields_include_file_field():
    assert "attachment" in get_candidate_fields(Sample)


def test_candidate_fields_include_image_field():
    assert "image" in get_candidate_fields(Photo)


def test_candidate_fields_exclude_m2m_with_custom_through():
    assert "members" not in get_candidate_fields(Crew)


def test_candidate_fields_exclude_non_editable_m2m():
    assert "frozen_tags" not in get_candidate_fields(Crew)


@pytest.fixture
def fresh_registry(monkeypatch):
    reg = ApprovalRegistry()
    monkeypatch.setattr("django_approve.fields.registry", reg)
    return reg


def test_approvable_fields_all_when_unrestricted(fresh_registry):
    fresh_registry.register(Sample)

    assert get_approvable_fields(Sample) == EXPECTED_CANDIDATES


def test_approvable_fields_intersect_whitelist_preserving_candidate_order(fresh_registry):
    fresh_registry.register(Sample, fields=["amount", "name", "missing"])

    assert get_approvable_fields(Sample) == ["name", "amount"]


@pytest.fixture
def registered_sample(monkeypatch):
    reg = ApprovalRegistry()
    reg.register(Sample)
    monkeypatch.setattr("django_approve.fields.registry", reg)
    return reg


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(tracked_fields=st.lists(st.sampled_from(FIELD_NAME_POOL)))
def test_prune_tracked_fields_keeps_only_approvable_names_in_order(registered_sample, tracked_fields):
    valid = set(get_approvable_fields(Sample))

    pruned = prune_tracked_fields(Sample, tracked_fields)

    assert pruned == [name for name in tracked_fields if name in valid]


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(tracked_fields=st.lists(st.sampled_from(FIELD_NAME_POOL)))
def test_prune_tracked_fields_is_idempotent(registered_sample, tracked_fields):
    once = prune_tracked_fields(Sample, tracked_fields)

    assert prune_tracked_fields(Sample, once) == once


@pytest.mark.django_db
class TestObjectApprovalFlags:
    def _config(self, **kwargs):
        return ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Sample),
            **kwargs,
        )

    def test_tracks_create_true_when_enabled_and_flag_on(self):
        self._config(is_enabled=True, track_create=True)
        assert tracks_create(Sample) is True

    def test_tracks_create_false_when_flag_off(self):
        self._config(is_enabled=True, track_create=False)
        assert tracks_create(Sample) is False

    def test_tracks_create_false_when_config_disabled(self):
        self._config(is_enabled=False, track_create=True)
        assert tracks_create(Sample) is False

    def test_tracks_create_false_when_no_config(self):
        assert tracks_create(Sample) is False

    def test_tracks_delete_true_when_enabled_and_flag_on(self):
        self._config(is_enabled=True, track_delete=True)
        assert tracks_delete(Sample) is True

    def test_tracks_delete_false_when_config_disabled(self):
        self._config(is_enabled=False, track_delete=True)
        assert tracks_delete(Sample) is False

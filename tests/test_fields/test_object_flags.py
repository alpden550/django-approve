import pytest
from django.contrib.contenttypes.models import ContentType

from django_approve.fields import tracks_create, tracks_delete
from django_approve.models import ApprovalConfig
from tests.models import Sample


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

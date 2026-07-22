import pytest

from django_approve.models import ApprovalConfig
from tests.test_models.helpers import ct


@pytest.mark.django_db
class TestApprovalConfigObjectFlags:
    def test_track_flags_default_to_false(self):
        config = ApprovalConfig.objects.create(content_type=ct())

        assert config.track_create is False
        assert config.track_delete is False

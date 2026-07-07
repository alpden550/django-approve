import pytest
from django.contrib.contenttypes.models import ContentType

from django_approve.admin.forms import ApprovalConfigForm
from django_approve.models import ApprovalConfig
from django_approve.registry import ApprovalRegistry
from tests.models import Sample


@pytest.mark.django_db
class TestApprovalConfigFormObjectFlags:
    def test_form_saves_track_flags(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        config = ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Sample),
        )
        form = ApprovalConfigForm(
            data={
                "content_type": config.content_type_id,
                "is_enabled": True,
                "track_create": True,
                "track_delete": True,
                "tracked_fields": [],
            },
            instance=config,
        )

        assert form.is_valid(), form.errors
        saved = form.save()
        assert saved.track_create is True
        assert saved.track_delete is True

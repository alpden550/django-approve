from datetime import timedelta

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.db.models.signals import post_delete
from django.utils import timezone
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.models import ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.signals import cleanup_orphan_requests
from tests.models import Sample


def _request_for(obj, status=ApprovalStatusChoices.PENDING):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(type(obj)),
        object_id=obj.pk,
        field_name="amount",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=1,
        new_value=2,
        status=status,
    )


@pytest.mark.django_db
class TestOrphanCleanup:
    @pytest.fixture(autouse=True)
    def orphan_cleanup(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.signals.registry", reg)
        post_delete.connect(cleanup_orphan_requests, sender=Sample)
        yield
        post_delete.disconnect(cleanup_orphan_requests, sender=Sample)

    def test_deleting_target_marks_pending_request_deleted(self):
        sample = mixer.blend(Sample)
        request = _request_for(sample)

        sample.delete()

        request.refresh_from_db()
        assert request.status == ApprovalStatusChoices.DELETED

    def test_orphan_cleanup_bumps_updated(self):
        sample = mixer.blend(Sample)
        request = _request_for(sample)
        stale = timezone.now() - timedelta(days=1)
        ChangeRequestField.objects.filter(pk=request.pk).update(updated=stale)

        sample.delete()

        request.refresh_from_db()
        assert request.updated > stale

    def test_orphan_cleanup_keeps_terminal_requests(self):
        sample = mixer.blend(Sample)
        approved = _request_for(sample, status=ApprovalStatusChoices.APPROVED)
        rejected = _request_for(sample, status=ApprovalStatusChoices.REJECTED)

        sample.delete()

        approved.refresh_from_db()
        rejected.refresh_from_db()
        assert approved.status == ApprovalStatusChoices.APPROVED
        assert rejected.status == ApprovalStatusChoices.REJECTED

    def test_orphan_cleanup_scoped_to_deleted_object(self):
        sample = mixer.blend(Sample)
        other = mixer.blend(Sample)
        survivor = _request_for(other)

        sample.delete()

        survivor.refresh_from_db()
        assert survivor.status == ApprovalStatusChoices.PENDING

    def test_orphan_cleanup_discards_staged_update_file(self, django_capture_on_commit_callbacks):
        sample = mixer.blend(Sample)
        field = Sample._meta.get_field("attachment")
        staged = field.storage.save("files/orphan.txt", ContentFile(b"x"))
        cr = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="attachment",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=sample.attachment.name,
            new_value=staged,
            status=ApprovalStatusChoices.PENDING,
        )

        with django_capture_on_commit_callbacks(execute=True):
            sample.delete()

        cr.refresh_from_db()
        assert cr.status == ApprovalStatusChoices.DELETED
        assert not field.storage.exists(staged)

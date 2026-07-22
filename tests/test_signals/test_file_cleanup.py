import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.cons import ApprovalStatusChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from tests.helpers import FakeForm, SampleAdmin, post_request, request_as
from tests.models import Sample


@pytest.mark.django_db
class TestFileCleanupOnTerminal:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture(autouse=True)
    def tracked_attachment(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["attachment"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    @pytest.fixture
    def checker(self):
        return mixer.blend("auth.User")

    def _submit_file_update(self, sample_admin, maker):
        sample = mixer.blend(Sample)
        old_name = sample.attachment.name
        upload = SimpleUploadedFile("new.txt", b"new")
        form = FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload
        sample_admin.save_model(request_as(maker), sample, form, change=True)
        cr = ChangeRequestField.objects.get(object_id=sample.pk)
        return cr, old_name

    def test_reject_deletes_staged_file_but_keeps_old(
        self, sample_admin, change_admin, maker, checker, django_capture_on_commit_callbacks
    ):
        cr, old_name = self._submit_file_update(sample_admin, maker)
        field = Sample._meta.get_field("attachment")
        assert field.storage.exists(cr.new_value)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(
                post_request(checker, {"confirm_reject": "1", "decision_note": "no"}),
                ChangeRequestField.objects.filter(pk=cr.pk),
            )

        assert not field.storage.exists(cr.new_value)
        assert field.storage.exists(old_name)

    def test_author_cancel_deletes_staged_file_but_keeps_old(
        self, sample_admin, change_admin, maker, django_capture_on_commit_callbacks
    ):
        cr, old_name = self._submit_file_update(sample_admin, maker)
        field = Sample._meta.get_field("attachment")
        cr.status = ApprovalStatusChoices.CANCELLED
        form = FakeForm(changed_data=["status"], cleaned_data={})

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.save_model(post_request(maker), cr, form, change=True)

        assert not field.storage.exists(cr.new_value)
        assert field.storage.exists(old_name)

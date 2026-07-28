import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import modelform_factory
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from tests.helpers import (
    NEW_AMOUNT,
    OLD_AMOUNT,
    FakeForm,
    S,
    SampleAdmin,
    TeamAdmin,
    request_as,
)
from tests.models import Sample, Team
from tests.test_admin.test_helpers import media_files


@pytest.mark.django_db
class TestApprovalAdminMixinSaveModel:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def tracked_amount(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["amount"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_save_model_creates_pending_request_and_reverts_tracked_field(self, sample_admin, tracked_amount, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        form = FakeForm(changed_data=["amount"], cleaned_data={"amount": NEW_AMOUNT})
        sample.amount = NEW_AMOUNT

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        change_request = ChangeRequestField.objects.get(
            content_type=ContentType.objects.get_for_model(Sample), object_id=sample.pk
        )
        assert change_request.field_name == "amount"
        assert change_request.old_value == OLD_AMOUNT
        assert change_request.new_value == NEW_AMOUNT
        assert change_request.status == S.PENDING
        assert change_request.requested_by == maker
        assert sample.amount == OLD_AMOUNT

    def test_save_model_skips_untracked_field(self, sample_admin, maker):
        sample = mixer.blend(Sample, name="old")
        form = FakeForm(changed_data=["name"], cleaned_data={"name": "new"})
        sample.name = "new"

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        assert not ChangeRequestField.objects.exists()
        sample.refresh_from_db()
        assert sample.name == "new"

    def test_save_model_does_not_duplicate_when_field_already_pending(self, sample_admin, tracked_amount, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        winner = mixer.blend("auth.User")
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="amount",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=OLD_AMOUNT,
            new_value=NEW_AMOUNT,
            status=S.PENDING,
            requested_by=winner,
        )
        form = FakeForm(changed_data=["amount"], cleaned_data={"amount": 99})
        sample.amount = 99
        request = request_as(maker)

        sample_admin.save_model(request, sample, form, change=True)

        requests = ChangeRequestField.objects.filter(
            content_type=ContentType.objects.get_for_model(Sample), object_id=sample.pk
        )
        assert requests.count() == 1
        assert requests.get().requested_by == winner
        assert sample.amount == OLD_AMOUNT
        warnings = [m.message for m in request._messages]
        assert any("amount" in message for message in warnings)

    def test_get_readonly_fields_locks_pending_field(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="amount",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=OLD_AMOUNT,
            new_value=NEW_AMOUNT,
            status=S.PENDING,
            requested_by=maker,
        )

        readonly = sample_admin.get_readonly_fields(request_as(maker), sample)

        assert "amount" in readonly


@pytest.mark.django_db
class TestApprovalAdminMixinSaveModelFile:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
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

    def test_save_model_stages_uploaded_file_and_reverts(self, sample_admin, tracked_attachment, maker):
        sample = mixer.blend(Sample)
        original_name = sample.attachment.name
        upload = SimpleUploadedFile("new.txt", b"new-bytes")
        form = FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        cr = ChangeRequestField.objects.get(content_type=ContentType.objects.get_for_model(Sample), object_id=sample.pk)
        field = Sample._meta.get_field("attachment")
        assert cr.field_name == "attachment"
        assert cr.old_value == original_name
        assert cr.new_value.endswith(".txt")
        assert cr.new_value != original_name
        assert field.storage.exists(cr.new_value)
        assert sample.attachment.name == original_name

    def test_apply_update_attaches_staged_file(self, sample_admin, tracked_attachment, maker):
        sample = mixer.blend(Sample)
        upload = SimpleUploadedFile("new.txt", b"new-bytes")
        form = FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload
        sample_admin.save_model(request_as(maker), sample, form, change=True)
        cr = ChangeRequestField.objects.get(object_id=sample.pk)
        checker = mixer.blend("auth.User")

        from django_approve.services import apply_field

        apply_field(cr, checker)

        sample.refresh_from_db()
        assert sample.attachment.name == cr.new_value
        with sample.attachment.open() as fh:
            assert fh.read() == b"new-bytes"

    def test_duplicate_pending_update_discards_staged_file(self, sample_admin, tracked_attachment, maker):
        sample = mixer.blend(Sample)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="attachment",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=sample.attachment.name,
            new_value="files/existing.txt",
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )
        before = media_files()
        upload = SimpleUploadedFile("dupe.txt", b"dupe")
        form = FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        assert media_files() == before
        assert ChangeRequestField.objects.filter(object_id=sample.pk).count() == 1


@pytest.mark.django_db
class TestApprovalAdminMixinSaveModelM2M:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def tracked_tags(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["tags"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_save_model_creates_pending_request_for_m2m(self, sample_admin, tracked_tags, maker):
        sample = mixer.blend(Sample)
        old_group = mixer.blend(Group)
        new_group = mixer.blend(Group)
        sample.tags.set([old_group])
        form = FakeForm(changed_data=["tags"], cleaned_data={"tags": [new_group]})

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        change_request = ChangeRequestField.objects.get(
            content_type=ContentType.objects.get_for_model(Sample), object_id=sample.pk
        )
        assert change_request.field_name == "tags"
        assert change_request.old_value == [old_group.pk]
        assert change_request.new_value == [new_group.pk]
        assert change_request.status == S.PENDING

    def test_save_model_reverts_m2m_cleaned_data_to_original_set(self, sample_admin, tracked_tags, maker):
        sample = mixer.blend(Sample)
        old_group = mixer.blend(Group)
        new_group = mixer.blend(Group)
        sample.tags.set([old_group])
        form = FakeForm(changed_data=["tags"], cleaned_data={"tags": [new_group]})

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        assert form.cleaned_data["tags"] == [old_group]

    def test_save_model_m2m_conflict_does_not_duplicate_but_still_reverts(self, sample_admin, tracked_tags, maker):
        sample = mixer.blend(Sample)
        old_group = mixer.blend(Group)
        new_group = mixer.blend(Group)
        sample.tags.set([old_group])
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="tags",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[old_group.pk],
            new_value=[new_group.pk],
            status=S.PENDING,
            requested_by=maker,
        )
        form = FakeForm(changed_data=["tags"], cleaned_data={"tags": [new_group]})

        sample_admin.save_model(request_as(maker), sample, form, change=True)

        assert ChangeRequestField.objects.filter(field_name="tags").count() == 1
        assert form.cleaned_data["tags"] == [old_group]


@pytest.mark.django_db
class TestApprovalAdminMixinUpdateM2MWriteBack:
    @pytest.fixture
    def team_admin(self):
        return TeamAdmin(Team, AdminSite())

    @pytest.fixture
    def tracked_team_tags(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Team)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Team),
            tracked_fields=["tags"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_diverted_m2m_update_leaves_db_set_unchanged(self, team_admin, tracked_team_tags, maker):
        old_group = mixer.blend(Group)
        new_group = mixer.blend(Group)
        team = Team.objects.create(name="t")
        team.tags.set([old_group])
        request = request_as(maker)
        form_class = modelform_factory(Team, fields=["name", "tags"])
        form = form_class(data={"name": "t", "tags": [new_group.pk]}, instance=team)
        assert form.is_valid()
        form.save(commit=False)

        team_admin.save_model(request, team, form, change=True)
        team_admin.save_related(request, form, [], change=True)

        assert set(team.tags.all()) == {old_group}
        cr = ChangeRequestField.objects.get(field_name="tags", change_type=ChangeTypeChoices.UPDATE)
        assert cr.old_value == [old_group.pk]
        assert cr.new_value == [new_group.pk]
        assert cr.status == S.PENDING

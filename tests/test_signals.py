import pytest
from django.contrib import admin
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.signals import post_delete
from django.test import RequestFactory, override_settings
from mixer.backend.django import mixer

from django_approve import signals
from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.admin.mixins import ApprovalAdminMixin
from django_approve.config import conf
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.serializers import compute_payload_hash, serialize_object
from django_approve.signals import (
    cleanup_orphan_requests,
    ensure_approval_group,
    sync_approval_configs,
)
from tests.models import Sample, Widget

EXPECTED_CODENAMES = {
    "view_changerequestfield",
    "change_changerequestfield",
    "view_approvalconfig",
    "change_approvalconfig",
}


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


@pytest.mark.django_db
class TestSyncApprovalConfigs:
    @pytest.fixture
    def registered_sample(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample, fields=["amount", "name"])
        monkeypatch.setattr("django_approve.signals.registry", reg)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return reg

    def test_sync_creates_config_for_registered_model(self, registered_sample):
        sync_approval_configs(sender=None)

        config = ApprovalConfig.objects.get(content_type=ContentType.objects.get_for_model(Sample))
        assert config.tracked_fields == []

    def test_sync_prunes_tracked_fields_no_longer_approvable(self, registered_sample):
        config = mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["amount", "owner"],
        )

        sync_approval_configs(sender=None)

        config.refresh_from_db()
        assert config.tracked_fields == ["amount"]

    def test_sync_deletes_orphaned_enabled_configs(self):
        orphan = mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            is_enabled=True,
        )

        sync_approval_configs(sender=None)

        assert not ApprovalConfig.objects.filter(pk=orphan.pk).exists()


@pytest.mark.django_db
class TestEnsureApprovalGroup:
    def test_creates_group_with_permissions(self):
        Group.objects.filter(name=conf.GROUP_NAME).delete()

        ensure_approval_group(sender=None)

        group = Group.objects.get(name=conf.GROUP_NAME)
        codenames = set(group.permissions.values_list("codename", flat=True))
        assert codenames == EXPECTED_CODENAMES

    @override_settings(APPROVE_AUTO_CREATE_GROUP=False)
    def test_skips_when_disabled(self):
        Group.objects.filter(name=conf.GROUP_NAME).delete()

        ensure_approval_group(sender=None)

        assert not Group.objects.filter(name=conf.GROUP_NAME).exists()

    def test_resets_unexpected_permissions(self):
        group, _ = Group.objects.get_or_create(name=conf.GROUP_NAME)
        group.permissions.set(Permission.objects.exclude(codename__in=["view_changerequestfield"]))

        ensure_approval_group(sender=None)

        codenames = set(group.permissions.values_list("codename", flat=True))
        assert codenames == EXPECTED_CODENAMES


OLD_AMOUNT = 10
NEW_AMOUNT = 20


class _SampleAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


class _FakeForm:
    def __init__(self, changed_data, cleaned_data):
        self.changed_data = changed_data
        self.cleaned_data = cleaned_data


def _admin_request(user, *, post=False):
    factory = RequestFactory()
    request = factory.post("/", {}) if post else factory.get("/")
    request.user = user
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


@pytest.mark.django_db
class TestRequestSignals:
    @pytest.fixture
    def sample_admin(self):
        return _SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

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

    @pytest.fixture
    def checker(self):
        return mixer.blend("auth.User")

    @pytest.fixture
    def sink(self):
        events: dict[str, list[ChangeRequestField]] = {"created": [], "approved": [], "rejected": [], "cancelled": []}
        handlers = {
            "created": lambda sender, change_request, **kw: events["created"].append(change_request),
            "approved": lambda sender, change_request, **kw: events["approved"].append(change_request),
            "rejected": lambda sender, change_request, **kw: events["rejected"].append(change_request),
            "cancelled": lambda sender, change_request, **kw: events["cancelled"].append(change_request),
        }
        signals.request_created.connect(handlers["created"], weak=False)
        signals.request_approved.connect(handlers["approved"], weak=False)
        signals.request_rejected.connect(handlers["rejected"], weak=False)
        signals.request_cancelled.connect(handlers["cancelled"], weak=False)
        yield events
        signals.request_created.disconnect(handlers["created"])
        signals.request_approved.disconnect(handlers["approved"])
        signals.request_rejected.disconnect(handlers["rejected"])
        signals.request_cancelled.disconnect(handlers["cancelled"])

    def _pending_update(self, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        return mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="amount",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=OLD_AMOUNT,
            new_value=NEW_AMOUNT,
            status=ApprovalStatusChoices.PENDING,
            requested_by=maker,
        )

    def test_diverting_field_edit_emits_created_once(
        self, sample_admin, tracked_amount, maker, sink, django_capture_on_commit_callbacks
    ):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        form = _FakeForm(changed_data=["amount"], cleaned_data={"amount": NEW_AMOUNT})
        sample.amount = NEW_AMOUNT

        with django_capture_on_commit_callbacks(execute=True):
            sample_admin.save_model(_admin_request(maker), sample, form, change=True)

        assert len(sink["created"]) == 1
        assert sink["created"][0].field_name == "amount"
        assert sink["approved"] == []

    def test_created_holds_until_commit(
        self, sample_admin, tracked_amount, maker, sink, django_capture_on_commit_callbacks
    ):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        form = _FakeForm(changed_data=["amount"], cleaned_data={"amount": NEW_AMOUNT})
        sample.amount = NEW_AMOUNT

        with django_capture_on_commit_callbacks(execute=False):
            sample_admin.save_model(_admin_request(maker), sample, form, change=True)
            assert sink["created"] == []

    def test_approving_update_emits_approved_not_created(
        self, change_admin, maker, checker, sink, django_capture_on_commit_callbacks
    ):
        change_request = self._pending_update(maker)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.approve(
                _admin_request(checker, post=True),
                ChangeRequestField.objects.filter(pk=change_request.pk),
            )

        assert sink["created"] == []
        assert len(sink["approved"]) == 1

    def test_approving_create_emits_approved_not_created(
        self, change_admin, maker, checker, sink, django_capture_on_commit_callbacks
    ):
        payload = serialize_object(Widget, Widget(name="w", quantity=1))
        change_request = ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=None,
            field_name="",
            change_type=ChangeTypeChoices.CREATE,
            payload=payload,
            payload_hash=compute_payload_hash(payload),
            status=ApprovalStatusChoices.PENDING,
            requested_by=maker,
        )

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.approve(
                _admin_request(checker, post=True),
                ChangeRequestField.objects.filter(pk=change_request.pk),
            )

        assert sink["created"] == []
        assert len(sink["approved"]) == 1
        assert Widget.objects.filter(name="w").exists()

    def test_reject_action_emits_rejected(self, change_admin, maker, checker, sink, django_capture_on_commit_callbacks):
        change_request = self._pending_update(maker)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(
                _admin_request(checker, post=True),
                ChangeRequestField.objects.filter(pk=change_request.pk),
            )

        assert len(sink["rejected"]) == 1
        change_request.refresh_from_db()
        assert change_request.status == ApprovalStatusChoices.REJECTED

    def test_author_cancel_emits_cancelled(self, change_admin, maker, sink, django_capture_on_commit_callbacks):
        change_request = self._pending_update(maker)
        change_request.status = ApprovalStatusChoices.CANCELLED
        form = _FakeForm(changed_data=["status"], cleaned_data={})

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.save_model(_admin_request(maker, post=True), change_request, form, change=True)

        assert len(sink["cancelled"]) == 1
        assert sink["approved"] == []
        assert sink["rejected"] == []


@pytest.mark.django_db
class TestFileCleanupOnTerminal:
    @pytest.fixture
    def sample_admin(self):
        return _SampleAdmin(Sample, AdminSite())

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
        form = _FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload
        sample_admin.save_model(_admin_request(maker), sample, form, change=True)
        cr = ChangeRequestField.objects.get(object_id=sample.pk)
        return cr, old_name

    def test_reject_deletes_staged_file_but_keeps_old(
        self, sample_admin, change_admin, maker, checker, django_capture_on_commit_callbacks
    ):
        cr, old_name = self._submit_file_update(sample_admin, maker)
        field = Sample._meta.get_field("attachment")
        assert field.storage.exists(cr.new_value)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(_admin_request(checker, post=True), ChangeRequestField.objects.filter(pk=cr.pk))

        assert not field.storage.exists(cr.new_value)
        assert field.storage.exists(old_name)

    def test_author_cancel_deletes_staged_file_but_keeps_old(
        self, sample_admin, change_admin, maker, django_capture_on_commit_callbacks
    ):
        cr, old_name = self._submit_file_update(sample_admin, maker)
        field = Sample._meta.get_field("attachment")
        cr.status = ApprovalStatusChoices.CANCELLED
        form = _FakeForm(changed_data=["status"], cleaned_data={})

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.save_model(_admin_request(maker, post=True), cr, form, change=True)

        assert not field.storage.exists(cr.new_value)
        assert field.storage.exists(old_name)

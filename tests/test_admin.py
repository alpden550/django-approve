from http import HTTPStatus

import pytest
from django.contrib import admin
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.signals import post_delete
from django.forms import modelform_factory
from django.test import RequestFactory, override_settings
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.admin.mixins import ApprovalAdminMixin
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.serializers import compute_payload_hash, serialize_object
from django_approve.signals import cleanup_orphan_requests
from tests.models import Sample, Team, Widget

S = ApprovalStatusChoices

OLD_AMOUNT = 10
NEW_AMOUNT = 20


class SampleAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


class _FakeForm:
    def __init__(self, changed_data, cleaned_data):
        self.changed_data = changed_data
        self.cleaned_data = cleaned_data


def _media_files():
    field = Sample._meta.get_field("attachment")
    try:
        return set(field.storage.listdir("files/")[1])
    except FileNotFoundError:
        return set()


def _request_by(requester):
    sample = mixer.blend(Sample)
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Sample),
        object_id=sample.pk,
        field_name="amount",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=1,
        new_value=2,
        status=ApprovalStatusChoices.PENDING,
        requested_by=requester,
    )


def _status_choices(change_admin, request, change_request):
    form_class = change_admin.get_form(request, obj=change_request)
    form = form_class(instance=change_request)
    return {value for value, _ in form.fields["status"].choices}


def _request_as(user):
    request = RequestFactory().get("/")
    request.user = user
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


def _post_request(user, data=None):
    request = RequestFactory().post("/", data or {})
    request.user = user
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


@pytest.mark.django_db
class TestChangeRequestFieldAdminStatusChoices:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_author_sees_only_pending_and_cancelled(self, change_admin, maker):
        change_request = _request_by(maker)

        choices = _status_choices(change_admin, _request_as(maker), change_request)

        assert choices == {S.PENDING, S.CANCELLED}

    def test_reviewer_sees_pending_approved_rejected(self, change_admin, maker):
        change_request = _request_by(maker)
        checker = mixer.blend("auth.User")

        choices = _status_choices(change_admin, _request_as(checker), change_request)

        assert choices == {S.PENDING, S.APPROVED, S.REJECTED}

    def test_deleted_is_never_offered(self, change_admin, maker):
        change_request = _request_by(maker)
        checker = mixer.blend("auth.User")

        author_choices = _status_choices(change_admin, _request_as(maker), change_request)
        reviewer_choices = _status_choices(change_admin, _request_as(checker), change_request)

        assert S.DELETED not in author_choices
        assert S.DELETED not in reviewer_choices

    @override_settings(APPROVE_REQUIRE_DIFFERENT_USER=False)
    def test_author_can_self_approve_when_four_eyes_disabled(self, change_admin, maker):
        change_request = _request_by(maker)

        choices = _status_choices(change_admin, _request_as(maker), change_request)
        assert choices == {S.PENDING, S.APPROVED, S.CANCELLED}

    def test_terminal_status_is_not_reopenable_by_reviewer(self, change_admin, maker):
        change_request = _request_by(maker)
        change_request.status = S.REJECTED
        change_request.save(update_fields=["status"])
        checker = mixer.blend("auth.User")

        choices = _status_choices(change_admin, _request_as(checker), change_request)

        assert choices == {S.REJECTED}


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
        form = _FakeForm(changed_data=["amount"], cleaned_data={"amount": NEW_AMOUNT})
        sample.amount = NEW_AMOUNT

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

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
        form = _FakeForm(changed_data=["name"], cleaned_data={"name": "new"})
        sample.name = "new"

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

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
        form = _FakeForm(changed_data=["amount"], cleaned_data={"amount": 99})
        sample.amount = 99
        request = _request_as(maker)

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

        readonly = sample_admin.get_readonly_fields(_request_as(maker), sample)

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
        form = _FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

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
        form = _FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload
        sample_admin.save_model(_request_as(maker), sample, form, change=True)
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
        before = _media_files()
        upload = SimpleUploadedFile("dupe.txt", b"dupe")
        form = _FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

        assert _media_files() == before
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
        form = _FakeForm(changed_data=["tags"], cleaned_data={"tags": [new_group]})

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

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
        form = _FakeForm(changed_data=["tags"], cleaned_data={"tags": [new_group]})

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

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
        form = _FakeForm(changed_data=["tags"], cleaned_data={"tags": [new_group]})

        sample_admin.save_model(_request_as(maker), sample, form, change=True)

        assert ChangeRequestField.objects.filter(field_name="tags").count() == 1
        assert form.cleaned_data["tags"] == [old_group]


@pytest.mark.django_db
class TestApprovalAdminMixinPendingRows:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_pending_rows_resolves_fk_field(self, sample_admin, maker):
        old_owner = mixer.blend("auth.User", username="old-owner")
        new_owner = mixer.blend("auth.User", username="new-owner")
        sample = mixer.blend(Sample, owner=old_owner)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="owner",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=old_owner.pk,
            new_value=new_owner.pk,
            status=S.PENDING,
            requested_by=maker,
        )

        rows = sample_admin._pending_rows(sample)

        assert len(rows) == 1
        assert rows[0]["field_name"] == "owner"
        assert rows[0]["old_value"] == str(old_owner)
        assert rows[0]["new_value"] == str(new_owner)
        assert rows[0]["status"] == "pending"

    def test_pending_rows_resolves_m2m_field(self, sample_admin, maker):
        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")
        sample = mixer.blend(Sample)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="tags",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[],
            new_value=[group_a.pk, group_b.pk],
            status=S.PENDING,
            requested_by=maker,
        )

        rows = sample_admin._pending_rows(sample)

        assert rows[0]["old_value"] == []
        assert rows[0]["new_value"] == "alpha, beta"

    def test_pending_rows_empty_when_no_pending(self, sample_admin, maker):
        sample = mixer.blend(Sample)

        assert sample_admin._pending_rows(sample) == []

    def test_pending_rows_excludes_delete_requests(self, sample_admin, maker):
        sample = mixer.blend(Sample)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            old_value=None,
            new_value=None,
            payload=serialize_object(Sample, sample),
            payload_hash=None,
            status=S.PENDING,
            requested_by=maker,
            approved_by=None,
        )

        assert sample_admin._pending_rows(sample) == []


@pytest.mark.django_db
class TestChangeRequestFieldAdminQueryEfficiency:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_changelist_queryset_does_not_n_plus_one_on_target(self, change_admin, django_assert_max_num_queries):
        maker = mixer.blend("auth.User")
        for _ in range(5):
            _request_by(maker)

        request = _request_as(maker)
        with django_assert_max_num_queries(4):
            for change_request in change_admin.get_queryset(request):
                _ = change_request.target


class WidgetAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


@pytest.mark.django_db
class TestApprovalAdminMixinCreate:
    @pytest.fixture
    def widget_admin(self):
        return WidgetAdmin(Widget, AdminSite())

    @pytest.fixture
    def tracked_widget(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=["name", "quantity"],
            is_enabled=True,
            track_create=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def _unsaved_widget(self):
        return Widget(name="w", quantity=3, owner=None, price=None, code=None)

    def test_add_is_diverted_to_pending_create(self, widget_admin, tracked_widget, maker):
        obj = self._unsaved_widget()
        form = _FakeForm(changed_data=[], cleaned_data={})
        request = _request_as(maker)

        widget_admin.save_model(request, obj, form, change=False)

        assert obj.pk is None
        assert not Widget.objects.exists()
        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        assert {"name": "w", "quantity": 3}.items() <= cr.payload.items()
        assert cr.payload_hash == compute_payload_hash(cr.payload)
        assert cr.requested_by == maker
        assert request._approval_diverted is True

    def test_add_writes_object_when_track_create_off(self, widget_admin, monkeypatch, maker):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=["name"],
            is_enabled=True,
            track_create=False,
        )
        obj = self._unsaved_widget()

        widget_admin.save_model(_request_as(maker), obj, _FakeForm([], {}), change=False)

        assert obj.pk is not None
        assert Widget.objects.count() == 1
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()

    def test_add_writes_object_when_model_untracked(self, widget_admin, maker):
        obj = self._unsaved_widget()
        form = _FakeForm(changed_data=[], cleaned_data={})

        widget_admin.save_model(_request_as(maker), obj, form, change=False)

        assert Widget.objects.count() == 1
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()

    def test_add_diverted_when_track_create_and_no_fields(self, widget_admin, monkeypatch, maker):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=[],
            is_enabled=True,
            track_create=True,
        )
        obj = self._unsaved_widget()

        widget_admin.save_model(_request_as(maker), obj, _FakeForm([], {}), change=False)

        assert obj.pk is None
        assert not Widget.objects.exists()
        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).count() == 1

    def test_duplicate_create_submit_warns_and_does_not_double(self, widget_admin, tracked_widget, maker):
        payload = serialize_object(Widget, self._unsaved_widget())
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=None,
            field_name="",
            change_type=ChangeTypeChoices.CREATE,
            old_value=None,
            new_value=None,
            payload=payload,
            payload_hash=compute_payload_hash(payload),
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )
        request = _request_as(maker)

        widget_admin.save_model(request, self._unsaved_widget(), form=_FakeForm([], {}), change=False)

        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).count() == 1
        warnings = [m.message for m in request._messages]
        assert any("approval" in str(message).lower() for message in warnings)

    def test_response_add_redirects_to_changelist_when_diverted(self, widget_admin, tracked_widget, maker):
        request = _request_as(maker)
        request._approval_diverted = True
        obj = self._unsaved_widget()

        response = widget_admin.response_add(request, obj)

        assert response.status_code == HTTPStatus.FOUND
        assert "widget" in response.url

    def test_response_add_uses_admin_site_namespace(self, monkeypatch, maker):
        captured = {}

        def fake_reverse(name):
            captured["name"] = name
            return "/staff/tests/widget/"

        monkeypatch.setattr("django_approve.admin.mixins.reverse", fake_reverse)
        admin_obj = WidgetAdmin(Widget, AdminSite(name="staff"))
        request = _request_as(maker)
        request._approval_diverted = True

        response = admin_obj.response_add(request, self._unsaved_widget())

        assert captured["name"] == "staff:tests_widget_changelist"
        assert response.status_code == HTTPStatus.FOUND

    def test_add_rejected_when_payload_cannot_be_reconstructed(self, monkeypatch, maker):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["name", "amount"],
            is_enabled=True,
            track_create=True,
        )
        sample_admin = SampleAdmin(Sample, AdminSite())
        obj = Sample(name="s", amount=1, owner=maker)  # required `attachment` empty -> full_clean rejects
        request = _request_as(maker)

        sample_admin.save_model(request, obj, _FakeForm([], {}), change=False)

        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()
        assert request._approval_error is True
        errors = [str(message.message) for message in request._messages]
        assert any("Cannot submit for approval" in error for error in errors)

    def test_response_add_redirects_to_form_on_approval_error(self, widget_admin, maker):
        request = _request_as(maker)
        request._approval_diverted = True
        request._approval_error = True

        response = widget_admin.response_add(request, self._unsaved_widget())

        assert response.status_code == HTTPStatus.FOUND
        assert response.url == request.path


@pytest.mark.django_db
class TestApprovalAdminMixinCreateFile:
    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def _tracked_sample_admin(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["name", "amount"],
            is_enabled=True,
            track_create=True,
        )
        return SampleAdmin(Sample, AdminSite())

    def test_add_with_file_diverted_to_pending_create(self, monkeypatch, maker):
        sample_admin = self._tracked_sample_admin(monkeypatch)
        obj = Sample(name="s", amount=1, owner=maker)
        obj.attachment = SimpleUploadedFile("doc.txt", b"data")

        request = _request_as(maker)
        sample_admin.save_model(request, obj, _FakeForm([], {}), change=False)

        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        field = Sample._meta.get_field("attachment")
        assert obj.pk is None
        assert cr.payload["attachment"].endswith(".txt")
        assert field.storage.exists(cr.payload["attachment"])
        assert getattr(request, "_approval_error", False) is False

    def test_apply_create_with_file_creates_object_with_file(self, monkeypatch, maker):
        sample_admin = self._tracked_sample_admin(monkeypatch)
        obj = Sample(name="s", amount=1, owner=maker)
        obj.attachment = SimpleUploadedFile("doc.txt", b"data")
        sample_admin.save_model(_request_as(maker), obj, _FakeForm([], {}), change=False)
        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        checker = mixer.blend("auth.User")

        from django_approve.services import apply_create

        apply_create(cr, checker)

        created = Sample.objects.get(name="s")
        assert created.attachment.name == cr.payload["attachment"]
        with created.attachment.open() as fh:
            assert fh.read() == b"data"

    def test_create_validation_failure_discards_staged_files(self, monkeypatch, maker):
        sample_admin = self._tracked_sample_admin(monkeypatch)
        before = _media_files()
        obj = Sample(name="s", owner=maker)  # required `amount` missing -> full_clean fails
        obj.attachment = SimpleUploadedFile("bad.txt", b"bad")
        request = _request_as(maker)

        sample_admin.save_model(request, obj, _FakeForm([], {}), change=False)

        assert _media_files() == before
        assert request._approval_error is True
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()


class TeamAdmin(ApprovalAdminMixin, admin.ModelAdmin):
    pass


@pytest.mark.django_db
class TestApprovalAdminMixinCreateM2M:
    @pytest.fixture
    def team_admin(self):
        return TeamAdmin(Team, AdminSite())

    @pytest.fixture
    def tracked_team(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Team)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Team),
            tracked_fields=["name"],
            is_enabled=True,
            track_create=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_add_diverted_create_captures_m2m_from_form(self, team_admin, tracked_team, maker):
        group_a = mixer.blend(Group)
        group_b = mixer.blend(Group)
        obj = Team(name="t")
        form = _FakeForm(changed_data=[], cleaned_data={"tags": [group_a, group_b]})
        request = _request_as(maker)

        team_admin.save_model(request, obj, form, change=False)

        assert obj.pk is None
        assert not Team.objects.exists()
        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        assert cr.payload["tags"] == sorted([group_a.pk, group_b.pk])

    def test_add_diverted_create_defaults_m2m_to_empty_when_absent_from_form(self, team_admin, tracked_team, maker):
        obj = Team(name="t")
        form = _FakeForm(changed_data=[], cleaned_data={})
        request = _request_as(maker)

        team_admin.save_model(request, obj, form, change=False)

        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        assert cr.payload["tags"] == []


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
        request = _request_as(maker)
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


@pytest.mark.django_db
class TestApprovalAdminMixinDeleteM2M:
    @pytest.fixture
    def team_admin(self):
        return TeamAdmin(Team, AdminSite())

    @pytest.fixture
    def tracked_team_delete(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Team)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Team),
            tracked_fields=[],
            is_enabled=True,
            track_delete=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_delete_request_payload_snapshots_m2m(self, team_admin, tracked_team_delete, maker):
        group_a = mixer.blend(Group)
        group_b = mixer.blend(Group)
        team = Team.objects.create(name="t")
        team.tags.set([group_a, group_b])

        team_admin.delete_model(_request_as(maker), team)

        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.DELETE)
        assert cr.payload["tags"] == sorted([group_a.pk, group_b.pk])
        assert Team.objects.filter(pk=team.pk).exists()


@pytest.mark.django_db
class TestApprovalAdminMixinDeleteFile:
    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def _tracked_delete_sample_admin(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=[],
            is_enabled=True,
            track_delete=True,
        )
        return SampleAdmin(Sample, AdminSite())

    def test_delete_request_snapshots_file_name_without_restaging(self, monkeypatch, maker):
        sample_admin = self._tracked_delete_sample_admin(monkeypatch)
        sample = mixer.blend(Sample)
        original_name = sample.attachment.name

        sample_admin.delete_model(_request_as(maker), sample)

        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.DELETE)
        assert cr.payload["attachment"] == original_name
        assert Sample.objects.filter(pk=sample.pk).exists()


def _pending_create(model, payload, requested_by):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(model),
        object_id=None,
        field_name="",
        change_type=ChangeTypeChoices.CREATE,
        old_value=None,
        new_value=None,
        payload=payload,
        payload_hash=compute_payload_hash(payload),
        status=S.PENDING,
        requested_by=requested_by,
    )


@pytest.mark.django_db
class TestChangeRequestFieldAdminCreate:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_approving_create_writes_object(self, change_admin):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        cr = _pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)
        cr.status = S.APPROVED
        form = _FakeForm(changed_data=["status"], cleaned_data={})

        change_admin.save_model(_request_as(checker), cr, form, change=True)

        cr.refresh_from_db()
        assert cr.status == S.APPROVED
        assert Widget.objects.filter(name="w", quantity=3).exists()
        assert cr.object_id is not None

    def test_self_approval_of_create_is_blocked(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = _pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)
        cr.status = S.APPROVED
        form = _FakeForm(changed_data=["status"], cleaned_data={})
        request = _request_as(maker)

        change_admin.save_model(request, cr, form, change=True)

        assert not Widget.objects.exists()
        cr.refresh_from_db()
        assert cr.status == S.PENDING

    def test_summary_renders_create_and_update(self, change_admin):
        maker = mixer.blend("auth.User")
        create_cr = _pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)
        update_cr = _request_by(maker)

        assert ContentType.objects.get_for_model(Widget).name in change_admin.summary(create_cr)
        assert "amount" in change_admin.summary(update_cr)

    def test_summary_survives_stale_content_type(self, change_admin):
        stale = ContentType.objects.create(app_label="ghost", model="ghost")
        cr = _pending_create(Widget, {"name": "w"}, requested_by=mixer.blend("auth.User"))
        ChangeRequestField.objects.filter(pk=cr.pk).update(content_type=stale)
        cr.refresh_from_db()

        assert "ghost" in change_admin.summary(cr)

    def test_payload_fields_are_readonly(self, change_admin):
        assert "payload" in change_admin.readonly_fields
        assert "payload_hash" in change_admin.readonly_fields

    def test_admin_loads_payload_stylesheet(self, change_admin):
        assert "django_approve/change_request.css" in change_admin.Media.css["all"]

    def test_payload_context_for_create(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = _pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)

        ctx = change_admin._payload_context(cr)

        assert ("name", "w") in ctx["payload_items"]
        assert ctx["payload_model"] == ContentType.objects.get_for_model(Widget).name

    def test_payload_context_hides_empty_fields(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = _pending_create(
            Widget,
            {"name": "w", "quantity": 0, "code": None, "owner": None, "price": None},
            requested_by=maker,
        )

        items = dict(change_admin._payload_context(cr)["payload_items"])

        assert items == {"name": "w", "quantity": 0}

    def test_nonempty_payload_items_keeps_falsy_data_drops_empties(self, change_admin):
        payload = {"a": None, "b": "", "c": [], "d": {}, "zero": 0, "flag": False, "text": "x"}

        assert change_admin._nonempty_payload_items(payload) == [("zero", 0), ("flag", False), ("text", "x")]

    def test_payload_summary_hides_empty_fields(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = _pending_create(Widget, {"name": "w", "quantity": 3, "code": None}, requested_by=maker)

        summary = change_admin.summary(cr)

        assert "code" not in summary
        assert "name=w" in summary

    def test_payload_context_empty_for_update(self, change_admin):
        maker = mixer.blend("auth.User")
        update_cr = _request_by(maker)

        assert change_admin._payload_context(update_cr) == {}

    def test_update_fieldsets_move_diff_out_of_form(self, change_admin):
        maker = mixer.blend("auth.User")
        update_cr = _request_by(maker)

        fieldsets = change_admin.get_fieldsets(_request_as(maker), update_cr)
        all_fields = [name for _, opts in fieldsets for name in opts["fields"]]

        assert "status" in all_fields
        assert "old_value" not in all_fields
        assert "new_value" not in all_fields
        assert "payload" not in all_fields

    def test_update_context_populated(self, change_admin):
        update_cr = _request_by(mixer.blend("auth.User"))

        ctx = change_admin._update_context(update_cr)

        assert ctx["update_field"] == "amount"
        assert ctx["update_old"] == 1
        assert ctx["update_new"] == 2

    def test_update_context_empty_for_create(self, change_admin):
        cr = _pending_create(Widget, {"name": "w"}, requested_by=mixer.blend("auth.User"))

        assert change_admin._update_context(cr) == {}

    def test_payload_context_resolves_fk_and_m2m_to_labels(self, change_admin):
        owner = mixer.blend("auth.User", username="alice")
        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")
        cr = _pending_create(
            Sample,
            {"name": "s", "owner": owner.pk, "tags": [group_a.pk, group_b.pk]},
            requested_by=mixer.blend("auth.User"),
        )

        items = dict(change_admin._payload_context(cr)["payload_items"])

        assert items["owner"] == str(owner)
        assert items["tags"] == "alpha, beta"

    def test_summary_resolves_fk_in_payload(self, change_admin):
        owner = mixer.blend("auth.User", username="alice")
        cr = _pending_create(Sample, {"name": "s", "owner": owner.pk}, requested_by=mixer.blend("auth.User"))

        assert "alice" in change_admin.summary(cr)
        assert str(owner.pk) not in change_admin.summary(cr)

    def test_update_context_resolves_fk_field(self, change_admin):
        old_owner = mixer.blend("auth.User", username="old-owner")
        new_owner = mixer.blend("auth.User", username="new-owner")
        sample = mixer.blend(Sample, owner=old_owner)
        update_cr = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="owner",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=old_owner.pk,
            new_value=new_owner.pk,
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )

        ctx = change_admin._update_context(update_cr)

        assert ctx["update_old"] == str(old_owner)
        assert ctx["update_new"] == str(new_owner)

    def test_update_context_resolves_m2m_field(self, change_admin):
        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")
        sample = mixer.blend(Sample)
        update_cr = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="tags",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[],
            new_value=[group_a.pk, group_b.pk],
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )

        ctx = change_admin._update_context(update_cr)

        assert ctx["update_old"] == []
        assert ctx["update_new"] == "alpha, beta"


@pytest.mark.django_db
class TestApprovalAdminMixinDeleteSingle:
    @pytest.fixture
    def widget_admin(self):
        return WidgetAdmin(Widget, AdminSite())

    @pytest.fixture
    def tracked_widget(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=["name", "quantity"],
            is_enabled=True,
            track_delete=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_delete_is_diverted_to_pending_delete(self, widget_admin, tracked_widget, maker):
        widget = Widget.objects.create(name="w", quantity=3)
        request = _request_as(maker)

        widget_admin.delete_model(request, widget)

        assert Widget.objects.filter(pk=widget.pk).exists()
        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.DELETE)
        assert cr.object_id == widget.pk
        assert cr.payload_hash is None
        assert {"name": "w", "quantity": 3}.items() <= cr.payload.items()
        assert cr.requested_by == maker
        assert request._approval_diverted is True

    def test_delete_removes_object_when_track_delete_off(self, widget_admin, monkeypatch, maker):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=["name"],
            is_enabled=True,
            track_delete=False,
        )
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.delete_model(_request_as(maker), widget)

        assert not Widget.objects.filter(pk=widget.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()

    def test_delete_removes_object_when_model_untracked(self, widget_admin, maker):
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.delete_model(_request_as(maker), widget)

        assert not Widget.objects.filter(pk=widget.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()

    def test_duplicate_delete_warns_and_does_not_double(self, widget_admin, tracked_widget, maker):
        widget = Widget.objects.create(name="w", quantity=3)
        widget_admin.delete_model(_request_as(maker), widget)
        request = _request_as(mixer.blend("auth.User"))

        widget_admin.delete_model(request, widget)

        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).count() == 1
        warnings = [m.message for m in request._messages]
        assert any("already awaiting approval" in str(m).lower() for m in warnings)

    def test_delete_blocked_when_pending_update_exists(self, widget_admin, tracked_widget, maker):
        widget = Widget.objects.create(name="w", quantity=3)
        ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=widget.pk,
            field_name="name",
            change_type=ChangeTypeChoices.UPDATE,
            old_value="w",
            new_value="w2",
            status=S.PENDING,
            requested_by=maker,
        )
        request = _request_as(maker)

        widget_admin.delete_model(request, widget)

        assert Widget.objects.filter(pk=widget.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()
        warnings = [str(m.message) for m in request._messages]
        assert any("field changes awaiting approval" in m for m in warnings)

    def test_response_delete_redirects_to_changelist_when_diverted(self, widget_admin, tracked_widget, maker):
        request = _request_as(maker)
        request._approval_diverted = True

        response = widget_admin.response_delete(request, "Widget object", 1)

        assert response.status_code == HTTPStatus.FOUND
        assert response.url.endswith("/tests/widget/")

    def test_log_deletions_suppressed_when_gated(self, widget_admin, tracked_widget, maker):
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.log_deletions(_request_as(maker), [widget])

        assert not LogEntry.objects.filter(action_flag=DELETION).exists()

    def test_log_deletions_recorded_when_model_untracked(self, widget_admin, maker):
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.log_deletions(_request_as(maker), [widget])

        assert LogEntry.objects.filter(action_flag=DELETION).count() == 1


@pytest.mark.django_db
class TestApprovalAdminMixinDeleteBulk:
    @pytest.fixture
    def widget_admin(self):
        return WidgetAdmin(Widget, AdminSite())

    @pytest.fixture
    def tracked_widget(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=["name", "quantity"],
            is_enabled=True,
            track_delete=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User", is_staff=True, is_superuser=True)

    def test_bulk_confirmed_diverts_all_and_deletes_nothing(self, widget_admin, tracked_widget, maker):
        w1 = Widget.objects.create(name="a", quantity=1)
        w2 = Widget.objects.create(name="b", quantity=2)
        request = _post_request(maker, {"post": "yes"})

        result = widget_admin._delete_selected_for_approval(request, Widget.objects.all())

        assert result is None
        assert Widget.objects.filter(pk__in=[w1.pk, w2.pk]).count() == 2
        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).count() == 2
        messages_sent = [str(m.message) for m in request._messages]
        assert any("Submitted 2" in m for m in messages_sent)
        assert not any("Successfully deleted" in m for m in messages_sent)

    def test_bulk_skips_already_pending(self, widget_admin, tracked_widget, maker):
        Widget.objects.create(name="a", quantity=1)
        widget_admin._delete_selected_for_approval(_post_request(maker, {"post": "yes"}), Widget.objects.all())
        request = _post_request(mixer.blend("auth.User"), {"post": "yes"})

        widget_admin._delete_selected_for_approval(request, Widget.objects.all())

        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).count() == 1
        messages_sent = [str(m.message) for m in request._messages]
        assert any("skipped 1" in m for m in messages_sent)

    def test_bulk_blocks_objects_with_pending_updates(self, widget_admin, tracked_widget, maker):
        clean = Widget.objects.create(name="a", quantity=1)
        dirty = Widget.objects.create(name="b", quantity=2)
        ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=dirty.pk,
            field_name="name",
            change_type=ChangeTypeChoices.UPDATE,
            old_value="b",
            new_value="b2",
            status=S.PENDING,
            requested_by=maker,
        )
        request = _post_request(maker, {"post": "yes"})

        widget_admin._delete_selected_for_approval(request, Widget.objects.all())

        delete_rows = ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE)
        assert delete_rows.count() == 1
        assert delete_rows.first().object_id == clean.pk
        messages_sent = [str(m.message) for m in request._messages]
        assert any("blocked 1" in m for m in messages_sent)

    def test_get_actions_replaces_delete_selected_when_tracked(self, widget_admin, tracked_widget, maker):
        actions = widget_admin.get_actions(_request_as(maker))
        assert actions["delete_selected"][0].__name__ == "_delete_selected_for_approval"

    def test_get_actions_keeps_default_when_track_delete_off(self, widget_admin, monkeypatch, maker):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            tracked_fields=["name"],
            is_enabled=True,
            track_delete=False,
        )
        actions = widget_admin.get_actions(_request_as(maker))
        assert actions["delete_selected"][0].__name__ != "_delete_selected_for_approval"


@pytest.mark.django_db
class TestApprovalAdminMixinDeleteFreeze:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def _pending_delete(self, sample, maker):
        return mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            old_value=None,
            new_value=None,
            payload={"amount": sample.amount},
            payload_hash=None,
            status=S.PENDING,
            requested_by=maker,
        )

    def test_pending_delete_freezes_all_editable_fields(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        self._pending_delete(sample, maker)

        readonly = sample_admin.get_readonly_fields(_request_as(maker), sample)

        assert "amount" in readonly
        assert "name" in readonly
        assert "owner" in readonly

    def test_no_pending_delete_does_not_freeze(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)

        readonly = sample_admin.get_readonly_fields(_request_as(maker), sample)

        assert "name" not in readonly

    def test_has_pending_delete_flag(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        assert sample_admin._has_pending_delete(sample) is False
        self._pending_delete(sample, maker)
        assert sample_admin._has_pending_delete(sample) is True

    def test_pending_delete_hides_submit_buttons(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        self._pending_delete(sample, maker)

        ctx = sample_admin._submit_button_context(sample)

        assert ctx == {
            "show_save": False,
            "show_save_and_continue": False,
            "show_save_and_add_another": False,
            "show_delete": False,
        }

    def test_pending_update_hides_only_delete_button(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="amount",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=OLD_AMOUNT,
            new_value=NEW_AMOUNT,
            payload=None,
            payload_hash=None,
            status=S.PENDING,
            requested_by=maker,
        )

        assert sample_admin._submit_button_context(sample) == {"show_delete": False}

    def test_no_pending_keeps_submit_buttons(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)

        assert sample_admin._submit_button_context(sample) == {}


@pytest.mark.django_db
class TestChangeRequestFieldAdminDeleteRender:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def _delete_row(self):
        widget = Widget.objects.create(name="w", quantity=3)
        return mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=widget.pk,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            old_value=None,
            new_value=None,
            payload={"name": "w", "quantity": 3},
            payload_hash=None,
            status=S.PENDING,
        )

    def test_summary_marks_delete_with_minus(self, change_admin):
        cr = self._delete_row()
        summary = change_admin.summary(cr)
        assert summary.startswith("− ")  # noqa: RUF001
        assert "name=w" in summary

    def test_fieldsets_for_delete_include_payload(self, change_admin):
        cr = self._delete_row()
        fieldsets = change_admin.get_fieldsets(_request_as(mixer.blend("auth.User")), cr)
        flat = {name for _, opts in fieldsets for name in opts["fields"]}
        assert "payload" in flat

    def test_payload_context_populated_for_delete(self, change_admin):
        cr = self._delete_row()
        context = change_admin._payload_context(cr)
        assert context["payload_items"]


@pytest.mark.django_db
class TestDeleteApprovalIntegration:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture
    def registered_widget(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Widget)
        monkeypatch.setattr("django_approve.signals.registry", reg)
        post_delete.connect(cleanup_orphan_requests, sender=Widget)
        yield
        post_delete.disconnect(cleanup_orphan_requests, sender=Widget)

    def test_approving_delete_removes_object_and_marks_row_approved(self, change_admin, registered_widget):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        widget = Widget.objects.create(name="w", quantity=3)
        content_type = ContentType.objects.get_for_model(Widget)
        delete_row = mixer.blend(
            ChangeRequestField,
            content_type=content_type,
            object_id=widget.pk,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            old_value=None,
            new_value=None,
            payload={"name": "w", "quantity": 3},
            payload_hash=None,
            status=S.PENDING,
            requested_by=maker,
        )
        stale_update = mixer.blend(
            ChangeRequestField,
            content_type=content_type,
            object_id=widget.pk,
            field_name="name",
            change_type=ChangeTypeChoices.UPDATE,
            old_value="w",
            new_value="w2",
            payload=None,
            payload_hash=None,
            status=S.PENDING,
            requested_by=maker,
        )

        change_admin.approve(_request_as(checker), ChangeRequestField.objects.filter(pk=delete_row.pk))

        assert not Widget.objects.filter(pk=widget.pk).exists()
        delete_row.refresh_from_db()
        stale_update.refresh_from_db()
        assert delete_row.status == S.APPROVED
        assert stale_update.status == S.DELETED


@pytest.mark.django_db
class TestAssigneeLock:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_can_decide_unassigned_is_true(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = _request_by(mixer.blend("auth.User"))
        assert admin_obj._can_decide(cr, reviewer) is True

    def test_can_decide_other_assignee_is_false(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = _request_by(mixer.blend("auth.User"))
        cr.assignee = a
        assert admin_obj._can_decide(cr, b) is False

    def test_can_decide_superuser_overrides(self):
        admin_obj = self._admin()
        a = mixer.blend("auth.User")
        su = mixer.blend("auth.User", is_superuser=True)
        cr = _request_by(mixer.blend("auth.User"))
        cr.assignee = a
        assert admin_obj._can_decide(cr, su) is True

    def test_deciding_unassigned_auto_claims(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = _request_by(mixer.blend("auth.User"))
        request = _post_request(reviewer)
        form = _FakeForm(changed_data=["status"], cleaned_data={})
        cr.status = S.REJECTED
        admin_obj.save_model(request, cr, form, change=True)
        cr.refresh_from_db()
        assert cr.assignee_id == reviewer.pk

    def test_locked_out_reviewer_cannot_decide(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = _request_by(mixer.blend("auth.User"))
        cr.assignee = a
        cr.save(update_fields=["assignee"])
        request = _post_request(b)
        form = _FakeForm(changed_data=["status"], cleaned_data={})
        cr.status = S.REJECTED
        admin_obj.save_model(request, cr, form, change=True)
        cr.refresh_from_db()
        assert cr.status == S.PENDING

from http import HTTPStatus

import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.serializers import compute_payload_hash, serialize_object
from tests.helpers import FakeForm, S, SampleAdmin, TeamAdmin, WidgetAdmin, request_as
from tests.models import Sample, Team, Widget
from tests.test_admin.test_helpers import media_files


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
        form = FakeForm(changed_data=[], cleaned_data={})
        request = request_as(maker)

        widget_admin.save_model(request, obj, form, change=False)
        widget_admin.save_related(request, form, formsets=[], change=False)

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

        widget_admin.save_model(request_as(maker), obj, FakeForm([], {}), change=False)

        assert obj.pk is not None
        assert Widget.objects.count() == 1
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()

    def test_add_writes_object_when_model_untracked(self, widget_admin, maker):
        obj = self._unsaved_widget()
        form = FakeForm(changed_data=[], cleaned_data={})

        widget_admin.save_model(request_as(maker), obj, form, change=False)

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
        request = request_as(maker)
        form = FakeForm([], {})

        widget_admin.save_model(request, obj, form, change=False)
        widget_admin.save_related(request, form, formsets=[], change=False)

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
        request = request_as(maker)
        form = FakeForm([], {})

        widget_admin.save_model(request, self._unsaved_widget(), form=form, change=False)
        widget_admin.save_related(request, form, formsets=[], change=False)

        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).count() == 1
        warnings = [m.message for m in request._messages]
        assert any("approval" in str(message).lower() for message in warnings)

    def test_response_add_redirects_to_changelist_when_diverted(self, widget_admin, tracked_widget, maker):
        request = request_as(maker)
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
        request = request_as(maker)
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
        request = request_as(maker)
        form = FakeForm([], {})

        sample_admin.save_model(request, obj, form, change=False)
        sample_admin.save_related(request, form, formsets=[], change=False)

        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()
        assert request._approval_error is True
        errors = [str(message.message) for message in request._messages]
        assert any("Cannot submit for approval" in error for error in errors)

    def test_response_add_redirects_to_form_on_approval_error(self, widget_admin, maker):
        request = request_as(maker)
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

        request = request_as(maker)
        form = FakeForm([], {})
        sample_admin.save_model(request, obj, form, change=False)
        sample_admin.save_related(request, form, formsets=[], change=False)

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
        request = request_as(maker)
        form = FakeForm([], {})
        sample_admin.save_model(request, obj, form, change=False)
        sample_admin.save_related(request, form, formsets=[], change=False)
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
        before = media_files()
        obj = Sample(name="s", owner=maker)  # required `amount` missing -> full_clean fails
        obj.attachment = SimpleUploadedFile("bad.txt", b"bad")
        request = request_as(maker)
        form = FakeForm([], {})

        sample_admin.save_model(request, obj, form, change=False)
        sample_admin.save_related(request, form, formsets=[], change=False)

        assert media_files() == before
        assert request._approval_error is True
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.CREATE).exists()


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
        form = FakeForm(changed_data=[], cleaned_data={"tags": [group_a, group_b]})
        request = request_as(maker)

        team_admin.save_model(request, obj, form, change=False)
        team_admin.save_related(request, form, formsets=[], change=False)

        assert obj.pk is None
        assert not Team.objects.exists()
        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        assert cr.payload["tags"] == sorted([group_a.pk, group_b.pk])

    def test_add_diverted_create_defaults_m2m_to_empty_when_absent_from_form(self, team_admin, tracked_team, maker):
        obj = Team(name="t")
        form = FakeForm(changed_data=[], cleaned_data={})
        request = request_as(maker)

        team_admin.save_model(request, obj, form, change=False)
        team_admin.save_related(request, form, formsets=[], change=False)

        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.CREATE)
        assert cr.payload["tags"] == []

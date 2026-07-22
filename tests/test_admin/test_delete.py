from http import HTTPStatus

import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_delete
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.cons import ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.signals import cleanup_orphan_requests
from tests.models import Sample, Team, Widget
from tests.test_admin.helpers import (
    OLD_AMOUNT,
    S,
    SampleAdmin,
    TeamAdmin,
    WidgetAdmin,
    post_request,
    request_as,
)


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

        team_admin.delete_model(request_as(maker), team)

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

        sample_admin.delete_model(request_as(maker), sample)

        cr = ChangeRequestField.objects.get(change_type=ChangeTypeChoices.DELETE)
        assert cr.payload["attachment"] == original_name
        assert Sample.objects.filter(pk=sample.pk).exists()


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
        request = request_as(maker)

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

        widget_admin.delete_model(request_as(maker), widget)

        assert not Widget.objects.filter(pk=widget.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()

    def test_delete_removes_object_when_model_untracked(self, widget_admin, maker):
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.delete_model(request_as(maker), widget)

        assert not Widget.objects.filter(pk=widget.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()

    def test_duplicate_delete_warns_and_does_not_double(self, widget_admin, tracked_widget, maker):
        widget = Widget.objects.create(name="w", quantity=3)
        widget_admin.delete_model(request_as(maker), widget)
        request = request_as(mixer.blend("auth.User"))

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
        request = request_as(maker)

        widget_admin.delete_model(request, widget)

        assert Widget.objects.filter(pk=widget.pk).exists()
        assert not ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).exists()
        warnings = [str(m.message) for m in request._messages]
        assert any("field changes awaiting approval" in m for m in warnings)

    def test_response_delete_redirects_to_changelist_when_diverted(self, widget_admin, tracked_widget, maker):
        request = request_as(maker)
        request._approval_diverted = True

        response = widget_admin.response_delete(request, "Widget object", 1)

        assert response.status_code == HTTPStatus.FOUND
        assert response.url.endswith("/tests/widget/")

    def test_log_deletions_suppressed_when_gated(self, widget_admin, tracked_widget, maker):
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.log_deletions(request_as(maker), [widget])

        assert not LogEntry.objects.filter(action_flag=DELETION).exists()

    def test_log_deletions_recorded_when_model_untracked(self, widget_admin, maker):
        widget = Widget.objects.create(name="w", quantity=3)

        widget_admin.log_deletions(request_as(maker), [widget])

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
        request = post_request(maker, {"post": "yes"})

        result = widget_admin._delete_selected_for_approval(request, Widget.objects.all())

        assert result is None
        assert Widget.objects.filter(pk__in=[w1.pk, w2.pk]).count() == 2
        assert ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE).count() == 2
        messages_sent = [str(m.message) for m in request._messages]
        assert any("Submitted 2" in m for m in messages_sent)
        assert not any("Successfully deleted" in m for m in messages_sent)

    def test_bulk_skips_already_pending(self, widget_admin, tracked_widget, maker):
        Widget.objects.create(name="a", quantity=1)
        widget_admin._delete_selected_for_approval(post_request(maker, {"post": "yes"}), Widget.objects.all())
        request = post_request(mixer.blend("auth.User"), {"post": "yes"})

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
        request = post_request(maker, {"post": "yes"})

        widget_admin._delete_selected_for_approval(request, Widget.objects.all())

        delete_rows = ChangeRequestField.objects.filter(change_type=ChangeTypeChoices.DELETE)
        assert delete_rows.count() == 1
        assert delete_rows.first().object_id == clean.pk
        messages_sent = [str(m.message) for m in request._messages]
        assert any("blocked 1" in m for m in messages_sent)

    def test_get_actions_replaces_delete_selected_when_tracked(self, widget_admin, tracked_widget, maker):
        actions = widget_admin.get_actions(request_as(maker))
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
        actions = widget_admin.get_actions(request_as(maker))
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

        readonly = sample_admin.get_readonly_fields(request_as(maker), sample)

        assert "amount" in readonly
        assert "name" in readonly
        assert "owner" in readonly

    def test_no_pending_delete_does_not_freeze(self, sample_admin, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)

        readonly = sample_admin.get_readonly_fields(request_as(maker), sample)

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
            new_value=20,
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
        fieldsets = change_admin.get_fieldsets(request_as(mixer.blend("auth.User")), cr)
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

        change_admin.approve(request_as(checker), ChangeRequestField.objects.filter(pk=delete_row.pk))

        assert not Widget.objects.filter(pk=widget.pk).exists()
        delete_row.refresh_from_db()
        stale_update.refresh_from_db()
        assert delete_row.status == S.APPROVED
        assert stale_update.status == S.DELETED

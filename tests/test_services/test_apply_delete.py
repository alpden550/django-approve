import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError, SelfApprovalError
from django_approve.models import ChangeRequestField
from django_approve.serializers import serialize_object
from django_approve.services import apply_delete
from tests.models import Widget


def _delete_request(model, instance, requested_by):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(model),
        object_id=instance.pk,
        field_name="",
        change_type=ChangeTypeChoices.DELETE,
        old_value=None,
        new_value=None,
        payload=serialize_object(model, instance),
        payload_hash=None,
        status=ApprovalStatusChoices.PENDING,
        requested_by=requested_by,
        approved_by=None,
    )


@pytest.mark.django_db
class TestApplyDelete:
    def test_apply_delete_removes_object(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        widget = Widget.objects.create(name="w", quantity=3)
        cr = _delete_request(Widget, widget, requested_by=maker)

        apply_delete(change_request=cr, reviewer=checker)

        assert not Widget.objects.filter(pk=widget.pk).exists()

    def test_apply_delete_blocks_self_approval(self):
        maker = mixer.blend(User)
        widget = Widget.objects.create(name="w", quantity=3)
        cr = _delete_request(Widget, widget, requested_by=maker)

        with pytest.raises(SelfApprovalError):
            apply_delete(change_request=cr, reviewer=maker)

        assert Widget.objects.filter(pk=widget.pk).exists()

    def test_apply_delete_conflicts_when_object_already_gone(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        widget = Widget.objects.create(name="w", quantity=3)
        cr = _delete_request(Widget, widget, requested_by=maker)
        widget.delete()

        with pytest.raises(ConflictError, match="Target object no longer exists"):
            apply_delete(change_request=cr, reviewer=checker)

    def test_apply_delete_rejects_non_pending(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        widget = Widget.objects.create(name="w", quantity=3)
        cr = _delete_request(Widget, widget, requested_by=maker)
        cr.status = ApprovalStatusChoices.REJECTED
        cr.save(update_fields=["status"])

        with pytest.raises(ConflictError):
            apply_delete(change_request=cr, reviewer=checker)

    def test_apply_delete_logs_deletion_attributed_to_requester(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        widget = Widget.objects.create(name="w", quantity=3)
        widget_pk = widget.pk
        cr = _delete_request(Widget, widget, requested_by=maker)

        apply_delete(change_request=cr, reviewer=checker)

        entry = LogEntry.objects.get(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=widget_pk,
        )
        assert entry.user_id == maker.pk
        assert entry.action_flag == DELETION

    def test_apply_delete_skips_log_when_requester_deleted(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        widget = Widget.objects.create(name="w", quantity=3)
        widget_pk = widget.pk
        cr = _delete_request(Widget, widget, requested_by=maker)
        maker.delete()
        cr.refresh_from_db()

        apply_delete(change_request=cr, reviewer=checker)

        assert not LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=widget_pk,
        ).exists()
        assert not Widget.objects.filter(pk=widget_pk).exists()

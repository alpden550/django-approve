import pytest
from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.auth.models import Group, User
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError, SelfApprovalError
from django_approve.models import ChangeRequestField
from django_approve.serializers import compute_payload_hash, serialize_object
from django_approve.services import apply_create
from tests.models import Team, Widget


def _create_request(model, payload, requested_by):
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
        status=ApprovalStatusChoices.PENDING,
        requested_by=requested_by,
        approved_by=None,
    )


@pytest.mark.django_db
class TestApplyCreate:
    def test_apply_create_writes_object_and_stamps_pk(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=None, price=None, code=None))
        cr = _create_request(Widget, payload, requested_by=maker)

        apply_create(change_request=cr, reviewer=checker)

        widget = Widget.objects.get()
        assert widget.name == "w"
        assert widget.quantity == 3
        assert cr.object_id == widget.pk

    def test_apply_create_blocks_self_approval(self):
        maker = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=None, price=None, code=None))
        cr = _create_request(Widget, payload, requested_by=maker)

        with pytest.raises(SelfApprovalError):
            apply_create(change_request=cr, reviewer=maker)

        assert not Widget.objects.exists()

    @override_settings(APPROVE_REQUIRE_DIFFERENT_USER=False)
    def test_apply_create_allows_self_approval_when_disabled(self):
        maker = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=None, price=None, code=None))
        cr = _create_request(Widget, payload, requested_by=maker)

        apply_create(change_request=cr, reviewer=maker)

        assert Widget.objects.count() == 1

    def test_apply_create_conflicts_on_unique_violation(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        Widget.objects.create(name="existing", quantity=1, code="DUP")
        payload = serialize_object(Widget, Widget(name="w", quantity=3, code="DUP", owner=None, price=None))
        cr = _create_request(Widget, payload, requested_by=maker)

        with pytest.raises(ConflictError):
            apply_create(change_request=cr, reviewer=checker)

        cr.refresh_from_db()
        assert cr.status == ApprovalStatusChoices.PENDING
        assert Widget.objects.filter(name="w").count() == 0

    def test_apply_create_conflicts_when_fk_disappeared(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        owner = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=owner, price=None, code=None))
        owner.delete()
        cr = _create_request(Widget, payload, requested_by=maker)

        with pytest.raises(ConflictError):
            apply_create(change_request=cr, reviewer=checker)

    def test_apply_create_rejects_non_pending(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=None, price=None, code=None))
        cr = _create_request(Widget, payload, requested_by=maker)
        cr.status = ApprovalStatusChoices.REJECTED
        cr.save(update_fields=["status"])

        with pytest.raises(ConflictError):
            apply_create(change_request=cr, reviewer=checker)

    def test_apply_create_logs_addition_attributed_to_requester(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=None, price=None, code=None))
        cr = _create_request(Widget, payload, requested_by=maker)

        apply_create(change_request=cr, reviewer=checker)

        widget = Widget.objects.get()
        entry = LogEntry.objects.get(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=widget.pk,
        )
        assert entry.user_id == maker.pk
        assert entry.action_flag == ADDITION

    def test_apply_create_skips_log_when_requester_deleted(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        payload = serialize_object(Widget, Widget(name="w", quantity=3, owner=None, price=None, code=None))
        cr = _create_request(Widget, payload, requested_by=maker)
        maker.delete()
        cr.refresh_from_db()

        apply_create(change_request=cr, reviewer=checker)

        widget = Widget.objects.get()
        assert not LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=widget.pk,
        ).exists()

    def test_apply_create_sets_m2m_after_save(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        group_a = mixer.blend(Group)
        group_b = mixer.blend(Group)
        payload = serialize_object(Team, Team(name="t"), m2m_values={"tags": [group_a, group_b]})
        cr = _create_request(Team, payload, requested_by=maker)

        apply_create(change_request=cr, reviewer=checker)

        team = Team.objects.get()
        assert set(team.tags.all()) == {group_a, group_b}

    def test_apply_create_conflicts_when_m2m_ref_missing(self):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        group = mixer.blend(Group)
        payload = serialize_object(Team, Team(name="t"), m2m_values={"tags": [group]})
        group.delete()
        cr = _create_request(Team, payload, requested_by=maker)

        with pytest.raises(ConflictError):
            apply_create(change_request=cr, reviewer=checker)

        assert not Team.objects.exists()

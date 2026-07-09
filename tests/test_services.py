import pytest
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth.models import Group, User
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError, SelfApprovalError
from django_approve.models import ChangeRequestField
from django_approve.serializers import compute_payload_hash, serialize_object
from django_approve.services import apply_create, apply_delete, apply_field
from tests.models import Sample, Team, Widget

OLD_AMOUNT = 10
NEW_AMOUNT = 20


def _make_request(sample, requested_by, *, old_value=OLD_AMOUNT, new_value=NEW_AMOUNT):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Sample),
        object_id=sample.pk,
        field_name="amount",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=old_value,
        new_value=new_value,
        status=ApprovalStatusChoices.PENDING,
        requested_by=requested_by,
        approved_by=None,
    )


@pytest.mark.django_db
class TestApplyField:
    @pytest.fixture
    def sample(self):
        return mixer.blend(Sample, amount=OLD_AMOUNT)

    def test_apply_field_blocks_self_approval(self, sample):
        maker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)

        with pytest.raises(SelfApprovalError):
            apply_field(change_request=change_request, reviewer=maker)

        sample.refresh_from_db()
        assert sample.amount == OLD_AMOUNT

    def test_apply_field_allows_different_reviewer(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)

        apply_field(change_request=change_request, reviewer=checker)

        sample.refresh_from_db()
        assert sample.amount == NEW_AMOUNT

    @override_settings(APPROVE_REQUIRE_DIFFERENT_USER=False)
    def test_apply_field_allows_self_approval_when_disabled(self, sample):
        maker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)

        apply_field(change_request=change_request, reviewer=maker)

        sample.refresh_from_db()
        assert sample.amount == NEW_AMOUNT

    def test_apply_field_raises_conflict_when_fk_target_deleted(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        new_owner = mixer.blend(User)
        new_owner_pk = new_owner.pk
        change_request = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="owner",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=sample.owner_id,
            new_value=new_owner_pk,
            status=ApprovalStatusChoices.PENDING,
            requested_by=maker,
            approved_by=None,
        )
        new_owner.delete()

        with pytest.raises(ConflictError):
            apply_field(change_request=change_request, reviewer=checker)

    def test_apply_field_raises_conflict_when_object_deleted(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)
        sample.delete()

        with pytest.raises(ConflictError):
            apply_field(change_request=change_request, reviewer=checker)

    def test_apply_field_rejects_non_pending_request(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)
        change_request.status = ApprovalStatusChoices.REJECTED
        change_request.save(update_fields=["status"])

        with pytest.raises(ConflictError):
            apply_field(change_request=change_request, reviewer=checker)

        sample.refresh_from_db()
        assert sample.amount == OLD_AMOUNT

    def test_apply_field_does_not_fetch_old_fk_target(self, sample, django_assert_max_num_queries):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        new_owner = mixer.blend(User)
        change_request = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="owner",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=sample.owner_id,
            new_value=new_owner.pk,
            status=ApprovalStatusChoices.PENDING,
            requested_by=maker,
            approved_by=None,
        )

        with django_assert_max_num_queries(7):
            apply_field(change_request=change_request, reviewer=checker)

    def test_apply_field_logs_change_attributed_to_requester(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)

        apply_field(change_request=change_request, reviewer=checker)

        entry = LogEntry.objects.get(
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
        )
        assert entry.user_id == maker.pk
        assert entry.action_flag == CHANGE
        assert "Amount" in entry.get_change_message()

    def test_apply_field_skips_log_when_requester_deleted(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        change_request = _make_request(sample, requested_by=maker)
        maker.delete()
        change_request.refresh_from_db()

        apply_field(change_request=change_request, reviewer=checker)

        assert not LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
        ).exists()


def _make_m2m_request(sample, requested_by, *, old_value, new_value):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Sample),
        object_id=sample.pk,
        field_name="tags",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=old_value,
        new_value=new_value,
        status=ApprovalStatusChoices.PENDING,
        requested_by=requested_by,
        approved_by=None,
    )


@pytest.mark.django_db
class TestApplyFieldM2M:
    @pytest.fixture
    def sample(self):
        sample = mixer.blend(Sample)
        sample.tags.set([])
        return sample

    def test_apply_field_sets_m2m(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        group_a = mixer.blend(Group)
        group_b = mixer.blend(Group)
        change_request = _make_m2m_request(
            sample,
            requested_by=maker,
            old_value=[],
            new_value=sorted([group_a.pk, group_b.pk]),
        )

        apply_field(change_request=change_request, reviewer=checker)

        assert set(sample.tags.all()) == {group_a, group_b}

    def test_apply_field_m2m_replaces_existing_set(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        old_group = mixer.blend(Group)
        new_group = mixer.blend(Group)
        sample.tags.set([old_group])
        change_request = _make_m2m_request(
            sample,
            requested_by=maker,
            old_value=[old_group.pk],
            new_value=[new_group.pk],
        )

        apply_field(change_request=change_request, reviewer=checker)

        assert set(sample.tags.all()) == {new_group}

    def test_apply_field_m2m_raises_conflict_when_current_set_changed(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        group = mixer.blend(Group)
        change_request = _make_m2m_request(sample, requested_by=maker, old_value=[], new_value=[group.pk])
        other_group = mixer.blend(Group)
        sample.tags.set([other_group])

        with pytest.raises(ConflictError):
            apply_field(change_request=change_request, reviewer=checker)

    def test_apply_field_m2m_raises_conflict_when_new_ref_missing(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        group = mixer.blend(Group)
        missing_pk = group.pk + 1000
        change_request = _make_m2m_request(sample, requested_by=maker, old_value=[], new_value=[missing_pk])

        with pytest.raises(ConflictError):
            apply_field(change_request=change_request, reviewer=checker)

    def test_apply_field_m2m_logs_change(self, sample):
        maker = mixer.blend(User)
        checker = mixer.blend(User)
        group = mixer.blend(Group)
        change_request = _make_m2m_request(sample, requested_by=maker, old_value=[], new_value=[group.pk])

        apply_field(change_request=change_request, reviewer=checker)

        entry = LogEntry.objects.get(
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
        )
        assert entry.action_flag == CHANGE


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

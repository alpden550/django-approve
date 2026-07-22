import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.models import Group, User
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.exceptions import ConflictError
from django_approve.models import ChangeRequestField
from django_approve.services import apply_field
from tests.models import Sample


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

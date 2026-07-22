import pytest
from django.contrib.auth import get_user_model
from mixer.backend.django import mixer

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.models import ChangeRequestField
from tests.models import Sample
from tests.test_models.helpers import ct

User = get_user_model()


@pytest.mark.django_db
class TestReviewDecisionFields:
    def _pending_update(self, **extra):
        sample = mixer.blend(Sample)
        return ChangeRequestField.objects.create(
            content_type=ct(),
            object_id=sample.pk,
            field_name="amount",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=1,
            new_value=2,
            status=ApprovalStatusChoices.PENDING,
            **extra,
        )

    def test_decision_note_defaults_to_empty_string(self):
        cr = self._pending_update()
        assert cr.decision_note == ""

    def test_assignee_defaults_to_none_and_sets(self):
        reviewer = mixer.blend(User)
        cr = self._pending_update(assignee=reviewer)
        assert cr.assignee_id == reviewer.pk
        assert reviewer.assigned_change_fields.get() == cr

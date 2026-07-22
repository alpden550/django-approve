import pytest
from django.contrib.admin.sites import AdminSite
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.models import ChangeRequestField
from tests.helpers import FakeForm, S, post_request, request_as
from tests.test_admin.helpers import request_by


@pytest.mark.django_db
class TestAssigneeLock:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_can_decide_unassigned_is_true(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        assert admin_obj._can_decide(cr, reviewer) is True

    def test_can_decide_other_assignee_is_false(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        assert admin_obj._can_decide(cr, b) is False

    def test_can_decide_superuser_overrides(self):
        admin_obj = self._admin()
        a = mixer.blend("auth.User")
        su = mixer.blend("auth.User", is_superuser=True)
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        assert admin_obj._can_decide(cr, su) is True

    def test_deciding_unassigned_auto_claims(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        request = post_request(reviewer)
        form = FakeForm(changed_data=["status"], cleaned_data={})
        cr.status = S.REJECTED
        admin_obj.save_model(request, cr, form, change=True)
        cr.refresh_from_db()
        assert cr.assignee_id == reviewer.pk

    def test_locked_out_reviewer_cannot_decide(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        cr.save(update_fields=["assignee"])
        request = post_request(b)
        form = FakeForm(changed_data=["status"], cleaned_data={})
        cr.status = S.REJECTED
        admin_obj.save_model(request, cr, form, change=True)
        cr.refresh_from_db()
        assert cr.status == S.PENDING


@pytest.mark.django_db
class TestClaimRelease:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_claim_sets_assignee_on_unassigned(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        request = post_request(reviewer)
        admin_obj.claim(request, ChangeRequestField.objects.filter(pk=cr.pk))
        cr.refresh_from_db()
        assert cr.assignee_id == reviewer.pk

    def test_claim_skips_request_held_by_another(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        cr.save(update_fields=["assignee"])
        request = post_request(b)
        admin_obj.claim(request, ChangeRequestField.objects.filter(pk=cr.pk))
        cr.refresh_from_db()
        assert cr.assignee_id == a.pk  # untouched

    def test_release_by_assignee_clears(self):
        admin_obj = self._admin()
        a = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        cr.save(update_fields=["assignee"])
        request = post_request(a)
        admin_obj.release(request, ChangeRequestField.objects.filter(pk=cr.pk))
        cr.refresh_from_db()
        assert cr.assignee_id is None

    def test_release_by_other_reviewer_is_ignored(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        cr.save(update_fields=["assignee"])
        request = post_request(b)
        admin_obj.release(request, ChangeRequestField.objects.filter(pk=cr.pk))
        cr.refresh_from_db()
        assert cr.assignee_id == a.pk  # only assignee or superuser may release


@pytest.mark.django_db
class TestDecisionNoteForm:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_reject_without_note_is_invalid(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        form_class = admin_obj.get_form(request_as(reviewer), obj=cr)
        form = form_class(data={"status": S.REJECTED.value, "decision_note": ""}, instance=cr)
        assert not form.is_valid()
        assert "decision_note" in form.errors

    def test_reject_with_note_is_valid(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        form_class = admin_obj.get_form(request_as(reviewer), obj=cr)
        form = form_class(data={"status": S.REJECTED.value, "decision_note": "wrong quarter"}, instance=cr)
        assert form.is_valid(), form.errors

    def test_approve_without_note_is_valid(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        form_class = admin_obj.get_form(request_as(reviewer), obj=cr)
        form = form_class(data={"status": S.APPROVED.value, "decision_note": ""}, instance=cr)
        assert form.is_valid(), form.errors

    def test_decision_note_readonly_on_terminal(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.status = S.REJECTED
        cr.save(update_fields=["status"])
        assert "decision_note" in admin_obj.get_readonly_fields(request_as(reviewer), obj=cr)

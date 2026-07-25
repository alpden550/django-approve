import pytest
from django.contrib.admin.sites import AdminSite
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.models import ChangeRequestField
from tests.helpers import FakeForm, S, post_request, request_as
from tests.test_admin.test_helpers import applicable_request_by, request_by


@pytest.mark.django_db
class TestAssigneeLock:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_can_decide_unassigned_is_true(self):
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        assert cr.can_be_decided_by(reviewer) is True

    def test_can_decide_other_assignee_is_false(self):
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        assert cr.can_be_decided_by(b) is False

    def test_can_decide_superuser_overrides(self):
        a = mixer.blend("auth.User")
        su = mixer.blend("auth.User", is_superuser=True)
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        assert cr.can_be_decided_by(su) is True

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

    def test_author_can_withdraw_a_request_claimed_by_a_reviewer(self):
        admin_obj = self._admin()
        author, reviewer = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(author)
        cr.assignee = reviewer
        cr.save(update_fields=["assignee"])

        cr.status = S.CANCELLED
        admin_obj.save_model(post_request(author), cr, FakeForm(["status"], {}), change=True)

        cr.refresh_from_db()
        assert cr.status == S.CANCELLED
        assert cr.assignee_id == reviewer.pk

    def test_withdrawal_does_not_claim_the_request(self):
        admin_obj = self._admin()
        author = mixer.blend("auth.User")
        cr = request_by(author)

        cr.status = S.CANCELLED
        admin_obj.save_model(post_request(author), cr, FakeForm(["status"], {}), change=True)

        cr.refresh_from_db()
        assert cr.assignee_id is None

    def test_locked_out_reviewer_cannot_edit_the_decision_note(self):
        admin_obj = self._admin()
        holder, other = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = holder
        cr.decision_note = "held by the assignee"
        cr.save(update_fields=["assignee", "decision_note"])

        cr.decision_note = "written by a stranger"
        admin_obj.save_model(post_request(other), cr, FakeForm(["decision_note"], {}), change=True)

        cr.refresh_from_db()
        assert cr.decision_note == "held by the assignee"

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

    def test_decision_note_editable_while_stored_status_is_pending(self):
        """A failed POST leaves `rejected` on the in-memory instance; the note must stay writable."""
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.status = S.REJECTED

        assert "decision_note" not in admin_obj.get_readonly_fields(request_as(reviewer), obj=cr)

    def test_terminal_form_validates_without_the_frozen_note(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.status = S.REJECTED
        cr.save(update_fields=["status"])
        form_class = admin_obj.get_form(request_as(reviewer), obj=cr)

        form = form_class(data={"status": S.REJECTED.value}, instance=cr)

        assert "decision_note" not in form.fields
        assert form.is_valid(), form.errors


@pytest.mark.django_db
class TestAssigneeVisibility:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_assignee_is_a_list_column(self):
        assert "assignee" in self._admin().list_display

    def test_assignee_is_shown_on_the_form(self):
        admin_obj = self._admin()
        cr = request_by(mixer.blend("auth.User"))
        fieldsets = admin_obj.get_fieldsets(request_as(mixer.blend("auth.User")), obj=cr)
        fields = [name for _, section in fieldsets for name in section["fields"]]

        assert "assignee" in fields

    def test_assignee_is_readonly(self):
        admin_obj = self._admin()
        cr = request_by(mixer.blend("auth.User"))

        assert "assignee" in admin_obj.get_readonly_fields(request_as(mixer.blend("auth.User")), obj=cr)


@pytest.mark.django_db
class TestBatchRejectPage:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_first_call_renders_confirmation(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        request = post_request(reviewer, {"action": "reject", "_selected_action": [str(cr.pk)]})

        response = admin_obj.reject(request, ChangeRequestField.objects.filter(pk=cr.pk))

        assert response is not None
        cr.refresh_from_db()
        assert cr.status == S.PENDING

    def test_confirm_applies_note_to_all(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr1 = request_by(mixer.blend("auth.User"))
        cr2 = request_by(mixer.blend("auth.User"))
        request = post_request(
            reviewer,
            {
                "action": "reject",
                "_selected_action": [str(cr1.pk), str(cr2.pk)],
                "confirm_reject": "1",
                "decision_note": "duplicate batch",
            },
        )

        result = admin_obj.reject(request, ChangeRequestField.objects.filter(pk__in=[cr1.pk, cr2.pk]))

        assert result is None
        for cr in (cr1, cr2):
            cr.refresh_from_db()
            assert cr.status == S.REJECTED
            assert cr.decision_note == "duplicate batch"

    def test_confirm_without_note_re_renders(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        request = post_request(
            reviewer,
            {
                "action": "reject",
                "_selected_action": [str(cr.pk)],
                "confirm_reject": "1",
                "decision_note": "   ",
            },
        )

        response = admin_obj.reject(request, ChangeRequestField.objects.filter(pk=cr.pk))

        assert response is not None
        cr.refresh_from_db()
        assert cr.status == S.PENDING

    def test_confirm_auto_claims_an_unclaimed_request(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        request = post_request(
            reviewer,
            {
                "action": "reject",
                "_selected_action": [str(cr.pk)],
                "confirm_reject": "1",
                "decision_note": "no",
            },
        )

        admin_obj.reject(request, ChangeRequestField.objects.filter(pk=cr.pk))

        cr.refresh_from_db()
        assert cr.status == S.REJECTED
        assert cr.assignee == reviewer

    def test_confirm_keeps_the_original_assignee_on_a_claimed_request(self):
        admin_obj = self._admin()
        holder = mixer.blend("auth.User")
        su = mixer.blend("auth.User", is_superuser=True)
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = holder
        cr.save(update_fields=["assignee"])
        request = post_request(
            su,
            {
                "action": "reject",
                "_selected_action": [str(cr.pk)],
                "confirm_reject": "1",
                "decision_note": "override",
            },
        )

        admin_obj.reject(request, ChangeRequestField.objects.filter(pk=cr.pk))

        cr.refresh_from_db()
        assert cr.status == S.REJECTED
        assert cr.assignee == holder

    def test_confirm_skips_request_claimed_by_another(self):
        admin_obj = self._admin()
        a, b = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = request_by(mixer.blend("auth.User"))
        cr.assignee = a
        cr.save(update_fields=["assignee"])
        request = post_request(
            b,
            {
                "action": "reject",
                "_selected_action": [str(cr.pk)],
                "confirm_reject": "1",
                "decision_note": "not mine",
            },
        )

        admin_obj.reject(request, ChangeRequestField.objects.filter(pk=cr.pk))

        cr.refresh_from_db()
        assert cr.status == S.PENDING
        assert cr.decision_note == ""

    def test_confirm_reports_how_many_were_skipped(self):
        admin_obj = self._admin()
        holder, other = mixer.blend("auth.User"), mixer.blend("auth.User")
        claimed = request_by(mixer.blend("auth.User"))
        claimed.assignee = holder
        claimed.save(update_fields=["assignee"])
        free = request_by(mixer.blend("auth.User"))
        request = post_request(
            other,
            {
                "action": "reject",
                "_selected_action": [str(claimed.pk), str(free.pk)],
                "confirm_reject": "1",
                "decision_note": "batch",
            },
        )

        admin_obj.reject(request, ChangeRequestField.objects.filter(pk__in=[claimed.pk, free.pk]))

        reported = " ".join(str(message) for message in request._messages)
        assert "Rejected: 1" in reported
        assert "skipped (claimed by another reviewer): 1" in reported


@pytest.mark.django_db
class TestBatchApproveLock:
    def _admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_skips_request_claimed_by_another(self):
        admin_obj = self._admin()
        holder, other = mixer.blend("auth.User"), mixer.blend("auth.User")
        cr = applicable_request_by(mixer.blend("auth.User"))
        cr.assignee = holder
        cr.save(update_fields=["assignee"])

        admin_obj.approve(post_request(other), ChangeRequestField.objects.filter(pk=cr.pk))

        cr.refresh_from_db()
        assert cr.status == S.PENDING
        assert cr.assignee == holder

    def test_auto_claims_an_unclaimed_request(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = applicable_request_by(mixer.blend("auth.User"))

        admin_obj.approve(post_request(reviewer), ChangeRequestField.objects.filter(pk=cr.pk))

        cr.refresh_from_db()
        assert cr.status == S.APPROVED
        assert cr.assignee == reviewer

    def test_decides_a_request_the_reviewer_holds(self):
        admin_obj = self._admin()
        reviewer = mixer.blend("auth.User")
        cr = applicable_request_by(mixer.blend("auth.User"))
        cr.assignee = reviewer
        cr.save(update_fields=["assignee"])

        admin_obj.approve(post_request(reviewer), ChangeRequestField.objects.filter(pk=cr.pk))

        cr.refresh_from_db()
        assert cr.status == S.APPROVED
        assert cr.assignee == reviewer

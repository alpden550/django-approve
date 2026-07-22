import pytest
from django.contrib.admin.sites import AdminSite
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.models import ChangeRequestField
from tests.helpers import FakeForm, S, post_request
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

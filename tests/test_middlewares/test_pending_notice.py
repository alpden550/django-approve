import pytest
from django.urls import reverse
from mixer.backend.django import mixer

from django_approve.middlewares import PendingApprovalsNoticeMiddleware
from tests.helpers import request_as
from tests.test_middlewares.helpers import approver, pending_request


@pytest.mark.django_db
class TestPendingApprovalsNoticeMiddleware:
    @pytest.fixture
    def middleware(self):
        return PendingApprovalsNoticeMiddleware(get_response=lambda request: "response")

    def test_notifies_approver_of_pending_requests_on_admin_index(self, middleware):
        reviewer = approver()
        pending_request()
        request = request_as(reviewer, "/admin/")

        middleware(request)

        messages = list(request._messages)
        assert len(messages) == 1
        assert "1 change request" in str(messages[0])

    def test_notice_points_at_the_queue_dashboard(self, middleware):
        reviewer = approver()
        pending_request()
        request = request_as(reviewer, "/admin/")

        middleware(request)

        notice = str(next(iter(request._messages)))
        assert reverse("admin:django_approve_changerequestfield_dashboard") in notice

    def test_no_notice_without_pending_requests(self, middleware):
        reviewer = approver()
        request = request_as(reviewer, "/admin/")

        middleware(request)

        assert not list(request._messages)

    def test_no_notice_for_non_approver(self, middleware):
        user = mixer.blend("auth.User", is_active=True)
        pending_request()
        request = request_as(user, "/admin/")

        middleware(request)

        assert not list(request._messages)

    def test_no_notice_outside_admin_index(self, middleware):
        reviewer = approver()
        pending_request()
        request = request_as(reviewer, "/admin/login/")

        middleware(request)

        assert not list(request._messages)

    def test_no_notice_for_inactive_approver(self, middleware):
        reviewer = approver(is_active=False)
        pending_request()
        request = request_as(reviewer, "/admin/")

        middleware(request)

        assert not list(request._messages)

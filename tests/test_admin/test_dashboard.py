from datetime import timedelta
from http import HTTPStatus

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone
from mixer.backend.django import mixer

from django_approve.admin.dashboard import QueueDashboard
from tests.helpers import S
from tests.models import Sample, Widget
from tests.test_admin.test_helpers import (
    backdate,
    claimed_by,
    pending_create,
    request_by,
    reviewer,
)

TOP_ROWS = QueueDashboard.TOP_ROWS
AGE_LABELS = [label for label, _ in QueueDashboard.AGE_BUCKETS]


@pytest.fixture
def dashboard():
    return QueueDashboard(mixer.blend("auth.User"))


@pytest.mark.django_db
class TestPendingCounters:
    def test_counters_split_total_mine_and_unclaimed(self):
        reviewer = mixer.blend("auth.User")
        claimed_by(reviewer)
        claimed_by(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        counters = QueueDashboard(reviewer).counters()

        assert counters == {"total": 3, "mine": 1, "unclaimed": 1}

    def test_only_pending_requests_are_counted(self):
        reviewer = mixer.blend("auth.User")
        decided = claimed_by(reviewer)
        decided.status = S.REJECTED
        decided.save(update_fields=["status"])
        request_by(mixer.blend("auth.User"))

        counters = QueueDashboard(reviewer).counters()

        assert counters == {"total": 1, "mine": 0, "unclaimed": 1}


@pytest.mark.django_db
class TestPendingByAssignee:
    def test_requests_without_a_reviewer_are_pinned_first(self, dashboard):
        claimed_by(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        rows = dashboard.by_assignee()

        assert rows[0]["label"] == QueueDashboard.UNCLAIMED_LABEL
        assert rows[0]["count"] == 1

    def test_rows_beyond_the_top_fold_into_the_rest(self, dashboard):
        for _ in range(TOP_ROWS + 3):
            claimed_by(mixer.blend("auth.User"))

        rows = dashboard.by_assignee()

        assert len(rows) == TOP_ROWS + 1
        assert sum(row["count"] for row in rows) == TOP_ROWS + 3

    def test_unclaimed_never_folds_into_the_rest(self, dashboard):
        request_by(mixer.blend("auth.User"))
        for _ in range(TOP_ROWS + 3):
            claimed_by(mixer.blend("auth.User"))

        rows = dashboard.by_assignee()

        assert rows[0]["label"] == QueueDashboard.UNCLAIMED_LABEL

    def test_bars_are_scaled_to_the_largest_row(self, dashboard):
        busy = mixer.blend("auth.User")
        claimed_by(busy)
        claimed_by(busy)
        claimed_by(mixer.blend("auth.User"))

        shares = [row["share"] for row in dashboard.by_assignee()]

        assert max(shares) == 100
        assert min(shares) == 50

    def test_rows_carry_the_changelist_filters(self, dashboard):
        reviewer = mixer.blend("auth.User")
        claimed_by(reviewer)
        request_by(mixer.blend("auth.User"))

        unclaimed_row, reviewer_row = dashboard.by_assignee()

        assert "status__exact=pending" in reviewer_row["query"]
        assert f"assignee__id__exact={reviewer.pk}" in reviewer_row["query"]
        assert "assignee__isnull=True" in unclaimed_row["query"]

    def test_only_pending_requests_are_counted(self, dashboard):
        decided = claimed_by(mixer.blend("auth.User"))
        decided.status = S.APPROVED
        decided.save(update_fields=["status"])

        assert dashboard.by_assignee() == []


@pytest.mark.django_db
class TestPendingByTargetModel:
    def test_target_model_rows_use_content_type_names(self, dashboard):
        request_by(mixer.blend("auth.User"))
        pending_create(Widget, {"name": "w", "quantity": 1}, requested_by=mixer.blend("auth.User"))

        labels = {row["label"] for row in dashboard.by_target_model()}

        assert labels == {ContentType.objects.get_for_model(model).name for model in (Sample, Widget)}

    def test_rows_link_to_the_target_model_filter(self, dashboard):
        pending_create(Widget, {"name": "w", "quantity": 1}, requested_by=mixer.blend("auth.User"))
        content_type = ContentType.objects.get_for_model(Widget)

        (row,) = dashboard.by_target_model()

        assert f"target_model={content_type.pk}" in row["query"]


@pytest.mark.django_db
class TestPendingByAge:
    def test_age_buckets_place_requests_by_created(self, dashboard):
        now = timezone.now()
        for age in (timedelta(hours=2), timedelta(days=2), timedelta(days=5), timedelta(days=30)):
            backdate(request_by(mixer.blend("auth.User")), now - age)

        counts = [row["count"] for row in dashboard.by_age()]

        assert counts == [1, 1, 1, 1]

    def test_buckets_are_reported_even_when_empty(self, dashboard):
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=30))

        rows = dashboard.by_age()

        assert [row["label"] for row in rows] == AGE_LABELS
        assert [row["count"] for row in rows] == [0, 0, 0, 1]

    def test_oldest_bucket_is_flagged(self, dashboard):
        rows = dashboard.by_age()

        assert rows[-1]["is_oldest"] is True
        assert not any(row["is_oldest"] for row in rows[:-1])

    def test_rows_carry_the_created_window(self, dashboard):
        rows = dashboard.by_age()

        assert "created__gte=" in rows[0]["query"]
        assert "created__lt=" not in rows[0]["query"]
        assert "created__gte=" not in rows[-1]["query"]
        assert "created__lt=" in rows[-1]["query"]

    def test_subclass_can_move_the_age_boundaries(self):
        class Fortnightly(QueueDashboard):
            AGE_BUCKETS = (("Under 14 days", 14), ("Over 14 days", None))

        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=10))

        rows = Fortnightly(mixer.blend("auth.User")).by_age()

        assert [row["count"] for row in rows] == [1, 0]


@pytest.mark.django_db
class TestDashboardView:
    URL = "/admin/django_approve/changerequestfield/dashboard/"

    def test_reviewer_sees_the_dashboard(self, client):
        client.force_login(reviewer())

        response = client.get(self.URL)

        assert response.status_code == HTTPStatus.OK

    def test_the_route_is_reversible(self):
        assert reverse("admin:django_approve_changerequestfield_dashboard") == self.URL

    def test_user_without_permission_is_denied(self, client):
        client.force_login(mixer.blend("auth.User", is_staff=True, is_active=True))

        response = client.get(self.URL)

        assert response.status_code == HTTPStatus.FORBIDDEN

    def test_anonymous_user_is_redirected_to_login(self, client):
        response = client.get(self.URL)

        assert response.status_code == HTTPStatus.FOUND

    def test_tiles_report_the_queue(self, client):
        me = reviewer()
        claimed_by(me)
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        tiles = client.get(self.URL).context["tiles"]

        assert [tile["count"] for tile in tiles] == [2, 1, 1]

    def test_rows_link_into_the_changelist_with_filters(self, client):
        me = reviewer()
        claimed_by(me)
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        expected = f"/admin/django_approve/changerequestfield/?status__exact=pending&amp;assignee__id__exact={me.pk}"
        assert expected in content

    def test_oldest_bucket_is_marked_with_text(self, client):
        me = reviewer()
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=30))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "needs attention" in content

    def test_empty_queue_renders_a_placeholder(self, client):
        client.force_login(reviewer())

        response = client.get(self.URL)

        assert response.context["is_empty"] is True
        assert "Nothing is waiting for review." in response.content.decode()

    def test_changelist_offers_a_link_to_the_dashboard(self, client):
        client.force_login(reviewer())

        content = client.get("/admin/django_approve/changerequestfield/").content.decode()

        assert self.URL in content

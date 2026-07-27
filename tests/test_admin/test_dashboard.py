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
    decided,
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
        me = mixer.blend("auth.User")
        claimed_by(me)
        claimed_by(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        counters = QueueDashboard(me).counters

        assert counters == {"total": 3, "mine": 1, "unclaimed": 1}

    def test_only_pending_requests_are_counted(self):
        me = mixer.blend("auth.User")
        decided = claimed_by(me)
        decided.status = S.REJECTED
        decided.save(update_fields=["status"])
        request_by(mixer.blend("auth.User"))

        counters = QueueDashboard(me).counters

        assert counters == {"total": 1, "mine": 0, "unclaimed": 1}

    def test_the_tiles_and_the_bar_share_one_aggregate(self, dashboard, django_assert_num_queries):
        request_by(mixer.blend("auth.User"))

        with django_assert_num_queries(1):
            dashboard.tiles()
            dashboard.composition()


@pytest.mark.django_db
class TestTiles:
    def test_the_headline_tiles_size_themselves_against_the_queue(self):
        me = mixer.blend("auth.User")
        claimed_by(me)
        for _ in range(3):
            request_by(mixer.blend("auth.User"))

        _, mine, unclaimed = QueueDashboard(me).tiles()

        assert mine["note"] == "25% of queue"
        assert unclaimed["note"] == "75% of queue"

    def test_an_empty_queue_leaves_the_tiles_without_a_share(self, dashboard):
        assert [tile["note"] for tile in dashboard.tiles()] == [None, None, None]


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

    def test_the_unclaimed_row_is_flagged_so_colour_is_not_the_only_cue(self, dashboard):
        claimed_by(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        unclaimed_row, reviewer_row = dashboard.by_assignee()

        assert unclaimed_row["is_unclaimed"] is True
        assert "is_unclaimed" not in reviewer_row

    def test_bars_are_scaled_to_the_largest_row(self, dashboard):
        busy = mixer.blend("auth.User")
        claimed_by(busy)
        claimed_by(busy)
        claimed_by(mixer.blend("auth.User"))

        shares = [row["share"] for row in dashboard.by_assignee()]

        assert max(shares) == 100
        assert min(shares) == 50

    def test_rows_carry_the_changelist_filters(self, dashboard):
        assignee = mixer.blend("auth.User")
        claimed_by(assignee)
        request_by(mixer.blend("auth.User"))

        unclaimed_row, reviewer_row = dashboard.by_assignee()

        assert "status__exact=pending" in reviewer_row["query"]
        assert f"assignee__id__exact={assignee.pk}" in reviewer_row["query"]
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

    def test_rows_carry_their_ordinal_step(self, dashboard):
        rows = dashboard.by_age()

        assert [row["ramp"] for row in rows] == list(range(1, len(AGE_LABELS) + 1))

    def test_other_tables_have_no_ordinal_step(self, dashboard):
        request_by(mixer.blend("auth.User"))

        assert "ramp" not in dashboard.by_assignee()[0]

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
class TestOldest:
    def test_reports_the_age_of_the_longest_waiting_request(self, dashboard):
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=9, hours=2))
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=1))

        assert dashboard.oldest()["days"] == 9

    def test_reports_the_day_the_longest_waiting_request_arrived(self, dashboard):
        arrived = timezone.now() - timedelta(days=9)
        backdate(request_by(mixer.blend("auth.User")), arrived)

        assert dashboard.oldest()["since"] == timezone.localtime(arrived).date()

    def test_links_at_the_request_that_has_waited_longest(self, dashboard):
        oldest = backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=9))
        request_by(mixer.blend("auth.User"))

        expected = reverse("admin:django_approve_changerequestfield_change", args=[oldest.pk])

        assert dashboard.oldest()["url"] == expected

    def test_is_none_on_an_empty_queue(self, dashboard):
        assert dashboard.oldest() is None

    def test_ignores_terminal_requests(self, dashboard):
        decided = backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=40))
        decided.status = S.APPROVED
        decided.save(update_fields=["status"])

        assert dashboard.oldest() is None


@pytest.mark.django_db
class TestNeedsAttention:
    def test_lists_only_requests_past_the_last_bucket(self, dashboard):
        old = backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=9))
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=2))

        rows = dashboard.needs_attention()

        assert [row["pk"] for row in rows] == [old.pk]

    def test_orders_oldest_first_and_caps_the_list(self, dashboard):
        now = timezone.now()
        for age in range(10, 10 + QueueDashboard.ATTENTION_ROWS + 3):
            backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=age))

        rows = dashboard.needs_attention()

        assert len(rows) == QueueDashboard.ATTENTION_ROWS
        assert [row["days"] for row in rows] == sorted((row["days"] for row in rows), reverse=True)

    def test_a_subclass_without_a_bounded_bucket_calls_everything_out(self):
        class Ageless(QueueDashboard):
            AGE_BUCKETS = (("Any age", None),)

        dashboard = Ageless(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        assert dashboard.attention_after() == 0
        assert len(dashboard.needs_attention()) == 1

    def test_rows_carry_a_link_and_the_current_holder(self, dashboard):
        holder = mixer.blend("auth.User")
        old = backdate(claimed_by(holder), timezone.now() - timedelta(days=9))

        (row,) = dashboard.needs_attention()

        assert row["url"] == reverse("admin:django_approve_changerequestfield_change", args=[old.pk])
        assert row["assignee"] == str(holder)

    def test_unclaimed_row_says_so(self, dashboard):
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=9))

        (row,) = dashboard.needs_attention()

        assert row["assignee"] == QueueDashboard.UNCLAIMED_LABEL


@pytest.mark.django_db
class TestArrivals:
    def test_counts_one_bar_per_day_in_the_window(self, dashboard):
        arrivals = dashboard.arrivals()

        assert len(arrivals["bars"]) == QueueDashboard.ARRIVAL_DAYS

    def test_places_requests_on_the_day_they_arrived(self, dashboard):
        now = timezone.now()
        backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=1))
        backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=1))
        backdate(request_by(mixer.blend("auth.User")), now)

        counts = [bar["count"] for bar in dashboard.arrivals()["bars"]]

        assert counts[-1] == 1
        assert counts[-2] == 2

    def test_counts_every_request_not_only_pending(self, dashboard):
        decided = request_by(mixer.blend("auth.User"))
        decided.status = S.APPROVED
        decided.save(update_fields=["status"])

        assert dashboard.arrivals()["bars"][-1]["count"] == 1

    def test_bars_are_scaled_against_the_busiest_day(self, dashboard):
        now = timezone.now()
        for _ in range(4):
            backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=1))
        backdate(request_by(mixer.blend("auth.User")), now)

        arrivals = dashboard.arrivals()

        assert arrivals["peak"] == 4
        assert arrivals["bars"][-2]["height"] == 100
        assert arrivals["bars"][-1]["height"] == 25

    def test_the_busiest_day_is_flagged_for_a_direct_label(self, dashboard):
        backdate(request_by(mixer.blend("auth.User")), timezone.now())

        flagged = [bar["is_peak"] for bar in dashboard.arrivals()["bars"]]

        assert flagged.count(True) == 1
        assert flagged[-1] is True

    def test_an_empty_window_reports_no_peak_and_flat_bars(self, dashboard):
        arrivals = dashboard.arrivals()

        assert arrivals["peak"] == 0
        assert {bar["height"] for bar in arrivals["bars"]} == {0.0}
        assert not any(bar["is_peak"] for bar in arrivals["bars"])

    def test_carries_both_edges_of_the_window(self, dashboard):
        arrivals = dashboard.arrivals()

        assert arrivals["starts"] == timezone.localdate() - timedelta(days=QueueDashboard.ARRIVAL_DAYS - 1)
        assert arrivals["ends"] == timezone.localdate()

    def test_totals_the_intake_over_the_window(self, dashboard):
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=2))
        backdate(request_by(mixer.blend("auth.User")), timezone.now())

        assert dashboard.arrivals()["total"] == 2

    def test_the_intake_never_counts_a_day_the_chart_has_no_column_for(self, dashboard):
        stray = timezone.now() - timedelta(days=QueueDashboard.ARRIVAL_DAYS) + timedelta(seconds=1)
        for _ in range(2):
            backdate(request_by(mixer.blend("auth.User")), stray)
        backdate(request_by(mixer.blend("auth.User")), timezone.now())

        arrivals = dashboard.arrivals()

        assert sum(bar["count"] for bar in arrivals["bars"]) == arrivals["total"]
        assert arrivals["peak"] == max(bar["count"] for bar in arrivals["bars"])


@pytest.mark.django_db
class TestComposition:
    def test_segments_sum_to_the_total(self):
        me = mixer.blend("auth.User")
        claimed_by(me)
        claimed_by(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        segments = QueueDashboard(me).composition()

        assert [(segment["slot"], segment["count"]) for segment in segments] == [
            ("mine", 1),
            ("unclaimed", 1),
            ("others", 1),
        ]
        assert sum(segment["share"] for segment in segments) == 100

    def test_empty_segments_are_omitted(self):
        me = mixer.blend("auth.User")
        request_by(mixer.blend("auth.User"))

        segments = QueueDashboard(me).composition()

        assert [segment["slot"] for segment in segments] == ["unclaimed"]

    def test_an_empty_queue_has_no_segments(self, dashboard):
        assert dashboard.composition() == []


@pytest.mark.django_db
class TestTrend:
    def _arrivals(self, count, days_ago):
        for _ in range(count):
            backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=days_ago))

    def test_reports_growth_between_the_two_halves(self, dashboard):
        self._arrivals(2, days_ago=10)
        self._arrivals(3, days_ago=1)

        trend = dashboard.trend()

        assert trend["previous"] == 2
        assert trend["current"] == 3
        assert trend["percent"] == 50

    def test_a_shrinking_queue_reports_a_negative_percent(self, dashboard):
        self._arrivals(4, days_ago=10)
        self._arrivals(1, days_ago=1)

        assert dashboard.trend()["percent"] == -75

    def test_growth_is_marked_bad(self, dashboard):
        self._arrivals(2, days_ago=10)
        self._arrivals(3, days_ago=1)

        assert dashboard.trend()["tone"] == "bad"

    def test_decline_is_marked_good(self, dashboard):
        self._arrivals(4, days_ago=10)
        self._arrivals(1, days_ago=1)

        assert dashboard.trend()["tone"] == "good"

    def test_an_unchanged_window_is_flat(self, dashboard):
        self._arrivals(2, days_ago=10)
        self._arrivals(2, days_ago=1)

        trend = dashboard.trend()

        assert trend["percent"] == 0
        assert trend["tone"] == "flat"

    def test_is_absent_without_a_baseline(self, dashboard):
        self._arrivals(3, days_ago=1)

        assert dashboard.trend() is None


@pytest.mark.django_db
class TestMine:
    def test_lists_only_my_pending_requests(self):
        me = mixer.blend("auth.User")
        claimed_by(me)
        claimed_by(mixer.blend("auth.User"))
        request_by(mixer.blend("auth.User"))

        assert len(QueueDashboard(me).mine()) == 1

    def test_skips_requests_i_already_decided(self):
        me = mixer.blend("auth.User")
        closed = claimed_by(me)
        closed.status = S.APPROVED
        closed.save(update_fields=["status"])

        assert QueueDashboard(me).mine() == []

    def test_shows_the_oldest_first_and_caps_rows(self):
        me = mixer.blend("auth.User")
        now = timezone.now()
        for offset in range(QueueDashboard.MINE_ROWS + 2):
            backdate(claimed_by(me), now - timedelta(days=offset))

        rows = QueueDashboard(me).mine()

        assert len(rows) == QueueDashboard.MINE_ROWS
        assert [row["days"] for row in rows] == sorted((row["days"] for row in rows), reverse=True)


@pytest.mark.django_db
class TestThroughput:
    def _closed(self, status, waited_days, closed_days_ago=1):
        closed_at = timezone.now() - timedelta(days=closed_days_ago)
        return decided(
            request_by(mixer.blend("auth.User")),
            status,
            created=closed_at - timedelta(days=waited_days),
            updated=closed_at,
        )

    def test_counts_only_approved_and_rejected(self, dashboard):
        self._closed(S.APPROVED, waited_days=1)
        self._closed(S.REJECTED, waited_days=1)
        self._closed(S.CANCELLED, waited_days=1)
        self._closed(S.DELETED, waited_days=1)

        assert dashboard.throughput()["closed"] == 2

    def test_ignores_decisions_outside_the_window(self, dashboard):
        self._closed(S.APPROVED, waited_days=1, closed_days_ago=QueueDashboard.ARRIVAL_DAYS + 1)

        assert dashboard.throughput()["closed"] == 0

    def test_median_is_the_middle_decision_time(self, dashboard):
        self._closed(S.APPROVED, waited_days=1)
        self._closed(S.APPROVED, waited_days=4)
        self._closed(S.REJECTED, waited_days=10)

        assert dashboard.throughput()["median"] == "4.0d"

    def test_median_under_a_day_is_reported_in_hours(self, dashboard):
        self._closed(S.APPROVED, waited_days=5 / 24)

        assert dashboard.throughput()["median"] == "5h"

    def test_median_under_an_hour_is_reported_in_minutes(self, dashboard):
        self._closed(S.APPROVED, waited_days=20 / 1440)

        assert dashboard.throughput()["median"] == "20m"

    def test_an_instant_decision_is_not_rounded_down_to_nothing(self, dashboard):
        self._closed(S.APPROVED, waited_days=2 / 86400)

        assert dashboard.throughput()["median"] == "<1m"

    def test_an_empty_window_reports_no_median(self, dashboard):
        throughput = dashboard.throughput()

        assert throughput["closed"] == 0
        assert throughput["median"] is None

    def test_withdrawn_counts_only_cancelled(self, dashboard):
        self._closed(S.CANCELLED, waited_days=1)
        self._closed(S.CANCELLED, waited_days=3)
        self._closed(S.APPROVED, waited_days=1)
        self._closed(S.REJECTED, waited_days=1)
        self._closed(S.DELETED, waited_days=1)

        assert dashboard.throughput()["withdrawn"] == 2

    def test_withdrawn_ignores_cancellations_outside_the_window(self, dashboard):
        self._closed(S.CANCELLED, waited_days=1, closed_days_ago=QueueDashboard.ARRIVAL_DAYS + 1)

        assert dashboard.throughput()["withdrawn"] == 0

    def test_withdrawn_does_not_inflate_throughput(self, dashboard):
        self._closed(S.APPROVED, waited_days=2)
        self._closed(S.CANCELLED, waited_days=10)

        throughput = dashboard.throughput()

        assert throughput == {"closed": 1, "median": "2.0d", "withdrawn": 1, "withdrawn_share": 50}

    def test_withdrawn_carries_its_share_of_the_intake(self, dashboard):
        self._closed(S.CANCELLED, waited_days=1)
        for _ in range(3):
            request_by(mixer.blend("auth.User"))

        assert dashboard.throughput()["withdrawn_share"] == 25

    def test_withdrawn_share_is_absent_without_an_intake(self, dashboard):
        cancelled = self._closed(S.CANCELLED, waited_days=1)
        backdate(cancelled, timezone.now() - timedelta(days=QueueDashboard.ARRIVAL_DAYS + 1))

        throughput = dashboard.throughput()

        assert throughput["withdrawn"] == 1
        assert throughput["withdrawn_share"] is None


@pytest.mark.django_db
class TestContext:
    BLOCKS = frozenset(
        {
            "total",
            "tiles",
            "is_empty",
            "composition",
            "trend",
            "trend_days",
            "oldest",
            "arrivals",
            "needs_attention",
            "attention_note",
            "mine",
            "throughput",
            "by_assignee",
            "by_target_model",
            "by_age",
        }
    )

    def test_carries_every_block_the_template_renders(self, dashboard):
        assert set(dashboard.context()) == self.BLOCKS

    def test_the_headline_number_is_split_off_from_the_secondary_tiles(self):
        me = mixer.blend("auth.User")
        claimed_by(me)
        request_by(mixer.blend("auth.User"))

        context = QueueDashboard(me).context()

        assert context["total"]["label"] == QueueDashboard.TOTAL_LABEL
        assert [tile["label"] for tile in context["tiles"]] == [
            QueueDashboard.MINE_LABEL,
            QueueDashboard.UNCLAIMED_LABEL,
        ]

    def test_an_empty_queue_is_flagged_for_the_template(self, dashboard):
        assert dashboard.context()["is_empty"] is True

    def test_a_queue_with_anything_in_it_is_not_flagged(self, dashboard):
        request_by(mixer.blend("auth.User"))

        assert dashboard.context()["is_empty"] is False

    def test_the_attention_note_names_the_bucket_edge_it_calls_out(self, dashboard):
        assert dashboard.context()["attention_note"] == "waiting over 7 days"

    def test_a_subclass_moving_the_buckets_moves_the_note(self):
        class Fortnightly(QueueDashboard):
            AGE_BUCKETS = (("Under 14 days", 14), ("Over 14 days", None))

        assert Fortnightly(mixer.blend("auth.User")).context()["attention_note"] == "waiting over 14 days"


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

    def test_the_hero_leads_with_the_whole_queue(self, client):
        me = reviewer()
        claimed_by(me)
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        context = client.get(self.URL).context

        assert context["total"]["count"] == 2
        assert [tile["count"] for tile in context["tiles"]] == [1, 1]

    def test_the_oldest_request_is_reported(self, client):
        me = reviewer()
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=9))
        client.force_login(me)

        assert client.get(self.URL).context["oldest"]["days"] == 9

    def test_the_tiles_are_sized_against_the_queue(self, client):
        me = reviewer()
        claimed_by(me)
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert content.count("50% of queue") == 2
        assert "since" in content

    def test_stale_requests_are_called_out_with_links(self, client):
        me = reviewer()
        old = backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=9))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "Needs attention" in content
        assert reverse("admin:django_approve_changerequestfield_change", args=[old.pk]) in content

    def test_the_arrivals_chart_labels_every_day(self, client):
        me = reviewer()
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert content.count("dja-queue-trend__slot") == QueueDashboard.ARRIVAL_DAYS
        assert f"{timezone.localdate():%-d %b}: 1" in content

    def test_only_non_empty_rows_draw_a_bar(self, client):
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=30))
        client.force_login(reviewer())

        content = client.get(self.URL).content.decode()

        assert content.count('<tr class="dja-queue-row') == 6
        assert content.count("dja-queue-bar") == 3

    def test_a_day_with_no_arrivals_draws_no_bar(self, client):
        me = reviewer()
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert content.count("dja-queue-trend__bar") == 1

    def test_the_oldest_age_bucket_is_called_out_in_words_and_a_sign(self, client):
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=30))
        client.force_login(reviewer())

        content = client.get(self.URL).content.decode()

        assert "&#9888;&#65038; needs attention" in content

    def test_the_unclaimed_slice_carries_a_marker_of_its_own(self, client):
        request_by(mixer.blend("auth.User"))
        client.force_login(reviewer())

        content = client.get(self.URL).content.decode()

        assert "dja-queue-row__label--unclaimed" in content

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

    def test_the_hero_carries_the_queue_composition(self, client):
        me = reviewer()
        claimed_by(me)
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "dja-queue-mix__segment--mine" in content
        assert "dja-queue-mix__segment--unclaimed" in content
        assert "dja-queue-mix__segment--others" not in content

    def test_a_growing_queue_wears_the_bad_tone(self, client):
        me = reviewer()
        now = timezone.now()
        backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=10))
        backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=1))
        backdate(request_by(mixer.blend("auth.User")), now - timedelta(days=1))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "dja-queue-delta--bad" in content
        assert "100%" in content

    def test_the_delta_is_hidden_without_a_baseline(self, client):
        me = reviewer()
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        response = client.get(self.URL)

        assert response.context["trend"] is None
        assert "dja-queue-delta" not in response.content.decode()

    def test_my_queue_lists_the_requests_locked_to_me(self, client):
        me = reviewer()
        mine = claimed_by(me)
        backdate(claimed_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=30))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "My queue" in content
        assert content.count(reverse("admin:django_approve_changerequestfield_change", args=[mine.pk])) == 1

    def test_my_queue_is_hidden_when_nothing_is_locked_to_me(self, client):
        me = reviewer()
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "My queue" not in content

    def test_throughput_reports_the_closed_window(self, client):
        me = reviewer()
        closed_at = timezone.now() - timedelta(days=1)
        decided(
            request_by(mixer.blend("auth.User")),
            S.APPROVED,
            created=closed_at - timedelta(days=2),
            updated=closed_at,
        )
        request_by(mixer.blend("auth.User"))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "Closed <strong>1</strong>" in content
        assert "2.0d" in content
        assert "Withdrawn" not in content

    def test_withdrawn_is_reported_beside_the_throughput(self, client):
        me = reviewer()
        cancelled_at = timezone.now() - timedelta(days=1)
        decided(
            request_by(mixer.blend("auth.User")),
            S.CANCELLED,
            created=cancelled_at - timedelta(days=2),
            updated=cancelled_at,
        )
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "Withdrawn <strong>1</strong>" in content
        assert "Closed <strong>0</strong>" in content

    def test_the_arrivals_chart_names_its_window(self, client):
        client.force_login(reviewer())

        content = client.get(self.URL).content.decode()

        starts = timezone.localdate() - timedelta(days=QueueDashboard.ARRIVAL_DAYS - 1)

        assert f"last {QueueDashboard.ARRIVAL_DAYS} days" in content
        assert starts.strftime("%-d %b") in content
        assert timezone.localdate().strftime("%-d %b") in content

    def test_age_bars_carry_their_ordinal_step(self, client):
        me = reviewer()
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(hours=2))
        backdate(request_by(mixer.blend("auth.User")), timezone.now() - timedelta(days=30))
        client.force_login(me)

        content = client.get(self.URL).content.decode()

        assert "--dja-bar: var(--dja-age-1)" in content
        assert "--dja-bar: var(--dja-age-4)" in content

    def test_changelist_offers_a_link_to_the_dashboard(self, client):
        client.force_login(reviewer())

        content = client.get("/admin/django_approve/changerequestfield/").content.decode()

        assert self.URL in content

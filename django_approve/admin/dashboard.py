from datetime import date, datetime, timedelta
from functools import cached_property
from statistics import median
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q, QuerySet
from django.db.models.functions import TruncDate
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from django_approve.cons import ApprovalStatusChoices
from django_approve.models import ChangeRequestField

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR


class QueueDashboard:
    """Aggregates over the pending queue, one instance per rendered page.

    Subclass it and point `ChangeRequestFieldAdmin.dashboard_class` at the subclass to
    move the age boundaries or how many rows a table shows before folding the tail.
    """

    AGE_BUCKETS: tuple[tuple[str, int | None], ...] = (
        ("Under 1 day", 1),
        ("1-3 days", 3),
        ("3-7 days", 7),
        ("Over 7 days", None),
    )
    TOP_ROWS = 8
    ATTENTION_ROWS = 5
    MINE_ROWS = 5
    ARRIVAL_DAYS = 14
    TREND_DAYS = 7
    CLOSED_STATUSES = (ApprovalStatusChoices.APPROVED, ApprovalStatusChoices.REJECTED)
    WITHDRAWN_STATUSES = (ApprovalStatusChoices.CANCELLED,)
    TOTAL_LABEL = "In the queue"
    MINE_LABEL = "Mine"
    UNCLAIMED_LABEL = "Unclaimed"
    REST_REVIEWERS_LABEL = "Everyone else"
    REST_MODELS_LABEL = "Other models"
    UNKNOWN_MODEL_LABEL = "unknown model"

    def __init__(self, user: AbstractBaseUser) -> None:
        self.user = user

    def context(self) -> dict[str, Any]:
        """Every block the page renders, in one call.

        The shape of the page lives here rather than in the admin: which tile leads, how the
        stale-request note is worded and what counts as an empty queue all follow from the
        numbers, and a subclass that moves the age boundaries moves the note with them.
        """
        total, *tiles = self.tiles()
        return {
            "total": total,
            "tiles": tiles,
            "is_empty": not total["count"],
            "composition": self.composition(),
            "trend": self.trend(),
            "trend_days": self.TREND_DAYS,
            "oldest": self.oldest(),
            "arrivals": self.arrivals(),
            "needs_attention": self.needs_attention(),
            "attention_note": f"waiting over {self.attention_after()} days",
            "mine": self.mine(),
            "throughput": self.throughput(),
            "by_assignee": self.by_assignee(),
            "by_target_model": self.by_target_model(),
            "by_age": self.by_age(),
        }

    @cached_property
    def counters(self) -> dict[str, int]:
        """The headline numbers in one aggregate; cached, the tiles and the bar share it."""
        return self.pending().aggregate(
            total=Count("pk"),
            mine=Count("pk", filter=Q(assignee_id=self.user.pk)),
            unclaimed=Count("pk", filter=Q(assignee__isnull=True)),
        )

    def tiles(self) -> list[dict[str, Any]]:
        """The three headline numbers, each linking at the changelist slice it counts.

        Every tile but the total carries its share of the queue: a count alone doesn't say
        whether it is most of the queue or a corner of it.
        """
        counters = self.counters
        total = counters["total"]
        return [
            {**self._row(self.TOTAL_LABEL, total, self.query()), "note": None},
            {
                **self._row(self.MINE_LABEL, counters["mine"], self.query(assignee__id__exact=self.user.pk)),
                "note": self._share_note(counters["mine"], total),
            },
            {
                **self._row(self.UNCLAIMED_LABEL, counters["unclaimed"], self.query(assignee__isnull=True)),
                "note": self._share_note(counters["unclaimed"], total),
            },
        ]

    def composition(self) -> list[dict[str, Any]]:
        """The queue split into mine, unclaimed and everyone else, as one stacked bar.

        Empty slots are dropped rather than rendered as zero-width segments, and the last
        share absorbs the rounding so the segments always add up to 100%.
        """
        counters = self.counters
        total = counters["total"]
        if not total:
            return []

        slots = [
            ("mine", self.MINE_LABEL, counters["mine"], self.query(assignee__id__exact=self.user.pk)),
            ("unclaimed", self.UNCLAIMED_LABEL, counters["unclaimed"], self.query(assignee__isnull=True)),
            ("others", self.REST_REVIEWERS_LABEL, total - counters["mine"] - counters["unclaimed"], ""),
        ]
        filled = [slot for slot in slots if slot[2]]
        shares: list[float] = [round(100 * count / total, 1) for _, _, count, _ in filled]
        shares[-1] = round(100 - sum(shares[:-1]), 1)
        return [
            {**self._row(label, count, query), "slot": slot, "share": share}
            for (slot, label, count, query), share in zip(filled, shares, strict=True)
        ]

    def trend(self) -> dict[str, Any] | None:
        """Arrivals over the last `TREND_DAYS` against the rest of the arrivals window.

        A growing queue is bad news, so the tone is inverted from the finance convention.
        `None` when the earlier stretch is empty and there is no ratio to take.
        """
        counts = self._arrivals_by_day
        days = self._window_days()
        previous = sum(counts.get(day, 0) for day in days[: -self.TREND_DAYS])
        if not previous:
            return None

        current = sum(counts.get(day, 0) for day in days[-self.TREND_DAYS :])
        percent = round(100 * (current - previous) / previous)
        return {
            "previous": previous,
            "current": current,
            "percent": percent,
            "tone": "flat" if percent == 0 else "bad" if percent > 0 else "good",
        }

    def oldest(self) -> dict[str, Any] | None:
        """Age of the request that has waited longest, the day it arrived and its change form.

        Returns `None` on an empty queue.
        """
        waiting = self.pending().order_by("created").values_list("pk", "created").first()
        if waiting is None:
            return None
        pk, created = waiting
        return {
            "days": (timezone.now() - created).days,
            "since": timezone.localtime(created).date(),
            "url": reverse("admin:django_approve_changerequestfield_change", args=[pk]),
        }

    def needs_attention(self) -> list[dict[str, Any]]:
        """The oldest requests past the last age bucket, each linking at its own change form."""
        cutoff = timezone.now() - timedelta(days=self.attention_after())
        stale = (
            self.pending()
            .filter(created__lt=cutoff)
            .select_related("content_type", "assignee")
            .order_by("created")[: self.ATTENTION_ROWS]
        )
        return [self._attention_row(change_request) for change_request in stale]

    def mine(self) -> list[dict[str, Any]]:
        """The requests locked to this reviewer, oldest first."""
        rows = (
            self.pending()
            .filter(assignee=self.user)
            .select_related("content_type", "assignee")
            .order_by("created")[: self.MINE_ROWS]
        )
        return [self._attention_row(change_request) for change_request in rows]

    def throughput(self) -> dict[str, Any]:
        """Decisions taken over the trailing window, how long they took and what was withdrawn.

        Withdrawals sit beside the closed count and never inside it: folding them in would
        grow the metric whenever requesters back out. The median is computed in Python
        because `Percentile` is Postgres-only and the package also runs on SQLite.
        """
        since = timezone.now() - timedelta(days=self.ARRIVAL_DAYS)
        rows = ChangeRequestField.objects.filter(
            status__in=self.CLOSED_STATUSES + self.WITHDRAWN_STATUSES,
            updated__gte=since,
        ).values_list("status", "created", "updated")

        waits = sorted(
            (updated - created).total_seconds() for status, created, updated in rows if status in self.CLOSED_STATUSES
        )
        withdrawn = sum(1 for status, _, _ in rows if status in self.WITHDRAWN_STATUSES)
        intake = sum(self._arrivals_by_day.values())
        return {
            "closed": len(waits),
            "median": self._spell_wait(median(waits)) if waits else None,
            "withdrawn": withdrawn,
            "withdrawn_share": round(100 * withdrawn / intake) if intake else None,
        }

    @staticmethod
    def _share_note(count: int, total: int) -> str | None:
        return f"{round(100 * count / total)}% of queue" if total else None

    @staticmethod
    def _spell_wait(seconds: float) -> str:
        """Wait in the largest unit that still shows a digit.

        Days alone would render every sub-day wait as `0.0d`.
        """
        if seconds < MINUTE:
            return "<1m"
        if seconds < HOUR:
            return f"{round(seconds / MINUTE)}m"
        if seconds < DAY:
            return f"{round(seconds / HOUR)}h"
        return f"{seconds / DAY:.1f}d"

    def arrivals(self) -> dict[str, Any]:
        """Requests created per day over the trailing window, as column heights.

        Counts every request, not only pending ones: the chart is about inflow, and a
        request that was already decided still arrived. Heights are shares of the busiest
        day, so the axis has to name that peak for the scale to mean anything.
        """
        counts = self._arrivals_by_day
        peak = max(counts.values(), default=0)
        days = self._window_days()
        bars = [
            {
                "date": day,
                "count": counts.get(day, 0),
                "height": round(100 * counts.get(day, 0) / peak, 1) if peak else 0.0,
                "is_peak": bool(peak) and counts.get(day, 0) == peak,
            }
            for day in days
        ]
        return {
            "bars": bars,
            "peak": peak,
            "days": self.ARRIVAL_DAYS,
            "starts": days[0],
            "ends": days[-1],
            "total": sum(counts.values()),
        }

    def by_assignee(self) -> list[dict[str, Any]]:
        """Pending requests per reviewer, `Unclaimed` pinned first and the tail folded into one row.

        Unclaimed leads however small it is: it is the only row nobody is already working.
        """
        counts = self._grouped("assignee_id")
        unclaimed = counts.pop(None, 0)
        top, rest = self._ranked(counts)
        reviewers = get_user_model().objects.in_bulk([pk for pk, _ in top])

        rows = [self._row(str(reviewers[pk]), total, self.query(assignee__id__exact=pk)) for pk, total in top]
        if rest:
            rows.append(self._row(self.REST_REVIEWERS_LABEL, rest, ""))
        if unclaimed:
            unclaimed_row = self._row(self.UNCLAIMED_LABEL, unclaimed, self.query(assignee__isnull=True))
            rows.insert(0, {**unclaimed_row, "is_unclaimed": True})
        return self._scaled(rows)

    def by_target_model(self) -> list[dict[str, Any]]:
        """Pending requests per target model, the tail folded into one row."""
        top, rest = self._ranked(self._grouped("content_type_id"))
        content_types = ContentType.objects.in_bulk([pk for pk, _ in top if pk is not None])

        rows = [self._target_row(pk, total, content_types) for pk, total in top]
        if rest:
            rows.append(self._row(self.REST_MODELS_LABEL, rest, ""))
        return self._scaled(rows)

    def by_age(self) -> list[dict[str, Any]]:
        """Age buckets, youngest first, each carrying its step on the ordinal ramp.

        The row carries the step number, not a colour: picking the hex is the stylesheet's
        job, and the two themes step the ramp differently.
        """
        windows = self._age_windows(timezone.now())
        counts = self.pending().aggregate(
            **{f"bucket_{index}": Count("pk", filter=window) for index, (_, window, _) in enumerate(windows)},
        )
        rows = [
            {
                **self._row(label, counts[f"bucket_{index}"], query),
                "is_oldest": index == len(windows) - 1,
                "ramp": index + 1,
            }
            for index, (label, _, query) in enumerate(windows)
        ]
        return self._scaled(rows)

    @staticmethod
    def pending() -> QuerySet[ChangeRequestField]:
        return ChangeRequestField.objects.filter(status=ApprovalStatusChoices.PENDING)

    @staticmethod
    def query(**lookups: Any) -> str:
        return urlencode({"status__exact": ApprovalStatusChoices.PENDING, **lookups})

    def attention_after(self) -> int:
        """Days after which a request is called out: the widest edge the age buckets draw."""
        return max((days for _, days in self.AGE_BUCKETS if days is not None), default=0)

    def _attention_row(self, change_request: ChangeRequestField) -> dict[str, Any]:
        assignee = change_request.assignee
        return {
            "pk": change_request.pk,
            "label": str(change_request),
            "model": change_request.content_type.name if change_request.content_type else self.UNKNOWN_MODEL_LABEL,
            "days": (timezone.now() - change_request.created).days,
            "assignee": str(assignee) if assignee else self.UNCLAIMED_LABEL,
            "is_unclaimed": assignee is None,
            "url": reverse("admin:django_approve_changerequestfield_change", args=[change_request.pk]),
        }

    def _window_days(self) -> list[date]:
        today = timezone.localdate()
        return [today - timedelta(days=offset) for offset in reversed(range(self.ARRIVAL_DAYS))]

    @cached_property
    def _arrivals_by_day(self) -> dict[date, int]:
        """Arrivals per day over the window; cached, three blocks read the same numbers.

        The SQL bound is a moment `ARRIVAL_DAYS` back, which reaches a part-day further
        than the calendar window; those rows are dropped here so the intake total and the
        peak never count a day the chart has no column for.
        """
        window = set(self._window_days())
        since = timezone.now() - timedelta(days=self.ARRIVAL_DAYS)
        rows = (
            ChangeRequestField.objects.filter(created__gte=since)
            .order_by()
            .annotate(day=TruncDate("created"))
            .values("day")
            .annotate(total=Count("pk"))
        )
        return {row["day"]: row["total"] for row in rows if row["day"] in window}

    def _grouped(self, field: str) -> dict[Any, int]:
        rows = self.pending().order_by().values(field).annotate(total=Count("pk"))
        return {row[field]: row["total"] for row in rows}

    def _ranked(self, counts: dict[Any, int]) -> tuple[list[tuple[Any, int]], int]:
        """Order groups by size and fold everything past `TOP_ROWS` into a single number.

        Returns:
            The leading groups as `(key, count)` pairs, and the total of the folded tail.
        """
        ordered = sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))
        return ordered[: self.TOP_ROWS], sum(total for _, total in ordered[self.TOP_ROWS :])

    def _target_row(
        self,
        content_type_id: int | None,
        count: int,
        content_types: dict[int, ContentType],
    ) -> dict[str, Any]:
        content_type = content_types.get(content_type_id)  # pyrefly: ignore [bad-argument-type]
        if content_type is None:
            return self._row(self.UNKNOWN_MODEL_LABEL, count, "")
        return self._row(content_type.name, count, self.query(target_model=content_type_id))

    def _age_windows(self, now: datetime) -> list[tuple[str, Q, str]]:
        """Turn `AGE_BUCKETS` into half-open `created` windows, youngest first.

        Returns:
            One `(label, filter, querystring)` triple per bucket; the first bucket has no
            lower edge in time and the last one no upper edge.
        """
        windows = []
        previous: int | None = None
        for label, days in self.AGE_BUCKETS:
            since = now - timedelta(days=days) if days is not None else None
            until = now - timedelta(days=previous) if previous is not None else None
            windows.append((label, self._window_filter(since, until), self._window_query(since, until)))
            previous = days
        return windows

    @staticmethod
    def _window_filter(since: datetime | None, until: datetime | None) -> Q:
        edges = Q()
        if since is not None:
            edges &= Q(created__gte=since)
        if until is not None:
            edges &= Q(created__lt=until)
        return edges

    @classmethod
    def _window_query(cls, since: datetime | None, until: datetime | None) -> str:
        edges = {}
        if since is not None:
            edges["created__gte"] = str(since)
        if until is not None:
            edges["created__lt"] = str(until)
        return cls.query(**edges)

    @staticmethod
    def _row(label: str, count: int, query: str) -> dict[str, Any]:
        return {"label": label, "count": count, "query": query, "share": 0.0}

    @staticmethod
    def _scaled(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Size every bar against the largest row of its own table, not the queue total."""
        largest = max((row["count"] for row in rows), default=0)
        for row in rows:
            row["share"] = round(100 * row["count"] / largest, 1) if largest else 0.0
        return rows

from datetime import datetime, timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q, QuerySet
from django.utils import timezone
from django.utils.http import urlencode

from django_approve.cons import ApprovalStatusChoices
from django_approve.models import ChangeRequestField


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
    TOTAL_LABEL = "In the queue"
    MINE_LABEL = "Mine"
    UNCLAIMED_LABEL = "Unclaimed"
    REST_REVIEWERS_LABEL = "Everyone else"
    REST_MODELS_LABEL = "Other models"
    UNKNOWN_MODEL_LABEL = "unknown model"

    def __init__(self, user: AbstractBaseUser) -> None:
        self.user = user

    def counters(self) -> dict[str, int]:
        return self.pending().aggregate(
            total=Count("pk"),
            mine=Count("pk", filter=Q(assignee_id=self.user.pk)),
            unclaimed=Count("pk", filter=Q(assignee__isnull=True)),
        )

    def tiles(self) -> list[dict[str, Any]]:
        """The three headline numbers, each linking at the changelist slice it counts."""
        counters = self.counters()
        return [
            self._row(self.TOTAL_LABEL, counters["total"], self.query()),
            self._row(self.MINE_LABEL, counters["mine"], self.query(assignee__id__exact=self.user.pk)),
            self._row(self.UNCLAIMED_LABEL, counters["unclaimed"], self.query(assignee__isnull=True)),
        ]

    def by_assignee(self) -> list[dict[str, Any]]:
        counts = self._grouped("assignee_id")
        unclaimed = counts.pop(None, 0)
        top, rest = self._ranked(counts)
        reviewers = get_user_model().objects.in_bulk([pk for pk, _ in top])

        rows = [self._row(str(reviewers[pk]), total, self.query(assignee__id__exact=pk)) for pk, total in top]
        if rest:
            rows.append(self._row(self.REST_REVIEWERS_LABEL, rest, ""))
        if unclaimed:
            rows.insert(0, self._row(self.UNCLAIMED_LABEL, unclaimed, self.query(assignee__isnull=True)))
        return self._scaled(rows)

    def by_target_model(self) -> list[dict[str, Any]]:
        top, rest = self._ranked(self._grouped("content_type_id"))
        content_types = ContentType.objects.in_bulk([pk for pk, _ in top if pk is not None])

        rows = [self._target_row(pk, total, content_types) for pk, total in top]
        if rest:
            rows.append(self._row(self.REST_MODELS_LABEL, rest, ""))
        return self._scaled(rows)

    def by_age(self) -> list[dict[str, Any]]:
        windows = self._age_windows(timezone.now())
        counts = self.pending().aggregate(
            **{f"bucket_{index}": Count("pk", filter=window) for index, (_, window, _) in enumerate(windows)},
        )
        rows = [
            {**self._row(label, counts[f"bucket_{index}"], query), "is_oldest": index == len(windows) - 1}
            for index, (label, _, query) in enumerate(windows)
        ]
        return self._scaled(rows)

    @staticmethod
    def pending() -> QuerySet[ChangeRequestField]:
        return ChangeRequestField.objects.filter(status=ApprovalStatusChoices.PENDING)

    @staticmethod
    def query(**lookups: Any) -> str:
        return urlencode({"status__exact": ApprovalStatusChoices.PENDING, **lookups})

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

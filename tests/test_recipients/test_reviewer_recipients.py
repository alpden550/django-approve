import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from django_approve.config import conf
from django_approve.recipients import reviewer_recipients

User = get_user_model()


@pytest.mark.django_db
class TestReviewerRecipients:
    def _group(self):
        return Group.objects.get_or_create(name=conf.GROUP_NAME)[0]

    def test_returns_active_group_members(self):
        member = User.objects.create(username="rev", is_active=True)
        member.groups.add(self._group())
        User.objects.create(username="outsider", is_active=True)

        assert list(reviewer_recipients()) == [member]

    def test_excludes_inactive_members(self):
        inactive = User.objects.create(username="gone", is_active=False)
        inactive.groups.add(self._group())

        assert list(reviewer_recipients()) == []

    def test_exclude_single_user(self):
        group = self._group()
        a = User.objects.create(username="a")
        b = User.objects.create(username="b")
        a.groups.add(group)
        b.groups.add(group)

        assert set(reviewer_recipients(exclude=a)) == {b}

    def test_exclude_iterable(self):
        group = self._group()
        a = User.objects.create(username="a")
        b = User.objects.create(username="b")
        a.groups.add(group)
        b.groups.add(group)

        assert list(reviewer_recipients(exclude=[a, b])) == []

    def test_exclude_none_keeps_everyone(self):
        member = User.objects.create(username="rev")
        member.groups.add(self._group())

        assert list(reviewer_recipients(exclude=None)) == [member]

from collections.abc import Iterable

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.db.models import QuerySet

from django_approve.config import conf


def reviewer_recipients(
    exclude: AbstractBaseUser | Iterable[AbstractBaseUser] | None = None,
) -> QuerySet[AbstractBaseUser]:
    """Active members of the reviewers group (`conf.GROUP_NAME`), channel-agnostic.

    Args:
        exclude: A single user or an iterable of users to drop by pk — e.g. the
            requester, to honour four-eyes. Excluding is the caller's policy.

    Returns:
        A queryset of users, never emails: the caller picks the channel.
    """
    user_model = get_user_model()
    reviewers = user_model.objects.filter(groups__name=conf.GROUP_NAME, is_active=True).distinct()
    if exclude is None:
        return reviewers
    users = [exclude] if isinstance(exclude, AbstractBaseUser) else list(exclude)
    return reviewers.exclude(pk__in=[user.pk for user in users])

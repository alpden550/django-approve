from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q, QuerySet
from django.db.models.fields.related import RelatedField
from django.http import HttpRequest

from django_approve.config import conf
from django_approve.models import ChangeRequestField


def reviewer_candidates() -> QuerySet[AbstractBaseUser]:
    user_model = get_user_model()
    return user_model.objects.filter(
        Q(is_staff=True) | Q(groups__name=conf.GROUP_NAME),
        is_active=True,
    ).distinct()


class TargetModelFilter(admin.SimpleListFilter):
    title = "target model"
    parameter_name = "target_model"

    # pyrefly: ignore [bad-override]
    def lookups(self, request, model_admin):
        ct_ids = ChangeRequestField.objects.values_list("content_type", flat=True).distinct()
        return [(ct.pk, ct.name) for ct in ContentType.objects.filter(pk__in=ct_ids)]

    def queryset(self, request, queryset):
        value = self.value()
        return queryset.filter(content_type_id=value) if value else queryset


class AssigneeFilter(admin.RelatedFieldListFilter):
    # pyrefly: ignore [bad-override]
    def field_choices(
        self,
        field: RelatedField,
        request: HttpRequest,
        model_admin: admin.ModelAdmin,
    ) -> list[tuple[str, str]]:
        return [(str(user.pk), str(user)) for user in reviewer_candidates()]

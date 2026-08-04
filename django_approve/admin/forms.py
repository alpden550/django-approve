from typing import Any

from django import forms
from django.contrib import admin
from django.contrib.admin.sites import AdminSite
from django.db.models import Model

from django_approve.fields import (
    get_approvable_fields,
    get_row_set_fields,
    prune_tracked_fields,
    resolve_row_set_rel,
)
from django_approve.models import ApprovalConfig


def _inline_models(model: type[Model], admin_site: AdminSite) -> set[type[Model]]:
    model_admin = admin_site._registry.get(model)
    if model_admin is None:
        return set()
    return {inline.model for inline in getattr(model_admin, "inlines", [])}


class ApprovalConfigForm(forms.ModelForm):
    tracked_fields = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = ApprovalConfig
        fields = ("content_type", "is_enabled", "track_create", "track_delete", "tracked_fields")

    def __init__(self, *args: Any, admin_site: AdminSite | None = None, **kwargs: Any) -> None:
        self.admin_site = admin_site or admin.site
        super().__init__(*args, **kwargs)

        tracked_fields = self.fields["tracked_fields"]

        model = self._resolve_model()
        if model is None:
            # pyrefly: ignore [missing-attribute]
            tracked_fields.choices = []
            return

        choices = self._build_choices(model)
        # pyrefly: ignore [missing-attribute]
        tracked_fields.choices = choices
        if self.instance and self.instance.pk:
            valid = {name for name, _ in choices}
            self.initial["tracked_fields"] = [name for name in self.instance.tracked_fields if name in valid]

    def _build_choices(self, model: type[Model]) -> list[tuple[str, str]]:
        """Label row-set candidates by the child model's plural name, others by field name.

        A row-set candidate with no matching inline on this admin site is dropped
        from the choices entirely: nothing on the form would ever collect its rows.
        """
        row_set_names = set(get_row_set_fields(model))
        inline_models = _inline_models(model, self.admin_site)

        choices: list[tuple[str, str]] = []
        for name in get_approvable_fields(model=model):
            if name not in row_set_names:
                choices.append((name, name))
                continue
            rel = resolve_row_set_rel(model, name)
            if rel is None or rel.related_model not in inline_models:
                continue
            choices.append((name, str(rel.related_model._meta.verbose_name_plural)))
        return choices

    def _resolve_model(self) -> type[Model] | None:
        content_type = None

        if self.instance and self.instance.pk:
            content_type = self.instance.content_type
        elif "content_type" in self.data:
            from django.contrib.contenttypes.models import ContentType  # noqa: PLC0415

            try:
                content_type = ContentType.objects.get(pk=self.data["content_type"])
            except (ContentType.DoesNotExist, ValueError):
                return None

        return content_type.model_class() if content_type else None

    def clean_tracked_fields(self) -> list[str]:
        selected = self.cleaned_data.get("tracked_fields", [])

        model = self._resolve_model()
        if model is None:
            return []

        return prune_tracked_fields(model=model, tracked_fields=selected)

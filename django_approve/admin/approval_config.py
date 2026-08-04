from django.contrib import admin

from django_approve.admin.forms import ApprovalConfigForm
from django_approve.models import ApprovalConfig


@admin.register(ApprovalConfig)
class ApprovalConfigAdmin(admin.ModelAdmin):
    form = ApprovalConfigForm
    list_display = ("content_type", "is_enabled", "track_create", "track_delete", "tracked_fields")
    list_filter = ("is_enabled", "track_create", "track_delete")
    list_select_related = ("content_type",)
    readonly_fields = ("content_type",)

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def get_form(self, request, obj=None, change=False, **kwargs):  # noqa: FBT002
        """Bind this admin site onto the form so it can see which inlines the target model has.

        The form needs `admin_site` to narrow row-set choices to child models with a
        registered inline, but Django instantiates the form class itself and passes no
        such kwarg — hence a subclass that defaults it.
        """
        form_class = super().get_form(request, obj, change=change, **kwargs)
        admin_site = self.admin_site

        class BoundApprovalConfigForm(form_class):
            def __init__(self, *args, **inner_kwargs):
                inner_kwargs.setdefault("admin_site", admin_site)
                super().__init__(*args, **inner_kwargs)

        return BoundApprovalConfigForm

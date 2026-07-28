from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.contrib.contenttypes.fields import GenericForeignKey
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices

User = get_user_model()


class ChangeRequestField(models.Model):
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    content_type = models.ForeignKey("contenttypes.ContentType", on_delete=models.SET_NULL, null=True)
    object_id = models.PositiveBigIntegerField(null=True)
    target = GenericForeignKey("content_type", "object_id")
    field_name = models.CharField(max_length=255)
    change_type = models.CharField(max_length=10, choices=ChangeTypeChoices.choices)
    old_value = models.JSONField(null=True)
    new_value = models.JSONField(null=True)
    payload = models.JSONField(null=True, blank=True)
    payload_hash = models.CharField(max_length=64, null=True, blank=True)
    status = models.CharField(
        max_length=10,
        choices=ApprovalStatusChoices.choices,
        default=ApprovalStatusChoices.PENDING,
    )
    requested_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_change_fields",
    )
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_change_fields",
    )
    assignee = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_change_fields",
    )
    decision_note = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = "change request field"
        verbose_name_plural = "change request fields"
        ordering = ("-created",)
        indexes = [  # noqa: RUF012
            models.Index(fields=("updated",), name="dja_changerequest_updated_idx"),
        ]
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=("content_type", "object_id", "field_name"),
                condition=Q(status=ApprovalStatusChoices.PENDING),
                name="uniq_pending_lock_per_object_field",
            ),
            models.UniqueConstraint(
                fields=("content_type", "payload_hash"),
                condition=Q(status=ApprovalStatusChoices.PENDING),
                name="uniq_pending_create_per_payload",
            ),
            models.CheckConstraint(
                name="changerequest_shape_by_change_type",
                condition=(
                    (
                        Q(change_type=ChangeTypeChoices.UPDATE)
                        & Q(payload__isnull=True)
                        & Q(payload_hash__isnull=True)
                        & ~Q(field_name="")
                        & Q(object_id__isnull=False)
                    )
                    | (
                        Q(change_type=ChangeTypeChoices.CREATE)
                        & Q(payload__isnull=False)
                        & Q(payload_hash__isnull=False)
                        & Q(field_name="")
                        & Q(old_value__isnull=True)
                        & Q(new_value__isnull=True)
                    )
                    | (
                        Q(change_type=ChangeTypeChoices.DELETE)
                        & Q(payload__isnull=False)
                        & Q(payload_hash__isnull=True)
                        & Q(field_name="")
                        & Q(old_value__isnull=True)
                        & Q(new_value__isnull=True)
                        & Q(object_id__isnull=False)
                    )
                ),
            ),
        ]

    def __str__(self) -> str:
        model = self.content_type.name if self.content_type else "object"
        if self.change_type == ChangeTypeChoices.CREATE:
            return f"Create {model}"
        if self.change_type == ChangeTypeChoices.DELETE:
            return f"Delete {model}"
        target = self.target or f"deleted {model} #{self.object_id}"
        return f"{target} {self.field_name}"

    @property
    def target_model(self) -> type[models.Model] | None:
        return self.content_type.model_class() if self.content_type else None

    @property
    def is_pending(self) -> bool:
        return self.status == ApprovalStatusChoices.PENDING

    @property
    def status_label(self) -> str:
        return ApprovalStatusChoices(self.status).label

    def can_be_decided_by(self, user: AbstractBaseUser) -> bool:
        """A reviewer may decide an unclaimed request, or one they hold; superuser always may."""
        if self.assignee_id is None:  # pyrefly: ignore [missing-attribute]
            return True
        return self.assignee_id == user.pk or bool(user.is_superuser)  # pyrefly: ignore [missing-attribute]

    def stored_status(self) -> str | None:
        """Status as persisted, ignoring what a bound form already wrote onto the instance."""
        if self.pk is None:
            return None
        return ChangeRequestField.objects.filter(pk=self.pk).values_list("status", flat=True).first()

    def clean(self) -> None:
        super().clean()
        if self.change_type == ChangeTypeChoices.CREATE:
            self._clean_create()
        elif self.change_type == ChangeTypeChoices.UPDATE:
            self._clean_update()
        elif self.change_type == ChangeTypeChoices.DELETE:
            self._clean_delete()

    def _clean_create(self) -> None:
        if not isinstance(self.payload, dict):
            raise ValidationError({"payload": "Create requests require a payload dict."})
        forbidden = (self.field_name, self.old_value, self.new_value)
        if any(value not in (None, "") for value in forbidden):
            msg = "Create requests must not set field_name/old_value/new_value."
            raise ValidationError(msg)

    def _clean_delete(self) -> None:
        if not isinstance(self.payload, dict):
            raise ValidationError({"payload": "Delete requests require a payload dict."})
        if self.payload_hash is not None:
            raise ValidationError({"payload_hash": "Delete requests must not carry a payload_hash."})
        if self.object_id is None:
            raise ValidationError({"object_id": "Delete requests require an object_id."})
        forbidden = (self.field_name, self.old_value, self.new_value)
        if any(value not in (None, "") for value in forbidden):
            msg = "Delete requests must not set field_name/old_value/new_value."
            raise ValidationError(msg)

    def _clean_update(self) -> None:
        if self.payload is not None or self.payload_hash is not None:
            raise ValidationError({"payload": "Update requests must not carry a payload."})
        if not self.field_name:
            raise ValidationError({"field_name": "Update requests require a field_name."})

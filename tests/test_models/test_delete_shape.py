import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ChangeRequestField
from tests.test_models.helpers import ct


@pytest.mark.django_db
class TestChangeRequestDeleteClean:
    def test_valid_delete_row_passes_clean(self):
        cr = ChangeRequestField(
            content_type=ct(),
            object_id=123,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload={"amount": 1},
            payload_hash=None,
        )
        cr.clean()  # shape-only validation

    def test_delete_row_without_payload_is_invalid(self):
        cr = ChangeRequestField(
            content_type=ct(),
            object_id=123,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload=None,
        )
        with pytest.raises(ValidationError):
            cr.clean()

    def test_delete_row_with_payload_hash_is_invalid(self):
        cr = ChangeRequestField(
            content_type=ct(),
            object_id=123,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload={"amount": 1},
            payload_hash="hash-1",
        )
        with pytest.raises(ValidationError):
            cr.clean()

    def test_delete_row_without_object_id_is_invalid(self):
        cr = ChangeRequestField(
            content_type=ct(),
            object_id=None,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload={"amount": 1},
        )
        with pytest.raises(ValidationError):
            cr.clean()


@pytest.mark.django_db
class TestChangeRequestDeleteConstraints:
    def test_check_constraint_rejects_delete_without_payload(self):
        bad = ChangeRequestField(
            content_type=ct(),
            object_id=123,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload=None,
            payload_hash=None,
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            bad.save()

    def test_delete_lock_blocks_second_pending_delete_of_same_object(self):
        ChangeRequestField.objects.create(
            content_type=ct(),
            object_id=123,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload={"amount": 1},
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            ChangeRequestField.objects.create(
                content_type=ct(),
                object_id=123,
                field_name="",
                change_type=ChangeTypeChoices.DELETE,
                payload={"amount": 2},
            )

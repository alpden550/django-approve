import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile

from django_approve.cons import ChangeTypeChoices
from django_approve.files import discard_staged_files
from django_approve.models import ChangeRequestField
from tests.models import Sample


@pytest.mark.django_db
class TestDiscardStagedFiles:
    def _field(self):
        return Sample._meta.get_field("attachment")

    def _cr(self, **kwargs):
        return ChangeRequestField(content_type=ContentType.objects.get_for_model(Sample), **kwargs)

    def test_update_deletes_new_value_file_but_keeps_old(self):
        field = self._field()
        old = field.storage.save("files/old.txt", ContentFile(b"old"))
        new = field.storage.save("files/new.txt", ContentFile(b"new"))
        cr = self._cr(
            object_id=1,
            field_name="attachment",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=old,
            new_value=new,
        )

        discard_staged_files(cr)

        assert not field.storage.exists(new)
        assert field.storage.exists(old)

    def test_create_deletes_all_payload_files(self):
        field = self._field()
        staged = field.storage.save("files/c.txt", ContentFile(b"c"))
        cr = self._cr(
            field_name="",
            change_type=ChangeTypeChoices.CREATE,
            payload={"attachment": staged, "name": "x", "amount": 3},
        )

        discard_staged_files(cr)

        assert not field.storage.exists(staged)

    def test_delete_is_noop(self):
        field = self._field()
        live = field.storage.save("files/d.txt", ContentFile(b"d"))
        cr = self._cr(
            object_id=1,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            payload={"attachment": live},
        )

        discard_staged_files(cr)

        assert field.storage.exists(live)

    def test_update_with_empty_new_value_does_not_raise(self):
        cr = self._cr(
            object_id=1,
            field_name="attachment",
            change_type=ChangeTypeChoices.UPDATE,
            old_value="files/old.txt",
            new_value="",
        )

        discard_staged_files(cr)

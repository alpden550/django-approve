from io import BytesIO

import pytest
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer
from PIL import Image

from django_approve.cons import ChangeTypeChoices
from django_approve.files import discard_staged_files, stage_file_value
from django_approve.models import ChangeRequestField
from tests.models import Photo, Sample


def _png_upload(name="a.png"):
    buf = BytesIO()
    Image.new("RGB", (2, 2), "red").save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@pytest.mark.django_db
class TestStageFileValue:
    def _field(self):
        return Sample._meta.get_field("attachment")

    def test_stages_uploaded_file_and_returns_stored_name(self):
        field = self._field()
        sample = Sample(name="n", amount=1, owner=mixer.blend(User))
        upload = SimpleUploadedFile("doc.txt", b"hello")

        name = stage_file_value(field, sample, upload)

        assert name.startswith("files/")
        assert name.endswith(".txt")
        assert field.storage.exists(name)
        with field.storage.open(name) as fh:
            assert fh.read() == b"hello"

    def test_returns_name_for_committed_fieldfile_without_resaving(self):
        field = self._field()
        sample = mixer.blend(Sample)
        committed = sample.attachment

        name = stage_file_value(field, sample, committed)

        assert name == committed.name

    @pytest.mark.parametrize("value", [None, "", False])
    def test_empty_value_returns_empty_string(self, value):
        field = self._field()
        sample = Sample(name="n", amount=1)

        assert stage_file_value(field, sample, value) == ""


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


@pytest.mark.django_db
class TestImageFieldStaging:
    def test_stage_image_field_upload_returns_stored_name(self):
        field = Photo._meta.get_field("image")
        photo = Photo(caption="c")

        name = stage_file_value(field, photo, _png_upload())

        assert name.startswith("images/")
        assert name.endswith(".png")
        assert field.storage.exists(name)

    def test_serialize_object_stages_image_field(self):
        from django_approve.serializers import serialize_object

        photo = Photo(caption="c")
        photo.image = _png_upload()

        payload = serialize_object(Photo, photo)

        field = Photo._meta.get_field("image")
        assert payload["image"].endswith(".png")
        assert field.storage.exists(payload["image"])

from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from django_approve.files import stage_file_value
from tests.models import Photo


def _png_upload(name="a.png"):
    buf = BytesIO()
    Image.new("RGB", (2, 2), "red").save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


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

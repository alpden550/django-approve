import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer

from django_approve.files import stage_file_value
from tests.models import Sample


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

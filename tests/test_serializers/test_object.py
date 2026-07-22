import pytest
from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer

from tests.models import Sample


@pytest.mark.django_db
class TestObjectSerializers:
    def test_serialize_object_snapshots_candidate_fields(self):
        owner = mixer.blend(User)
        sample = mixer.blend(Sample, name="n", amount=7, owner=owner, event_date=None, price=None)

        from django_approve.serializers import serialize_object

        payload = serialize_object(Sample, sample)

        assert payload["name"] == "n"
        assert payload["amount"] == 7
        assert payload["owner"] == owner.pk
        assert payload["attachment"] == sample.attachment.name  # FileField as storage name
        assert payload["tags"] == []  # M2M included as pk list
        assert "id" not in payload  # pk excluded

    def test_serialize_object_stages_uploaded_file(self):
        owner = mixer.blend(User)
        sample = Sample(name="n", amount=1, owner=owner)
        sample.attachment = SimpleUploadedFile("doc.txt", b"hi")

        from django_approve.serializers import serialize_object

        payload = serialize_object(Sample, sample)

        field = Sample._meta.get_field("attachment")
        assert payload["attachment"].endswith(".txt")
        assert field.storage.exists(payload["attachment"])

    def test_serialize_object_snapshots_m2m_from_instance_sorted(self):
        owner = mixer.blend(User)
        sample = mixer.blend(Sample, owner=owner)
        group_b = mixer.blend(Group)
        group_a = mixer.blend(Group)
        sample.tags.set([group_b, group_a])

        from django_approve.serializers import serialize_object

        payload = serialize_object(Sample, sample)

        assert payload["tags"] == sorted([group_a.pk, group_b.pk])

    def test_serialize_object_uses_m2m_values_override_for_unsaved_instance(self):
        owner = mixer.blend(User)
        group_b = mixer.blend(Group)
        group_a = mixer.blend(Group)
        sample = Sample(name="n", amount=1, owner=owner)

        from django_approve.serializers import serialize_object

        payload = serialize_object(Sample, sample, m2m_values={"tags": [group_b, group_a]})

        assert payload["tags"] == sorted([group_a.pk, group_b.pk])

    def test_serialize_object_defaults_m2m_to_empty_for_unsaved_instance_without_override(self):
        owner = mixer.blend(User)
        sample = Sample(name="n", amount=1, owner=owner)

        from django_approve.serializers import serialize_object

        payload = serialize_object(Sample, sample)

        assert payload["tags"] == []

    def test_deserialize_object_round_trip(self):
        owner = mixer.blend(User)
        sample = mixer.blend(Sample, name="n", amount=7, owner=owner, event_date=None, price=None)

        from django_approve.serializers import deserialize_object, serialize_object

        payload = serialize_object(Sample, sample)
        kwargs = deserialize_object(Sample, payload)

        assert kwargs["name"] == "n"
        assert kwargs["amount"] == 7
        assert kwargs["owner"] == owner

    def test_deserialize_object_excludes_m2m(self):
        from django_approve.serializers import deserialize_object

        kwargs = deserialize_object(Sample, {"name": "n", "tags": [1, 2]})

        assert "tags" not in kwargs

    def test_deserialize_object_raises_when_fk_missing(self):
        from django_approve.serializers import deserialize_object

        with pytest.raises(User.DoesNotExist):
            deserialize_object(Sample, {"owner": 99999999})

    def test_compute_payload_hash_is_key_order_independent(self):
        from django_approve.serializers import compute_payload_hash

        assert compute_payload_hash({"a": 1, "b": 2}) == compute_payload_hash({"b": 2, "a": 1})

    def test_compute_payload_hash_differs_on_value_change(self):
        from django_approve.serializers import compute_payload_hash

        assert compute_payload_hash({"a": 1}) != compute_payload_hash({"a": 2})

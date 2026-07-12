import datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from hypothesis import given
from hypothesis import strategies as st
from mixer.backend.django import mixer

from django_approve.serializers import deserialize_value, serialize_value
from tests.models import Sample


@given(value=st.dates(min_value=datetime.date(1900, 1, 1), max_value=datetime.date(2100, 1, 1)))
def test_date_field_roundtrip(value):
    serialized = serialize_value(Sample, "event_date", value)
    assert deserialize_value(Sample, "event_date", serialized) == value


@given(
    value=st.decimals(
        min_value=Decimal("-99999999.99"),
        max_value=Decimal("99999999.99"),
        places=2,
        allow_nan=False,
        allow_infinity=False,
    ),
)
def test_decimal_field_roundtrip(value):
    serialized = serialize_value(Sample, "price", value)
    assert deserialize_value(Sample, "price", serialized) == value


def test_none_roundtrip():
    assert serialize_value(Sample, "event_date", None) is None
    assert deserialize_value(Sample, "event_date", None) is None


def test_fk_serializes_to_pk(db):
    owner = mixer.blend(User)
    sample = mixer.blend(Sample, owner=owner)

    assert serialize_value(Sample, "owner", sample.owner) == owner.pk


def test_fk_deserializes_to_instance(db):
    owner = mixer.blend(User)

    resolved = deserialize_value(Sample, "owner", owner.pk)

    assert resolved == owner


def test_fk_deserialize_raises_when_target_deleted(db):
    owner = mixer.blend(User)
    owner_pk = owner.pk
    owner.delete()

    with pytest.raises(User.DoesNotExist):
        deserialize_value(Sample, "owner", owner_pk)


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


@pytest.mark.django_db
class TestM2mSerializers:
    def test_serialize_m2m_value_sorts_instances(self):
        from django_approve.serializers import serialize_m2m_value

        group_b = mixer.blend(Group)
        group_a = mixer.blend(Group)

        assert serialize_m2m_value([group_b, group_a]) == sorted([group_a.pk, group_b.pk])

    def test_serialize_m2m_value_accepts_raw_pks(self):
        from django_approve.serializers import serialize_m2m_value

        assert serialize_m2m_value([3, 1, 2]) == [1, 2, 3]

    def test_deserialize_m2m_returns_instances(self):
        from django_approve.serializers import deserialize_m2m

        group_a = mixer.blend(Group)
        group_b = mixer.blend(Group)

        result = deserialize_m2m(Sample, {"tags": [group_a.pk, group_b.pk]})

        assert set(result["tags"]) == {group_a, group_b}

    def test_deserialize_m2m_skips_fields_absent_from_payload(self):
        from django_approve.serializers import deserialize_m2m

        assert deserialize_m2m(Sample, {"name": "n"}) == {}

    def test_deserialize_m2m_raises_when_related_object_missing(self):
        from django_approve.serializers import deserialize_m2m

        group = mixer.blend(Group)
        missing_pk = group.pk + 1000

        with pytest.raises(Group.DoesNotExist):
            deserialize_m2m(Sample, {"tags": [group.pk, missing_pk]})


@pytest.mark.django_db
class TestResolveDisplayValue:
    def test_scalar_field_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "amount", 7) == 7

    def test_unknown_field_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "nonexistent", "x") == "x"

    def test_none_model_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(None, "owner", 5) == 5

    def test_fk_resolves_to_str(self):
        from django_approve.serializers import resolve_display_value

        owner = mixer.blend(User, username="alice")

        assert resolve_display_value(Sample, "owner", owner.pk) == str(owner)

    def test_fk_none_returns_none(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "owner", None) is None

    def test_fk_missing_target_returns_deleted_marker(self):
        from django_approve.serializers import resolve_display_value

        owner = mixer.blend(User)
        owner_pk = owner.pk
        owner.delete()

        assert resolve_display_value(Sample, "owner", owner_pk) == f"id={owner_pk} (deleted)"

    def test_m2m_resolves_to_joined_labels_in_order(self):
        from django_approve.serializers import resolve_display_value

        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")

        result = resolve_display_value(Sample, "tags", [group_a.pk, group_b.pk])

        assert result == "alpha, beta"

    def test_m2m_empty_list_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "tags", []) == []

    def test_m2m_missing_target_uses_deleted_marker(self):
        from django_approve.serializers import resolve_display_value

        group = mixer.blend(Group, name="alpha")
        missing_pk = group.pk + 1000

        result = resolve_display_value(Sample, "tags", [group.pk, missing_pk])

        assert result == f"alpha, id={missing_pk} (deleted)"

    def test_m2m_field_with_scalar_raw_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "tags", 5) == 5

    def test_fk_field_with_list_raw_returns_raw_unchanged(self):
        from django_approve.serializers import resolve_display_value

        assert resolve_display_value(Sample, "owner", [1, 2]) == [1, 2]

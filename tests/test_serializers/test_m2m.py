import pytest
from django.contrib.auth.models import Group
from mixer.backend.django import mixer

from tests.models import Sample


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

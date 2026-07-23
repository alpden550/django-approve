import pytest
from django.contrib.admin.sites import AdminSite
from django.forms import modelform_factory
from mixer.backend.django import mixer

from tests.helpers import SampleAdmin, request_as
from tests.models import Sample


@pytest.mark.django_db
class TestConstructChangeMessage:
    def _form(self, sample, **data):
        form_class = modelform_factory(Sample, fields=["name", "amount"])
        form = form_class(data={"name": sample.name, "amount": sample.amount, **data}, instance=sample)
        assert form.is_valid(), form.errors
        return form

    def test_add_defaults_to_false(self):
        """`django.contrib.auth` calls it without `add` (e.g. the change-password view)."""
        admin_obj = SampleAdmin(Sample, AdminSite())
        sample = mixer.blend(Sample, name="a", amount=1)
        form = self._form(sample, amount=2)

        message = admin_obj.construct_change_message(request_as(mixer.blend("auth.User")), form, None)

        assert message == [{"changed": {"fields": ["Amount"]}}]

    def test_diverted_fields_are_hidden(self):
        admin_obj = SampleAdmin(Sample, AdminSite())
        sample = mixer.blend(Sample, name="a", amount=1)
        form = self._form(sample, name="b", amount=2)
        request = request_as(mixer.blend("auth.User"))
        request._diverted_field_names = {"amount"}

        message = admin_obj.construct_change_message(request, form, None)

        assert message == [{"changed": {"fields": ["Name"]}}]

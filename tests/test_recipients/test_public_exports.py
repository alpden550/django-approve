import importlib

import pytest

import django_approve
from django_approve import _LAZY_EXPORTS

EAGER_EXPORTS = ("register",)


class TestPublicExports:
    def test_helpers_are_exposed(self):
        assert callable(django_approve.reviewer_recipients)
        assert callable(django_approve.describe_change)
        assert callable(django_approve.resolve_display_value)

    def test_unknown_attribute_raises(self):
        with pytest.raises(AttributeError, match="django_approve"):
            django_approve.nope  # noqa: B018

    @pytest.mark.parametrize("name", django_approve.__all__)
    def test_every_declared_export_resolves(self, name):
        assert getattr(django_approve, name) is not None

    @pytest.mark.parametrize(("name", "module_path"), sorted(_LAZY_EXPORTS.items()))
    def test_lazy_export_is_the_real_object(self, name, module_path):
        assert getattr(django_approve, name) is getattr(importlib.import_module(module_path), name)

    def test_all_matches_the_lazy_map(self):
        assert sorted(django_approve.__all__) == sorted([*_LAZY_EXPORTS, *EAGER_EXPORTS])

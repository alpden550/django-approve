import pytest

import django_approve


class TestPublicExports:
    def test_helpers_are_exposed(self):
        assert callable(django_approve.reviewer_recipients)
        assert callable(django_approve.describe_change)
        assert callable(django_approve.resolve_display_value)

    def test_unknown_attribute_raises(self):
        with pytest.raises(AttributeError):
            django_approve.nope  # noqa: B018

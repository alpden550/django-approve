from django.contrib.contenttypes.models import ContentType

from tests.models import Sample


def ct():
    return ContentType.objects.get_for_model(Sample)

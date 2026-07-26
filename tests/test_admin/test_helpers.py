from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ChangeRequestField
from django_approve.serializers import compute_payload_hash
from tests.helpers import NEW_AMOUNT, OLD_AMOUNT, S
from tests.models import Sample


def reviewer(**kwargs):
    """Staff user carrying the `view` permission the dashboard checks."""
    user = mixer.blend("auth.User", is_staff=True, is_active=True, **kwargs)
    user.user_permissions.add(
        Permission.objects.get(
            content_type=ContentType.objects.get_for_model(ChangeRequestField),
            codename="view_changerequestfield",
        ),
    )
    return user


def media_files():
    field = Sample._meta.get_field("attachment")
    try:
        return set(field.storage.listdir("files/")[1])
    except FileNotFoundError:
        return set()


def _amount_request(sample, requester, old_value, new_value):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(Sample),
        object_id=sample.pk,
        field_name="amount",
        change_type=ChangeTypeChoices.UPDATE,
        old_value=old_value,
        new_value=new_value,
        status=S.PENDING,
        requested_by=requester,
    )


def request_by(requester):
    return _amount_request(mixer.blend(Sample), requester, 1, 2)


def applicable_request_by(requester):
    """Update request whose `old_value` still matches the target, so `apply_change` won't raise `ConflictError`."""
    return _amount_request(mixer.blend(Sample, amount=OLD_AMOUNT), requester, OLD_AMOUNT, NEW_AMOUNT)


def claimed_by(assignee, requester=None):
    change_request = request_by(requester or mixer.blend("auth.User"))
    change_request.assignee = assignee
    change_request.save(update_fields=["assignee"])
    return change_request


def backdate(change_request, moment):
    ChangeRequestField.objects.filter(pk=change_request.pk).update(created=moment)
    return change_request


def decided(change_request, status, created, updated):
    """Close a request at a chosen moment; `auto_now` would otherwise overwrite `updated`."""
    ChangeRequestField.objects.filter(pk=change_request.pk).update(
        status=status,
        created=created,
        updated=updated,
    )
    return change_request


def status_choices(change_admin, request, change_request):
    form_class = change_admin.get_form(request, obj=change_request)
    form = form_class(instance=change_request)
    return {value for value, _ in form.fields["status"].choices}


def pending_create(model, payload, requested_by):
    return mixer.blend(
        ChangeRequestField,
        content_type=ContentType.objects.get_for_model(model),
        object_id=None,
        field_name="",
        change_type=ChangeTypeChoices.CREATE,
        old_value=None,
        new_value=None,
        payload=payload,
        payload_hash=compute_payload_hash(payload),
        status=S.PENDING,
        requested_by=requested_by,
    )

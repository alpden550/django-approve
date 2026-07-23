import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve import signals
from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.cons import ApprovalStatusChoices, ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.serializers import compute_payload_hash, serialize_object
from tests.helpers import (
    NEW_AMOUNT,
    OLD_AMOUNT,
    FakeForm,
    SampleAdmin,
    post_request,
    request_as,
)
from tests.models import Sample, Widget


@pytest.mark.django_db
class TestRequestSignals:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture
    def tracked_amount(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["amount"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    @pytest.fixture
    def checker(self):
        return mixer.blend("auth.User")

    @pytest.fixture
    def sink(self):
        events: dict[str, list[ChangeRequestField]] = {"created": [], "approved": [], "rejected": [], "cancelled": []}
        handlers = {
            "created": lambda sender, change_request, **kw: events["created"].append(change_request),
            "approved": lambda sender, change_request, **kw: events["approved"].append(change_request),
            "rejected": lambda sender, change_request, **kw: events["rejected"].append(change_request),
            "cancelled": lambda sender, change_request, **kw: events["cancelled"].append(change_request),
        }
        signals.request_created.connect(handlers["created"], weak=False)
        signals.request_approved.connect(handlers["approved"], weak=False)
        signals.request_rejected.connect(handlers["rejected"], weak=False)
        signals.request_cancelled.connect(handlers["cancelled"], weak=False)
        yield events
        signals.request_created.disconnect(handlers["created"])
        signals.request_approved.disconnect(handlers["approved"])
        signals.request_rejected.disconnect(handlers["rejected"])
        signals.request_cancelled.disconnect(handlers["cancelled"])

    def _pending_update(self, maker):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        return mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="amount",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=OLD_AMOUNT,
            new_value=NEW_AMOUNT,
            status=ApprovalStatusChoices.PENDING,
            requested_by=maker,
        )

    def test_diverting_field_edit_emits_created_once(
        self, sample_admin, tracked_amount, maker, sink, django_capture_on_commit_callbacks
    ):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        form = FakeForm(changed_data=["amount"], cleaned_data={"amount": NEW_AMOUNT})
        sample.amount = NEW_AMOUNT

        with django_capture_on_commit_callbacks(execute=True):
            sample_admin.save_model(request_as(maker), sample, form, change=True)

        assert len(sink["created"]) == 1
        assert sink["created"][0].field_name == "amount"
        assert sink["approved"] == []

    def test_created_holds_until_commit(
        self, sample_admin, tracked_amount, maker, sink, django_capture_on_commit_callbacks
    ):
        sample = mixer.blend(Sample, amount=OLD_AMOUNT)
        form = FakeForm(changed_data=["amount"], cleaned_data={"amount": NEW_AMOUNT})
        sample.amount = NEW_AMOUNT

        with django_capture_on_commit_callbacks(execute=False):
            sample_admin.save_model(request_as(maker), sample, form, change=True)
            assert sink["created"] == []

    def test_approving_update_emits_approved_not_created(
        self, change_admin, maker, checker, sink, django_capture_on_commit_callbacks
    ):
        change_request = self._pending_update(maker)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.approve(
                post_request(checker),
                ChangeRequestField.objects.filter(pk=change_request.pk),
            )

        assert sink["created"] == []
        assert len(sink["approved"]) == 1

    def test_approving_create_emits_approved_not_created(
        self, change_admin, maker, checker, sink, django_capture_on_commit_callbacks
    ):
        payload = serialize_object(Widget, Widget(name="w", quantity=1))
        change_request = ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Widget),
            object_id=None,
            field_name="",
            change_type=ChangeTypeChoices.CREATE,
            payload=payload,
            payload_hash=compute_payload_hash(payload),
            status=ApprovalStatusChoices.PENDING,
            requested_by=maker,
        )

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.approve(
                post_request(checker),
                ChangeRequestField.objects.filter(pk=change_request.pk),
            )

        assert sink["created"] == []
        assert len(sink["approved"]) == 1
        assert Widget.objects.filter(name="w").exists()

    def test_reject_action_emits_rejected(self, change_admin, maker, checker, sink, django_capture_on_commit_callbacks):
        change_request = self._pending_update(maker)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(
                post_request(checker, {"confirm_reject": "1", "decision_note": "no"}),
                ChangeRequestField.objects.filter(pk=change_request.pk),
            )

        assert len(sink["rejected"]) == 1
        change_request.refresh_from_db()
        assert change_request.status == ApprovalStatusChoices.REJECTED

    def test_author_cancel_emits_cancelled(self, change_admin, maker, sink, django_capture_on_commit_callbacks):
        change_request = self._pending_update(maker)
        change_request.status = ApprovalStatusChoices.CANCELLED
        form = FakeForm(changed_data=["status"], cleaned_data={})

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.save_model(post_request(maker), change_request, form, change=True)

        assert len(sink["cancelled"]) == 1
        assert sink["approved"] == []
        assert sink["rejected"] == []

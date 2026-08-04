import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.cons import ApprovalStatusChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from tests.helpers import (
    FakeForm,
    OrderAdmin,
    SampleAdmin,
    bind_change_formset,
    post_request,
    request_as,
)
from tests.models import Order, OrderLine, Sample


@pytest.mark.django_db
class TestFileCleanupOnTerminal:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture(autouse=True)
    def tracked_attachment(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Sample)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        return mixer.blend(
            ApprovalConfig,
            content_type=ContentType.objects.get_for_model(Sample),
            tracked_fields=["attachment"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    @pytest.fixture
    def checker(self):
        return mixer.blend("auth.User")

    def _submit_file_update(self, sample_admin, maker):
        sample = mixer.blend(Sample)
        old_name = sample.attachment.name
        upload = SimpleUploadedFile("new.txt", b"new")
        form = FakeForm(changed_data=["attachment"], cleaned_data={"attachment": upload})
        sample.attachment = upload
        sample_admin.save_model(request_as(maker), sample, form, change=True)
        cr = ChangeRequestField.objects.get(object_id=sample.pk)
        return cr, old_name

    def test_reject_deletes_staged_file_but_keeps_old(
        self, sample_admin, change_admin, maker, checker, django_capture_on_commit_callbacks
    ):
        cr, old_name = self._submit_file_update(sample_admin, maker)
        field = Sample._meta.get_field("attachment")
        assert field.storage.exists(cr.new_value)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(
                post_request(checker, {"confirm_reject": "1", "decision_note": "no"}),
                ChangeRequestField.objects.filter(pk=cr.pk),
            )

        assert not field.storage.exists(cr.new_value)
        assert field.storage.exists(old_name)

    def test_author_cancel_deletes_staged_file_but_keeps_old(
        self, sample_admin, change_admin, maker, django_capture_on_commit_callbacks
    ):
        cr, old_name = self._submit_file_update(sample_admin, maker)
        field = Sample._meta.get_field("attachment")
        cr.status = ApprovalStatusChoices.CANCELLED
        form = FakeForm(changed_data=["status"], cleaned_data={})

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.save_model(post_request(maker), cr, form, change=True)

        assert not field.storage.exists(cr.new_value)
        assert field.storage.exists(old_name)


@pytest.mark.django_db
class TestRowSetFileCleanupOnTerminal:
    @pytest.fixture
    def order_admin(self):
        return OrderAdmin(Order, AdminSite())

    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture(autouse=True)
    def tracked_row_set(self, monkeypatch):
        reg = ApprovalRegistry()
        reg.register(Order)
        monkeypatch.setattr("django_approve.fields.registry", reg)
        monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
        return ApprovalConfig.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            tracked_fields=["orderline"],
            is_enabled=True,
        )

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User", is_staff=True, is_superuser=True)

    @pytest.fixture
    def checker(self):
        return mixer.blend("auth.User")

    def _submit_row_receipt_update(self, order_admin, maker):
        order = mixer.blend(Order, number="A-1")
        line = mixer.blend(OrderLine, order=order, sku="OLD", price="1.00", receipt="")
        request = request_as(maker)
        formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "NEW", "price": "1.00"}],
            initial_count=1,
            row_files=[{"receipt": SimpleUploadedFile("receipt.txt", b"receipt")}],
        )
        assert formset.is_valid(), formset.errors
        form = FakeForm([], {})
        form.instance = order

        order_admin.save_related(request, form, [formset], change=True)

        return ChangeRequestField.objects.get(field_name="orderline")

    def _submit_row_sku_update(self, order_admin, maker, receipt: str):
        order = mixer.blend(Order, number="A-1")
        line = mixer.blend(OrderLine, order=order, sku="OLD", price="1.00", receipt=receipt)
        request = request_as(maker)
        formset = bind_change_formset(
            order_admin,
            request,
            order,
            rows=[{"id": line.pk, "sku": "NEW", "price": "1.00"}],
            initial_count=1,
        )
        assert formset.is_valid(), formset.errors
        form = FakeForm([], {})
        form.instance = order

        order_admin.save_related(request, form, [formset], change=True)

        return ChangeRequestField.objects.get(field_name="orderline")

    def test_reject_deletes_files_staged_in_the_rows(
        self, order_admin, change_admin, maker, checker, django_capture_on_commit_callbacks
    ):
        cr = self._submit_row_receipt_update(order_admin, maker)
        field = OrderLine._meta.get_field("receipt")
        (changed_row,) = cr.new_value["changed"]
        staged = changed_row["receipt"]
        assert field.storage.exists(staged)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(
                post_request(checker, {"confirm_reject": "1", "decision_note": "no"}),
                ChangeRequestField.objects.filter(pk=cr.pk),
            )

        assert not field.storage.exists(staged)

    def test_reject_keeps_the_live_file_of_a_row_edited_elsewhere(
        self, order_admin, change_admin, maker, checker, django_capture_on_commit_callbacks
    ):
        field = OrderLine._meta.get_field("receipt")
        live = field.storage.save("receipts/live.txt", ContentFile(b"live"))
        cr = self._submit_row_sku_update(order_admin, maker, receipt=live)

        with django_capture_on_commit_callbacks(execute=True):
            change_admin.reject(
                post_request(checker, {"confirm_reject": "1", "decision_note": "no"}),
                ChangeRequestField.objects.filter(pk=cr.pk),
            )

        assert field.storage.exists(live)
        assert OrderLine.objects.get(pk=cr.old_value[0]["pk"]).receipt.name == live

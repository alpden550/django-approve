from http import HTTPStatus

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from mixer.backend.django import mixer

from django_approve.cons import ChangeTypeChoices
from django_approve.models import ApprovalConfig, ChangeRequestField
from django_approve.registry import ApprovalRegistry
from django_approve.serializers import compute_payload_hash
from tests.models import Order, OrderLine


@pytest.fixture
def maker(db):
    return mixer.blend("auth.User", is_staff=True, is_superuser=True)


@pytest.fixture
def tracked_order(db, monkeypatch):
    reg = ApprovalRegistry()
    reg.register(Order)
    monkeypatch.setattr("django_approve.fields.registry", reg)
    monkeypatch.setattr("django_approve.admin.mixins.registry", reg)
    return ApprovalConfig.objects.create(
        content_type=ContentType.objects.get_for_model(Order),
        tracked_fields=["number", "orderline"],
        is_enabled=True,
    )


@pytest.mark.django_db
class TestChangeViewWithDivertedRowSet:
    @pytest.fixture
    def order(self):
        return mixer.blend(Order, number="A-1")

    @pytest.fixture
    def line(self, order):
        return mixer.blend(OrderLine, order=order, sku="OLD", price="1.00", receipt="")

    def _post(self, client, order, rows, *, number="A-1", initial_count=1):
        data = {
            "number": number,
            "orderline_set-TOTAL_FORMS": str(len(rows)),
            "orderline_set-INITIAL_FORMS": str(initial_count),
            "orderline_set-MIN_NUM_FORMS": "0",
            "orderline_set-MAX_NUM_FORMS": "1000",
        }
        for index, row in enumerate(rows):
            for name, value in row.items():
                data[f"orderline_set-{index}-{name}"] = value
        return client.post(f"/admin/tests/order/{order.pk}/change/", data=data)

    def test_editing_a_row_redirects_and_files_a_request(self, client, tracked_order, maker, order, line):
        client.force_login(maker)

        response = self._post(client, order, [{"id": line.pk, "sku": "NEW", "price": "1.00", "receipt": ""}])

        assert response.status_code == HTTPStatus.FOUND
        assert OrderLine.objects.get(pk=line.pk).sku == "OLD"
        change_request = ChangeRequestField.objects.get()
        assert change_request.field_name == "orderline"
        assert change_request.change_type == ChangeTypeChoices.UPDATE

    def test_adding_a_row_redirects_and_writes_nothing(self, client, tracked_order, maker, order, line):
        client.force_login(maker)

        response = self._post(
            client,
            order,
            [
                {"id": line.pk, "sku": "OLD", "price": "1.00", "receipt": ""},
                {"id": "", "sku": "NEW-ROW", "price": "2.00", "receipt": ""},
            ],
        )

        assert response.status_code == HTTPStatus.FOUND
        assert OrderLine.objects.count() == 1

    def test_deleting_a_row_redirects_and_writes_nothing(self, client, tracked_order, maker, order, line):
        client.force_login(maker)

        response = self._post(
            client,
            order,
            [{"id": line.pk, "sku": "OLD", "price": "1.00", "receipt": "", "DELETE": "on"}],
        )

        assert response.status_code == HTTPStatus.FOUND
        assert OrderLine.objects.filter(pk=line.pk).exists()

    def test_a_row_only_edit_is_not_logged_as_an_object_change(self, client, tracked_order, maker, order, line):
        client.force_login(maker)

        self._post(client, order, [{"id": line.pk, "sku": "NEW", "price": "1.00", "receipt": ""}])

        assert not LogEntry.objects.exists()

    def test_an_untracked_row_set_is_still_saved_and_logged(self, client, tracked_order, maker, order, line):
        tracked_order.tracked_fields = ["number"]
        tracked_order.save()
        client.force_login(maker)

        response = self._post(client, order, [{"id": line.pk, "sku": "NEW", "price": "1.00", "receipt": ""}])

        assert response.status_code == HTTPStatus.FOUND
        assert OrderLine.objects.get(pk=line.pk).sku == "NEW"
        assert LogEntry.objects.get().change_message


@pytest.mark.django_db
class TestRowSetRequestPageRendersRows:
    def test_a_removed_row_is_rendered_by_content(self, client, tracked_order, maker):
        client.force_login(maker)
        order = mixer.blend(Order, number="A-1")
        line = mixer.blend(OrderLine, order=order, sku="GONE", price="2.00", receipt="")
        change_request = ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            field_name="orderline",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[{"sku": "GONE", "price": "2.00", "receipt": "", "pk": line.pk}],
            new_value={"added": [], "changed": [], "removed": [line.pk]},
            requested_by=maker,
        )

        response = client.get(f"/admin/django_approve/changerequestfield/{change_request.pk}/change/")
        body = response.content.decode()

        assert response.status_code == HTTPStatus.OK
        assert "GONE" in body
        assert "&#x27;sku&#x27;" not in body


@pytest.mark.django_db
class TestTargetBannerRendersRows:
    def test_the_banner_names_the_action_instead_of_dumping_json(self, client, tracked_order, maker):
        client.force_login(maker)
        order = mixer.blend(Order, number="A-1")
        line = mixer.blend(OrderLine, order=order, sku="GONE", price="2.00", receipt="")
        ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            field_name="orderline",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[{"sku": "GONE", "price": "2.00", "receipt": "", "pk": line.pk}],
            new_value={"added": [], "changed": [], "removed": [line.pk]},
            requested_by=maker,
        )

        response = client.get(f"/admin/tests/order/{order.pk}/change/")
        body = response.content.decode()

        assert response.status_code == HTTPStatus.OK
        assert "removed" in body
        assert "GONE" in body
        assert "&#x27;sku&#x27;" not in body

    def test_a_plain_field_still_renders_the_old_to_new_pair(self, client, tracked_order, maker):
        client.force_login(maker)
        order = mixer.blend(Order, number="A-1")
        ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            field_name="number",
            change_type=ChangeTypeChoices.UPDATE,
            old_value="A-1",
            new_value="A-2",
            requested_by=maker,
        )

        body = client.get(f"/admin/tests/order/{order.pk}/change/").content.decode()

        assert "A-2" in body


@pytest.mark.django_db
class TestCreateRequestPageRendersRows:
    def test_payload_rows_are_listed_instead_of_a_count(self, client, tracked_order, maker):
        client.force_login(maker)
        payload = {"number": "A-1", "orderline": [{"sku": "SKU-1", "price": "10.00"}]}
        change_request = ChangeRequestField.objects.create(
            content_type=ContentType.objects.get_for_model(Order),
            object_id=None,
            field_name="",
            change_type=ChangeTypeChoices.CREATE,
            payload=payload,
            payload_hash=compute_payload_hash(payload),
            requested_by=maker,
        )

        response = client.get(f"/admin/django_approve/changerequestfield/{change_request.pk}/change/")
        body = response.content.decode()

        assert response.status_code == HTTPStatus.OK
        assert "SKU-1" in body
        assert "1 order line" not in body

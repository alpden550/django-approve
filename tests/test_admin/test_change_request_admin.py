import pytest
from django.contrib import admin
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from mixer.backend.django import mixer

from django_approve.admin.change_request import ChangeRequestFieldAdmin
from django_approve.admin.filters import AssigneeFilter
from django_approve.cons import ChangeTypeChoices
from django_approve.models import ChangeRequestField
from django_approve.serializers import serialize_object
from tests.helpers import FakeForm, S, SampleAdmin, request_as
from tests.models import Order, OrderLine, Sample, Widget
from tests.test_admin.test_helpers import pending_create, request_by, status_choices


class TestChangeRequestFieldAdminFilters:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_created_is_filterable_by_date(self, change_admin):
        assert ("created", admin.DateFieldListFilter) in change_admin.list_filter

    def test_assignee_is_filterable(self, change_admin):
        assert ("assignee", AssigneeFilter) in change_admin.list_filter

    @pytest.mark.parametrize("lookup", ["assignee__id__exact", "assignee__isnull"])
    def test_changelist_allows_the_assignee_lookups(self, change_admin, lookup):
        assert change_admin.lookup_allowed(lookup, "1", request_as(None))

    def test_configuration_passes_admin_checks(self, change_admin):
        assert change_admin.check() == []


@pytest.mark.django_db
class TestAssigneeFilterChoices:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @staticmethod
    def _offered(change_admin) -> list[str]:
        field = ChangeRequestField._meta.get_field("assignee")
        list_filter = AssigneeFilter(
            field,
            request_as(None),
            {},
            ChangeRequestField,
            change_admin,
            "assignee",
        )
        return [str(label) for _, label in list_filter.lookup_choices]

    @staticmethod
    def _in_group(name="Approvals", *, is_active=True):
        user = mixer.blend("auth.User", is_staff=False, is_active=is_active)
        user.groups.add(Group.objects.get_or_create(name=name)[0])
        return user

    def test_staff_user_is_offered(self, change_admin):
        user = mixer.blend("auth.User", is_staff=True, is_active=True)
        assert str(user) in self._offered(change_admin)

    def test_group_member_is_offered(self, change_admin):
        user = self._in_group()
        assert str(user) in self._offered(change_admin)

    def test_plain_user_is_not_offered(self, change_admin):
        user = mixer.blend("auth.User", is_staff=False, is_active=True)
        assert str(user) not in self._offered(change_admin)

    def test_inactive_reviewer_is_not_offered(self, change_admin):
        user = self._in_group(is_active=False)
        assert str(user) not in self._offered(change_admin)

    def test_staff_group_member_is_offered_once(self, change_admin):
        user = mixer.blend("auth.User", is_staff=True, is_active=True)
        user.groups.add(Group.objects.get_or_create(name="Approvals")[0])
        assert self._offered(change_admin).count(str(user)) == 1

    @override_settings(APPROVE_GROUP_NAME="Reviewers")
    def test_group_name_setting_is_honoured(self, change_admin):
        renamed = self._in_group(name="Reviewers")
        default_named = self._in_group(name="Approvals")
        offered = self._offered(change_admin)
        assert str(renamed) in offered
        assert str(default_named) not in offered


@pytest.mark.django_db
class TestChangeRequestFieldAdminStatusChoices:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_author_sees_only_pending_and_cancelled(self, change_admin, maker):
        change_request = request_by(maker)

        choices = status_choices(change_admin, request_as(maker), change_request)

        assert choices == {S.PENDING, S.CANCELLED}

    def test_reviewer_sees_pending_approved_rejected(self, change_admin, maker):
        change_request = request_by(maker)
        checker = mixer.blend("auth.User")

        choices = status_choices(change_admin, request_as(checker), change_request)

        assert choices == {S.PENDING, S.APPROVED, S.REJECTED}

    def test_deleted_is_never_offered(self, change_admin, maker):
        change_request = request_by(maker)
        checker = mixer.blend("auth.User")

        author_choices = status_choices(change_admin, request_as(maker), change_request)
        reviewer_choices = status_choices(change_admin, request_as(checker), change_request)

        assert S.DELETED not in author_choices
        assert S.DELETED not in reviewer_choices

    @override_settings(APPROVE_REQUIRE_DIFFERENT_USER=False)
    def test_author_can_self_approve_when_four_eyes_disabled(self, change_admin, maker):
        change_request = request_by(maker)

        choices = status_choices(change_admin, request_as(maker), change_request)
        assert choices == {S.PENDING, S.APPROVED, S.CANCELLED}

    def test_terminal_status_is_readonly_for_reviewer(self, change_admin, maker):
        change_request = request_by(maker)
        change_request.status = S.REJECTED
        change_request.save(update_fields=["status"])
        checker = mixer.blend("auth.User")
        request = request_as(checker)

        assert "status" in change_admin.get_readonly_fields(request, obj=change_request)

    def test_terminal_request_offers_no_editable_field(self, change_admin, maker):
        change_request = request_by(maker)
        change_request.status = S.REJECTED
        change_request.save(update_fields=["status"])
        checker = mixer.blend("auth.User")

        form_class = change_admin.get_form(request_as(checker), obj=change_request)

        assert not form_class(instance=change_request).fields


@pytest.mark.django_db
class TestApprovalAdminMixinPendingRows:
    @pytest.fixture
    def sample_admin(self):
        return SampleAdmin(Sample, AdminSite())

    @pytest.fixture
    def maker(self):
        return mixer.blend("auth.User")

    def test_pending_rows_resolves_fk_field(self, sample_admin, maker):
        old_owner = mixer.blend("auth.User", username="old-owner")
        new_owner = mixer.blend("auth.User", username="new-owner")
        sample = mixer.blend(Sample, owner=old_owner)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="owner",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=old_owner.pk,
            new_value=new_owner.pk,
            status=S.PENDING,
            requested_by=maker,
        )

        rows = sample_admin._pending_rows(sample)

        assert len(rows) == 1
        assert rows[0]["field_name"] == "owner"
        assert rows[0]["rows"] == [("changed", f"{old_owner} → {new_owner}")]
        assert rows[0]["status"] == "pending"

    def test_pending_rows_resolves_m2m_field(self, sample_admin, maker):
        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")
        sample = mixer.blend(Sample)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="tags",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[],
            new_value=[group_a.pk, group_b.pk],
            status=S.PENDING,
            requested_by=maker,
        )

        rows = sample_admin._pending_rows(sample)

        assert rows[0]["rows"] == [("added", "alpha"), ("added", "beta")]

    def test_pending_rows_empty_when_no_pending(self, sample_admin, maker):
        sample = mixer.blend(Sample)

        assert sample_admin._pending_rows(sample) == []

    def test_pending_rows_excludes_delete_requests(self, sample_admin, maker):
        sample = mixer.blend(Sample)
        mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="",
            change_type=ChangeTypeChoices.DELETE,
            old_value=None,
            new_value=None,
            payload=serialize_object(Sample, sample),
            payload_hash=None,
            status=S.PENDING,
            requested_by=maker,
            approved_by=None,
        )

        assert sample_admin._pending_rows(sample) == []


@pytest.mark.django_db
class TestChangeRequestFieldAdminQueryEfficiency:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_changelist_queryset_does_not_n_plus_one_on_target(self, change_admin, django_assert_max_num_queries):
        maker = mixer.blend("auth.User")
        for _ in range(5):
            request_by(maker)

        request = request_as(maker)
        with django_assert_max_num_queries(4):
            for change_request in change_admin.get_queryset(request):
                _ = change_request.target


@pytest.mark.django_db
class TestChangeRequestFieldAdminCreate:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_approving_create_writes_object(self, change_admin):
        maker = mixer.blend("auth.User")
        checker = mixer.blend("auth.User")
        cr = pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)
        cr.status = S.APPROVED
        form = FakeForm(changed_data=["status"], cleaned_data={})

        change_admin.save_model(request_as(checker), cr, form, change=True)

        cr.refresh_from_db()
        assert cr.status == S.APPROVED
        assert Widget.objects.filter(name="w", quantity=3).exists()
        assert cr.object_id is not None

    def test_self_approval_of_create_is_blocked(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)
        cr.status = S.APPROVED
        form = FakeForm(changed_data=["status"], cleaned_data={})
        request = request_as(maker)

        change_admin.save_model(request, cr, form, change=True)

        assert not Widget.objects.exists()
        cr.refresh_from_db()
        assert cr.status == S.PENDING

    def test_summary_renders_create_and_update(self, change_admin):
        maker = mixer.blend("auth.User")
        create_cr = pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)
        update_cr = request_by(maker)

        assert ContentType.objects.get_for_model(Widget).name in change_admin.summary(create_cr)
        assert "amount" in change_admin.summary(update_cr)

    def test_summary_renders_a_row_set_update_as_a_count_not_json(self, change_admin):
        order = mixer.blend(Order)
        cr = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            field_name="orderline",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[],
            new_value={"added": [{"sku": "A"}], "changed": [], "removed": []},
            status=S.PENDING,
        )

        summary = change_admin.summary(cr)

        assert "{" not in summary
        assert "+1" in summary

    def test_summary_survives_stale_content_type(self, change_admin):
        stale = ContentType.objects.create(app_label="ghost", model="ghost")
        cr = pending_create(Widget, {"name": "w"}, requested_by=mixer.blend("auth.User"))
        ChangeRequestField.objects.filter(pk=cr.pk).update(content_type=stale)
        cr.refresh_from_db()

        assert "ghost" in change_admin.summary(cr)

    def test_payload_fields_are_readonly(self, change_admin):
        assert "payload" in change_admin.readonly_fields
        assert "payload_hash" in change_admin.readonly_fields

    def test_admin_loads_payload_stylesheet(self, change_admin):
        assert "django_approve/change_request.css" in change_admin.Media.css["all"]

    def test_payload_context_for_create(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = pending_create(Widget, {"name": "w", "quantity": 3}, requested_by=maker)

        ctx = change_admin._payload_context(cr)

        assert ("name", "w", None) in ctx["payload_items"]
        assert ctx["payload_model"] == ContentType.objects.get_for_model(Widget).name

    def test_payload_context_hides_empty_fields(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = pending_create(
            Widget,
            {"name": "w", "quantity": 0, "code": None, "owner": None, "price": None},
            requested_by=maker,
        )

        items = {name: value for name, value, _rows in change_admin._payload_context(cr)["payload_items"]}

        assert items == {"name": "w", "quantity": 0}

    def test_payload_summary_hides_empty_fields(self, change_admin):
        maker = mixer.blend("auth.User")
        cr = pending_create(Widget, {"name": "w", "quantity": 3, "code": None}, requested_by=maker)

        summary = change_admin.summary(cr)

        assert "code" not in summary
        assert "name=w" in summary

    def test_payload_context_empty_for_update(self, change_admin):
        maker = mixer.blend("auth.User")
        update_cr = request_by(maker)

        assert change_admin._payload_context(update_cr) == {}

    def test_update_fieldsets_move_diff_out_of_form(self, change_admin):
        maker = mixer.blend("auth.User")
        update_cr = request_by(maker)

        fieldsets = change_admin.get_fieldsets(request_as(maker), update_cr)
        all_fields = [name for _, opts in fieldsets for name in opts["fields"]]

        assert "status" in all_fields
        assert "old_value" not in all_fields
        assert "new_value" not in all_fields
        assert "payload" not in all_fields

    def test_update_context_populated(self, change_admin):
        update_cr = request_by(mixer.blend("auth.User"))

        ctx = change_admin._update_context(update_cr)

        assert ctx["change_field"] == "amount"
        assert ctx["change_rows"] == [("changed", "1 → 2")]

    def test_update_context_empty_for_create(self, change_admin):
        cr = pending_create(Widget, {"name": "w"}, requested_by=mixer.blend("auth.User"))

        assert change_admin._update_context(cr) == {}

    def test_update_context_marks_pending(self, change_admin):
        update_cr = request_by(mixer.blend("auth.User"))

        ctx = change_admin._update_context(update_cr)

        assert ctx["is_pending"] is True
        assert ctx["status_label"] == "pending"

    def test_update_context_marks_terminal(self, change_admin):
        update_cr = request_by(mixer.blend("auth.User"))
        update_cr.status = S.REJECTED
        update_cr.save(update_fields=["status"])

        ctx = change_admin._update_context(update_cr)

        assert ctx["is_pending"] is False
        assert ctx["status_label"] == "rejected"

    def test_payload_context_marks_terminal(self, change_admin):
        cr = pending_create(Widget, {"name": "w"}, requested_by=mixer.blend("auth.User"))
        cr.status = S.APPROVED
        cr.save(update_fields=["status"])

        ctx = change_admin._payload_context(cr)

        assert ctx["is_pending"] is False
        assert ctx["status_label"] == "approved"

    def test_payload_context_resolves_fk_and_m2m_to_labels(self, change_admin):
        owner = mixer.blend("auth.User", username="alice")
        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")
        cr = pending_create(
            Sample,
            {"name": "s", "owner": owner.pk, "tags": [group_a.pk, group_b.pk]},
            requested_by=mixer.blend("auth.User"),
        )

        items = {name: value for name, value, _rows in change_admin._payload_context(cr)["payload_items"]}

        assert items["owner"] == str(owner)
        assert items["tags"] == "alpha, beta"

    def test_summary_resolves_fk_in_payload(self, change_admin):
        owner = mixer.blend("auth.User", username="alice")
        cr = pending_create(Sample, {"name": "s", "owner": owner.pk}, requested_by=mixer.blend("auth.User"))

        assert "alice" in change_admin.summary(cr)
        assert str(owner.pk) not in change_admin.summary(cr)

    def test_update_context_resolves_fk_field(self, change_admin):
        old_owner = mixer.blend("auth.User", username="old-owner")
        new_owner = mixer.blend("auth.User", username="new-owner")
        sample = mixer.blend(Sample, owner=old_owner)
        update_cr = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="owner",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=old_owner.pk,
            new_value=new_owner.pk,
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )

        ctx = change_admin._update_context(update_cr)

        assert ctx["change_rows"] == [("changed", f"{old_owner} → {new_owner}")]

    def test_update_context_resolves_m2m_field(self, change_admin):
        group_a = mixer.blend(Group, name="alpha")
        group_b = mixer.blend(Group, name="beta")
        sample = mixer.blend(Sample)
        update_cr = mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Sample),
            object_id=sample.pk,
            field_name="tags",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=[],
            new_value=[group_a.pk, group_b.pk],
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )

        ctx = change_admin._update_context(update_cr)

        assert ctx["change_rows"] == [("added", "alpha"), ("added", "beta")]


@pytest.mark.django_db
class TestUpdateContextForRowSet:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    @pytest.fixture
    def order(self):
        return mixer.blend(Order, number="A-1")

    @staticmethod
    def _request(order, old_value, new_value):
        return mixer.blend(
            ChangeRequestField,
            content_type=ContentType.objects.get_for_model(Order),
            object_id=order.pk,
            field_name="orderline",
            change_type=ChangeTypeChoices.UPDATE,
            old_value=old_value,
            new_value=new_value,
            status=S.PENDING,
            requested_by=mixer.blend("auth.User"),
        )

    def test_the_card_is_labelled_with_the_child_model(self, change_admin, order):
        update_cr = self._request(order, old_value=[], new_value={"added": [], "changed": [], "removed": []})

        ctx = change_admin._update_context(update_cr)

        assert ctx["change_field"] == "orderline"
        assert ctx["change_label"] == OrderLine._meta.verbose_name_plural
        assert ctx["change_rows"] == []

    def test_removed_rows_are_shown_by_content_not_by_pk(self, change_admin, order):
        line = mixer.blend(OrderLine, order=order, sku="GONE", price="2.00", receipt="")
        update_cr = self._request(
            order,
            old_value=[{"sku": "GONE", "price": "2.00", "receipt": "", "pk": line.pk}],
            new_value={"added": [], "changed": [], "removed": [line.pk]},
        )

        ((action, text),) = change_admin._update_context(update_cr)["change_rows"]

        assert action == "removed"
        assert "GONE" in text
        assert str(line.pk) not in text


@pytest.mark.django_db
class TestPayloadContextForRowSet:
    @pytest.fixture
    def change_admin(self):
        return ChangeRequestFieldAdmin(ChangeRequestField, AdminSite())

    def test_rows_are_listed_one_per_line_not_as_a_count(self, change_admin):
        cr = pending_create(
            Order,
            {"number": "A-1", "orderline": [{"sku": "SKU-1", "price": "10.00"}, {"sku": "SKU-2", "price": "20.00"}]},
            requested_by=mixer.blend("auth.User"),
        )

        rows_by_field = {name: rows for name, _value, rows in change_admin._payload_context(cr)["payload_items"]}

        assert rows_by_field["orderline"] == ["sku='SKU-1', price='10.00'", "sku='SKU-2', price='20.00'"]
        assert rows_by_field["number"] is None

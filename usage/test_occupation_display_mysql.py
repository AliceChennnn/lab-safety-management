from datetime import timedelta

from django.db import OperationalError, connection
from django.utils import timezone

from accounts.models import User
from common.exceptions import ResourceNotFound
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import MySQLTransactionTestCase
from usage.models import ActiveUsage, UsageRecord
from usage.selectors import (
    confirmed_actual_occupation_count_in_lab,
    equipment_is_confirmed_free,
    equipment_occupation_for_viewer,
    equipment_occupation_states_for_viewer,
)


class OccupationDisplayMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create(username="occupant")
        self.leader = User.objects.create(username="local-leader")
        self.viewer = User.objects.create(username="third-party")
        self.lab = Lab.objects.create(name="Local lab", created_by=self.leader)
        self.elsewhere = Lab.objects.create(name="Other lab", created_by=self.leader)
        self.owner_membership = LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.leader_membership = LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=self.viewer)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Category")
        self.device = self.make_device("A")
        self.now = timezone.now()

    def make_device(self, code):
        return Equipment.objects.create(lab=self.lab, category=self.category, asset_code=code, name=code)

    def make_booking(self, status="IN_USE", *, device=None, membership=None):
        end = self.now + timedelta(hours=1)
        return Reservation.objects.create(
            equipment=device or self.device, membership=membership or self.owner_membership, status=status,
            start_at=self.now, end_at=end, effective_end_at=end, approval_method="AUTO",
            equipment_name_snapshot="Device", lab_name_snapshot="Local lab",
        )

    def make_usage(self, booking, *, marker_device=None, ended_at=None):
        usage = UsageRecord.objects.create(
            reservation=booking, started_at=self.now, ended_at=ended_at, start_condition="NORMAL",
        )
        if marker_device is not None:
            ActiveUsage.objects.create(equipment=marker_device, usage=usage)
        return usage

    def display(self, account=None, *, device=None):
        return equipment_occupation_for_viewer(
            user_id=(account or self.viewer).pk, lab_id=self.lab.pk, equipment_id=(device or self.device).pk,
        )

    def confirmed_free(self, device=None):
        return Equipment.objects.filter(equipment_is_confirmed_free(), pk=(device or self.device).pk).exists()

    def batch(self, *devices, viewer=None, details=False):
        return equipment_occupation_states_for_viewer(
            user_id=(viewer or self.viewer).pk, lab_id=self.lab.pk,
            equipment_ids=[device.pk for device in devices], include_details=details,
        )

    def test_batch_fetches_page_in_one_select_without_reading_names(self):
        free = [self.make_device(f"free-{n}") for n in range(17)]
        active = self.make_usage(self.make_booking(), marker_device=self.device)
        UsageRecord.objects.filter(pk=active.pk).update(authorization_ended_at=self.now)
        history, misplaced = self.make_device("history"), self.make_device("marker")
        self.make_usage(self.make_booking("COMPLETED", device=history), marker_device=misplaced, ended_at=self.now)
        statements = []

        def collect(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith("SELECT"):
                statements.append(sql)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(collect):
            states = self.batch(self.device, *free, history, misplaced, viewer=self.leader)
        self.assertEqual(len(statements), 1)
        self.assertNotIn("username", statements[0])
        expected = {item.pk: {"state": "free"} for item in free}
        expected[self.device.pk] = {"state": "occupied"}
        expected[history.pk] = expected[misplaced.pk] = {"state": "unknown"}
        self.assertEqual(states, expected)

    def test_batch_details_require_current_local_role_and_exact_owner_membership(self):
        use = self.make_usage(self.make_booking(), marker_device=self.device)
        foreign_category = EquipmentCategory.objects.create(lab=self.elsewhere, name="Foreign")
        foreign = Equipment.objects.create(lab=self.elsewhere, category=foreign_category, name="Other", asset_code="O")
        self.assertEqual(self.batch(self.device, foreign, viewer=self.leader, details=True), {
            self.device.pk: {"state": "occupied", "username": self.owner.username, "usage_id": use.pk},
            foreign.pk: {"state": "unknown"},
        })
        self.assertEqual(self.batch(self.device, viewer=self.owner, details=True),
                         {self.device.pk: {"state": "occupied", "own": True}})
        LabMembership.objects.filter(pk=self.owner_membership.pk).update(
            status="ENDED", active_marker=None, ended_at=self.now,
        )
        self.assertEqual(self.batch(self.device, viewer=self.owner, details=True), {self.device.pk: {"state": "unknown"}})
        LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.assertEqual(self.batch(self.device, viewer=self.owner, details=True), {self.device.pk: {"state": "occupied"}})
        LabMembership.objects.filter(pk=self.leader_membership.pk).update(role="MEMBER")
        self.assertEqual(self.batch(self.device, viewer=self.leader, details=True), {self.device.pk: {"state": "occupied"}})

    def test_empty_and_closed_history_are_free(self):
        self.make_usage(self.make_booking("COMPLETED"), ended_at=self.now)
        self.make_booking("APPROVED")
        self.assertEqual(self.display(self.leader), {"state": "free"})
        self.assertTrue(self.confirmed_free())

    def test_consistent_occupancy_survives_revocation_and_returns_only_authorized_fields(self):
        booking = self.make_booking()
        usage = self.make_usage(booking, marker_device=self.device)
        UsageRecord.objects.filter(pk=usage.pk).update(authorization_ended_at=self.now)
        self.assertFalse(self.confirmed_free())
        self.assertEqual(self.display(self.owner), {"state": "occupied", "own": True})
        self.assertEqual(self.display(), {"state": "occupied"})
        self.assertEqual(self.display(self.leader), {
            "state": "occupied", "username": self.owner.username, "usage_id": usage.pk,
        })
        LabMembership.objects.filter(pk=self.leader_membership.pk).update(role="MEMBER")
        self.assertEqual(self.display(self.leader), {"state": "occupied"})

    def test_rejoining_does_not_grant_own_link_to_previous_membership(self):
        self.make_usage(self.make_booking(), marker_device=self.device)
        LabMembership.objects.filter(pk=self.owner_membership.pk).update(
            status="ENDED", active_marker=None, ended_at=self.now,
        )
        LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.assertEqual(self.display(self.owner), {"state": "occupied"})

    def test_extra_in_use_or_unmarked_unfinished_record_blocks_certain_display(self):
        self.make_usage(self.make_booking(), marker_device=self.device)
        extra = self.make_booking()
        self.assertEqual(self.display(self.leader), {"state": "unknown"})
        extra.status = "APPROVED"
        extra.save(update_fields=["status"])
        self.make_usage(extra)
        self.assertEqual(self.display(self.leader), {"state": "unknown"})
        self.assertFalse(self.confirmed_free())

    def test_unmarked_usage_and_dangling_in_use_are_never_free(self):
        booking = self.make_booking()
        self.assertEqual(self.display(), {"state": "unknown"})
        self.assertFalse(self.confirmed_free())
        booking.status = "APPROVED"
        booking.save(update_fields=["status"])
        self.make_usage(booking)
        self.assertEqual(self.display(), {"state": "unknown"})
        self.assertFalse(self.confirmed_free())

    def test_misplaced_marker_on_ended_history_blocks_both_devices(self):
        other_device = self.make_device("B")
        self.make_usage(self.make_booking("COMPLETED"), marker_device=other_device, ended_at=self.now)
        for device in (self.device, other_device):
            with self.subTest(device=device.pk):
                self.assertEqual(self.display(self.leader, device=device), {"state": "unknown"})
                self.assertFalse(self.confirmed_free(device))

    def test_foreign_membership_on_usage_is_unknown_even_to_local_leader(self):
        outsider = LabMembership.objects.create(lab=self.elsewhere, user=self.owner)
        self.make_usage(self.make_booking(membership=outsider), marker_device=self.device)
        self.assertEqual(self.display(self.leader), {"state": "unknown"})
        self.assertFalse(self.confirmed_free())

    def test_other_lab_inactive_actor_and_archived_lab_do_not_receive_projection(self):
        stranger = User.objects.create(username="only-elsewhere")
        LabMembership.objects.create(lab=self.elsewhere, user=stranger, role="LEADER")
        with self.assertRaises(ResourceNotFound):
            self.display(stranger)
        with self.assertRaises(ResourceNotFound):
            equipment_occupation_for_viewer(user_id=stranger.pk, lab_id=self.elsewhere.pk, equipment_id=self.device.pk)
        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])
        with self.assertRaises(ResourceNotFound):
            self.display(self.owner)
        self.lab.status = "ARCHIVED"
        self.lab.save(update_fields=["status"])
        with self.assertRaises(ResourceNotFound):
            self.display()

    def test_database_error_during_occupancy_read_is_unknown(self):
        def fail_read(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith("SELECT") and ActiveUsage._meta.db_table in sql:
                raise OperationalError("simulated occupation read failure")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(fail_read):
            self.assertEqual(self.display(self.leader), {"state": "unknown"})
            self.assertEqual(self.batch(self.device, viewer=self.leader, details=True), {self.device.pk: {"state": "unknown"}})
            self.assertIsNone(confirmed_actual_occupation_count_in_lab(lab_id=self.lab.pk))
        self.assertTrue(self.confirmed_free())

    def test_lab_count_is_one_snapshot_and_keeps_closed_device_with_terminated_authority(self):
        usage = self.make_usage(self.make_booking(), marker_device=self.device)
        UsageRecord.objects.filter(pk=usage.pk).update(authorization_ended_at=self.now)
        Equipment.objects.filter(pk=self.device.pk).update(status="SUSPECTED_FAULT", booking_open=False)
        other = self.make_device("B")
        self.make_usage(self.make_booking(device=other), marker_device=other)
        self.make_usage(self.make_booking("COMPLETED", device=self.make_device("C")), ended_at=self.now)
        statements = []

        def collect(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith("SELECT"):
                statements.append(sql)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(collect):
            self.assertEqual(confirmed_actual_occupation_count_in_lab(lab_id=self.lab.pk), 2)
        self.assertEqual(len(statements), 1)
        self.assertEqual(confirmed_actual_occupation_count_in_lab(lab_id=self.elsewhere.pk), 0)

    def test_lab_count_one_bad_device_makes_entire_total_unknown(self):
        self.make_usage(self.make_booking(), marker_device=self.device)
        other = self.make_device("B")
        self.make_booking(device=other)
        self.assertIsNone(confirmed_actual_occupation_count_in_lab(lab_id=self.lab.pk))
        self.assertEqual(confirmed_actual_occupation_count_in_lab(lab_id=self.elsewhere.pk), 0)

    def test_lab_count_wrong_category_cannot_disappear_as_zero(self):
        foreign_category = EquipmentCategory.objects.create(lab=self.elsewhere, name="Foreign category")
        Equipment.objects.filter(pk=self.device.pk).update(category=foreign_category)
        self.assertIsNone(confirmed_actual_occupation_count_in_lab(lab_id=self.lab.pk))
        self.make_usage(self.make_booking(), marker_device=self.device)
        self.assertIsNone(confirmed_actual_occupation_count_in_lab(lab_id=self.lab.pk))

    def test_lab_count_wrong_marker_endpoints_in_different_labs_are_both_unknown(self):
        category = EquipmentCategory.objects.create(lab=self.elsewhere, name="Foreign category")
        other = Equipment.objects.create(lab=self.elsewhere, category=category, name="Foreign", asset_code="F")
        self.make_usage(self.make_booking("COMPLETED"), marker_device=other, ended_at=self.now)
        for lab in (self.lab, self.elsewhere):
            with self.subTest(lab=lab.pk):
                self.assertIsNone(confirmed_actual_occupation_count_in_lab(lab_id=lab.pk))

    def test_lab_count_empty_active_lab_differs_from_archived_or_missing_lab(self):
        self.assertEqual(confirmed_actual_occupation_count_in_lab(lab_id=self.lab.pk), 0)
        self.lab.status = "ARCHIVED"
        self.lab.save(update_fields=["status"])
        for lab_id in (self.lab.pk, max(self.lab.pk, self.elsewhere.pk) + 1):
            with self.subTest(lab_id=lab_id), self.assertRaises(ResourceNotFound):
                confirmed_actual_occupation_count_in_lab(lab_id=lab_id)

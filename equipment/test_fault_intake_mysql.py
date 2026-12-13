from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from django.db import connection, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, ResourceNotFound, StateConflict
from common.transactions import business_savepoint, business_transaction
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Equipment, EquipmentCategory
from .services import mark_equipment_suspected_fault


class FaultIntakeMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Equipment)
        self.user = User.objects.create(username="reporter")
        self.lab = Lab.objects.create(name="Local lab", created_by=self.user)
        self.other_lab = Lab.objects.create(name="Other lab", created_by=self.user)
        self.membership = LabMembership.objects.create(user=self.user, lab=self.lab)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Equipment category")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="FT-1", name="Device", policy_version=4,
        )
        self.ctx = OperationContext(
            self.user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk, timezone.now(), "req-fault", "event-fault", None,
        )

    def mark(self, *, ctx=None, equipment_id=None):
        return mark_equipment_suspected_fault(
            equipment_id=self.equipment.pk if equipment_id is None else equipment_id,
            ctx=self.ctx if ctx is None else ctx,
        )

    def test_member_first_report_closes_booking_without_changing_policy(self):
        self.assertTrue(self.category.requires_qualification)
        with business_transaction(), business_savepoint():
            updated = self.mark()
            self.assertEqual(updated.status, Equipment.Status.SUSPECTED_FAULT)
            self.assertFalse(updated.booking_open)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.SUSPECTED_FAULT)
        self.assertFalse(self.equipment.booking_open)
        self.assertEqual(self.equipment.policy_version, 4)
        self.assertEqual(self.equipment.category_id, self.category.pk)

    def test_leader_can_report_device_that_is_already_closed_to_booking(self):
        self.membership.role = LabMembership.Role.LEADER
        self.membership.save(update_fields=["role"])
        self.equipment.booking_open = False
        self.equipment.save(update_fields=["booking_open"])
        with business_transaction():
            self.mark(ctx=replace(self.ctx, actor_role=ActorRole.LEADER))
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.SUSPECTED_FAULT)
        self.assertFalse(self.equipment.booking_open)

    def test_requires_public_write_transaction(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.mark()
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertTrue(self.equipment.booking_open)

    def test_rejects_wrong_scope_and_stale_membership_role(self):
        for ctx in (
            replace(self.ctx, actor_role=ActorRole.BUSINESS_USER, scope=Scope.PLATFORM, lab_id=None),
            replace(self.ctx, actor_role=ActorRole.LEADER),
        ):
            with self.subTest(ctx=ctx), business_transaction(), self.assertRaises(AccessDenied):
                self.mark(ctx=ctx)
        self.membership.status = LabMembership.Status.ENDED
        self.membership.active_marker = None
        self.membership.save(update_fields=["status", "active_marker"])
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.mark()
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)

    def test_rejects_foreign_equipment_archived_lab_and_archived_equipment(self):
        foreign_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Foreign category")
        foreign_equipment = Equipment.objects.create(
            lab=self.other_lab, category=foreign_category, asset_code="FT-2", name="Foreign device",
        )
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.mark(equipment_id=foreign_equipment.pk)

        self.equipment.status = Equipment.Status.ARCHIVED
        self.equipment.booking_open = False
        self.equipment.save(update_fields=["status", "booking_open"])
        with business_transaction(), self.assertRaises(StateConflict):
            self.mark()
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.ARCHIVED)

        self.lab.status = Lab.Status.ARCHIVED
        self.lab.save(update_fields=["status"])
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.mark()

    def test_later_workflow_failure_rolls_back_change_and_never_exposes_it(self):
        def read_committed():
            try:
                return Equipment.objects.values_list("status", "booking_open").get(pk=self.equipment.pk)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.assertRaises(StateConflict), business_transaction(), business_savepoint():
                self.mark()
                self.assertEqual(Equipment.objects.get(pk=self.equipment.pk).status, Equipment.Status.SUSPECTED_FAULT)
                self.assertEqual(
                    worker.submit(read_committed).result(timeout=10), (Equipment.Status.AVAILABLE, True),
                )
                raise StateConflict()
            self.assertEqual(worker.submit(read_committed).result(timeout=10), (Equipment.Status.AVAILABLE, True))

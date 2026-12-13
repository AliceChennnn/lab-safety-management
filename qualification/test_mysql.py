from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.utils import timezone

from accounts.models import User
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import MySQLTransactionTestCase

from .models import Qualification, QualificationRequest
from .selectors import (
    is_qualification_requirement_satisfied,
    list_current_qualifications,
    list_own_qualification_history,
    require_qualification_for_interval,
)


class QualificationMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.start = self.now + timedelta(hours=1)
        self.end = self.start + timedelta(hours=1)
        self.user = User.objects.create(username="member")
        self.other_user = User.objects.create(username="other")
        self.lab = Lab.objects.create(name="Current lab", created_by=self.other_user)
        self.other_lab = Lab.objects.create(name="Other lab", created_by=self.other_user)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.user)
        self.other_member = LabMembership.objects.create(lab=self.other_lab, user=self.other_user)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Live category")
        self.other_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Other category")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, name="Machine", asset_code="M-1",
        )

    def grant_fields(self, **changes):
        return {
            "membership": self.member, "category": self.category, "granted_by": self.other_user,
            "trainer": "Trainer", "training_date": self.now.date(), "training_evidence": "private training record",
            "training_version": self.category.training_version, "valid_from": self.now - timedelta(days=1),
            "lab_name_snapshot": "Stored lab", "category_name_snapshot": "Stored category",
        } | changes

    def request_fields(self, **changes):
        return {
            "requested_by": self.user, "beneficiary_membership": self.member, "category": self.category,
            "trainer": "Trainer", "training_date": self.now.date(), "training_evidence": "Private reference",
            "expected_training_version": self.category.training_version,
        } | changes

    def require_interval(self, **changes):
        args = {
            "membership_id": self.member.pk, "equipment_id": self.equipment.pk,
            "start_at": self.start, "end_at": self.end, "now": self.now,
        }
        return require_qualification_for_interval(**(args | changes))

    def current(self, **changes):
        args = {"membership_id": self.member.pk, "equipment_id": self.equipment.pk, "now": self.now}
        return is_qualification_requirement_satisfied(**(args | changes))

    def test_one_active_grant_and_multiple_historical_grants(self):
        self.assert_innodb_tables(Qualification, QualificationRequest)
        grant = Qualification.objects.create(**self.grant_fields())
        with self.assertRaises(IntegrityError), transaction.atomic():
            Qualification.objects.create(**self.grant_fields())
        grant.status = Qualification.Status.SUPERSEDED
        grant.active_marker = None
        grant.save(update_fields=["status", "active_marker"])
        Qualification.objects.create(**self.grant_fields(status=Qualification.Status.REVOKED, active_marker=None))
        Qualification.objects.create(**self.grant_fields())
        self.assertEqual(Qualification.objects.filter(membership=self.member, category=self.category).count(), 3)

    def test_active_grant_uniqueness_on_separate_connections(self):
        fields = self.grant_fields()
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()

        def attempt_grant():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [1])
                    cursor.execute("SELECT CONNECTION_ID()")
                    (contender_id,) = cursor.fetchone()
                try:
                    Qualification.objects.create(**fields)
                except (IntegrityError, OperationalError) as error:
                    return contender_id, error.args[0]
                return contender_id, None
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as worker:
            with transaction.atomic():
                Qualification.objects.create(**fields)
                contender_id, wait_error = worker.submit(attempt_grant).result(timeout=12)
                self.assertNotEqual(contender_id, holder_id)
                self.assertEqual(wait_error, 1205)  # ER_LOCK_WAIT_TIMEOUT
            retry_id, duplicate_error = worker.submit(attempt_grant).result(timeout=12)
            self.assertNotEqual(retry_id, holder_id)
            self.assertEqual(duplicate_error, 1062)  # ER_DUP_ENTRY
        self.assertEqual(Qualification.objects.count(), 1)

    def test_database_checks_status_marker_and_grant_period(self):
        for changes in (
            {"active_marker": None},
            {"active_marker": 2},
            {"status": Qualification.Status.EXPIRED},
            {"status": "active"},
            {"status": "wrong", "active_marker": None},
            {"valid_from": self.now, "expires_at": self.now},
            {"training_version": 0},
        ):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError), transaction.atomic():
                Qualification.objects.create(**self.grant_fields(**changes))
        self.assertFalse(Qualification.objects.exists())

    def test_database_checks_request_status_and_training_version(self):
        request = QualificationRequest.objects.create(**self.request_fields())
        self.assertEqual(request.status, QualificationRequest.Status.PENDING)
        for changes in ({"status": "pending"}, {"expected_training_version": 0}):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError), transaction.atomic():
                QualificationRequest.objects.create(**self.request_fields(**changes))

    def test_model_clean_checks_lab_and_approval_result(self):
        grant = Qualification(**self.grant_fields(category=self.other_category))
        request = QualificationRequest(**self.request_fields(beneficiary_membership=self.other_member))
        for record in (grant, request):
            with self.subTest(model=type(record)), self.assertRaises(ValidationError) as error:
                record.clean()
            self.assertIn("category", error.exception.message_dict)
        other_grant = Qualification.objects.create(
            **self.grant_fields(membership=self.other_member, category=self.other_category),
        )
        request = QualificationRequest(**self.request_fields(granted_qualification=other_grant))
        with self.assertRaises(ValidationError) as error:
            request.clean()
        self.assertIn("granted_qualification", error.exception.message_dict)

    def test_permanent_and_exact_end_grants_cover_half_open_interval(self):
        grant = Qualification.objects.create(**self.grant_fields())
        self.assertIsNone(self.require_interval())
        grant.expires_at = self.end
        grant.save(update_fields=["expires_at"])
        self.assertIsNone(self.require_interval())
        self.assertTrue(self.current())
        self.assertFalse(self.current(now=self.end))

    def test_current_grant_does_not_cover_interval_when_it_expires_early(self):
        Qualification.objects.create(**self.grant_fields(expires_at=self.end - timedelta(microseconds=1)))
        self.assertTrue(self.current())
        with self.assertRaises(StateConflict):
            self.require_interval()

    def test_grant_must_cover_original_start_and_be_effective_now(self):
        grant = Qualification.objects.create(**self.grant_fields(valid_from=self.start + timedelta(minutes=1)))
        with self.assertRaises(StateConflict):
            self.require_interval(now=self.start + timedelta(minutes=2))
        grant.valid_from = self.start
        grant.save(update_fields=["valid_from"])
        self.assertIsNone(self.require_interval(now=self.start))
        self.assertFalse(self.current())
        with self.assertRaises(StateConflict):
            self.require_interval()

    def test_expired_unmaterialized_and_terminal_grants_fail(self):
        grant = Qualification.objects.create(**self.grant_fields(expires_at=self.now))
        self.assertFalse(self.current())
        with self.assertRaises(StateConflict):
            self.require_interval()
        grant.refresh_from_db()
        self.assertEqual(grant.status, Qualification.Status.ACTIVE)
        grant.expires_at = None
        grant.active_marker = None
        grant.status = Qualification.Status.INVALIDATED
        grant.save()
        self.assertFalse(self.current())

    def test_current_training_version_and_exact_equipment_category_are_required(self):
        Qualification.objects.create(**self.grant_fields())
        self.category.training_version += 1
        self.category.save(update_fields=["training_version"])
        self.assertFalse(self.current())
        with self.assertRaises(StateConflict):
            self.require_interval()
        new_category = EquipmentCategory.objects.create(lab=self.lab, name="Different category")
        self.equipment.category = new_category
        self.equipment.save(update_fields=["category"])
        self.assertFalse(self.current())
        with self.assertRaises(StateConflict):
            self.require_interval()

    def test_category_change_rejects_old_grant_with_matching_training_version(self):
        grant = Qualification.objects.create(**self.grant_fields(expires_at=self.end))
        self.assertTrue(self.current())
        self.assertIsNone(self.require_interval())
        new_category = EquipmentCategory.objects.create(
            lab=self.lab, name="Different training", training_version=self.category.training_version,
        )
        self.equipment.category = new_category
        self.equipment.save(update_fields=["category"])

        grant.refresh_from_db()
        self.assertEqual(grant.status, Qualification.Status.ACTIVE)
        self.assertEqual(grant.training_version, new_category.training_version)
        self.assertFalse(self.current())
        with self.assertRaises(StateConflict):
            self.require_interval()
        self.assertEqual(
            [entry.id for entry in list_current_qualifications(
                user_id=self.user.pk, lab_id=self.lab.pk, now=self.now,
            )],
            [grant.pk],
        )

    def test_no_requirement_still_rejects_cross_lab_disabled_and_stale_memberships(self):
        self.category.requires_qualification = False
        self.category.save(update_fields=["requires_qualification"])
        self.assertTrue(self.current())
        self.assertIsNone(self.require_interval())
        with self.assertRaises(ResourceNotFound):
            self.require_interval(membership_id=self.other_member.pk)
        self.assertFalse(self.current(membership_id=self.other_member.pk))
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertFalse(self.current())
        self.user.is_active = True
        self.user.save(update_fields=["is_active"])
        self.member.status = LabMembership.Status.ENDED
        self.member.active_marker = None
        self.member.save(update_fields=["status", "active_marker"])
        new_member = LabMembership.objects.create(lab=self.lab, user=self.user)
        self.assertFalse(self.current())
        self.assertTrue(self.current(membership_id=new_member.pk))
        self.lab.status = Lab.Status.ARCHIVED
        self.lab.save(update_fields=["status"])
        self.assertFalse(self.current(membership_id=new_member.pk))

    def test_invalid_interval_is_rejected_before_qualification_exemption(self):
        self.category.requires_qualification = False
        self.category.save(update_fields=["requires_qualification"])
        for changes in ({"end_at": self.start}, {"start_at": self.start.replace(tzinfo=None)}, {"membership_id": True}):
            with self.subTest(changes=changes), self.assertRaises(InvalidInput):
                self.require_interval(**changes)

    def test_current_scope_and_limited_history_are_separate(self):
        own = Qualification.objects.create(**self.grant_fields())
        Qualification.objects.create(**self.grant_fields(category=self.other_category))
        Qualification.objects.create(**self.grant_fields(membership=self.other_member, category=self.other_category))
        current = list_current_qualifications(user_id=self.user.pk, lab_id=self.lab.pk, now=self.now)
        self.assertEqual([entry.id for entry in current], [own.pk])
        self.member.status = LabMembership.Status.ENDED
        self.member.active_marker = None
        self.member.save(update_fields=["status", "active_marker"])
        with self.assertRaises(ResourceNotFound):
            list_current_qualifications(user_id=self.user.pk, lab_id=self.lab.pk, now=self.now)
        entry, = list_own_qualification_history(user_id=self.user.pk)
        self.assertEqual(entry.id, own.pk)
        self.assertEqual(entry.lab_name_snapshot, "Stored lab")
        self.assertEqual(entry.category_name_snapshot, "Stored category")
        self.assertEqual(asdict(entry), {
            "id": own.pk,
            "category_name_snapshot": own.category_name_snapshot,
            "lab_name_snapshot": own.lab_name_snapshot,
            "status": own.status,
            "valid_from": own.valid_from,
            "expires_at": own.expires_at,
            "granted_at": own.granted_at,
            "training_version": own.training_version,
        })
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertEqual(list_own_qualification_history(user_id=self.user.pk), [])

    def test_rejoining_requires_new_grant_and_preserves_old_history(self):
        old_grant = Qualification.objects.create(**self.grant_fields(expires_at=self.end))
        self.member.status = LabMembership.Status.ENDED
        self.member.active_marker = None
        self.member.save(update_fields=["status", "active_marker"])
        new_member = LabMembership.objects.create(lab=self.lab, user=self.user)

        self.assertFalse(self.current())
        self.assertFalse(self.current(membership_id=new_member.pk))
        with self.assertRaises(ResourceNotFound):
            self.require_interval()
        with self.assertRaises(StateConflict):
            self.require_interval(membership_id=new_member.pk)
        self.assertEqual(
            list_current_qualifications(user_id=self.user.pk, lab_id=self.lab.pk, now=self.now), [],
        )
        self.assertEqual(
            [entry.id for entry in list_own_qualification_history(user_id=self.user.pk)], [old_grant.pk],
        )

        new_grant = Qualification.objects.create(**self.grant_fields(membership=new_member))
        self.assertTrue(self.current(membership_id=new_member.pk))
        self.assertIsNone(self.require_interval(membership_id=new_member.pk))
        self.assertEqual(
            [entry.id for entry in list_current_qualifications(
                user_id=self.user.pk, lab_id=self.lab.pk, now=self.now,
            )],
            [new_grant.pk],
        )
        self.assertEqual(
            {entry.id for entry in list_own_qualification_history(user_id=self.user.pk)},
            {old_grant.pk, new_grant.pk},
        )
        old_grant.refresh_from_db()
        self.assertEqual(old_grant.membership_id, self.member.pk)
        self.assertEqual(old_grant.status, Qualification.Status.ACTIVE)

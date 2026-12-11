from contextlib import closing
from unittest import SkipTest

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection
from django.db.models.deletion import ProtectedError
from django.test import TransactionTestCase
from django.utils import timezone

from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership


class OrgModelMySQLTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        if connection.vendor != "mysql" or connection.mysql_is_mariadb:
            raise SkipTest("ORG 数据库约束测试需要真实 MySQL/InnoDB。")
        super().setUpClass()
        tables = [
            model._meta.db_table
            for model in (get_user_model(), Lab, LabMembership, LabCreationRequest, LabJoinRequest)
        ]
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s, %s, %s, %s)",
                tables,
            )
            engines = dict(cursor.fetchall())
        if engines != dict.fromkeys(tables, "InnoDB"):
            raise AssertionError(f"ORG 约束测试要求全部相关表使用 InnoDB，实测为 {engines}。")

    def setUp(self):
        user_model = get_user_model()
        self.applicant = user_model.objects.create_user(username="applicant")
        self.leader = user_model.objects.create_user(username="leader")
        self.lab = Lab.objects.create(name="Materials Lab", created_by=self.leader)

    def test_second_connection_cannot_insert_a_duplicate_active_membership(self):
        membership = LabMembership.objects.create(user=self.applicant, lab=self.lab)

        # TransactionTestCase leaves the first write committed and visible to the second connection.
        with closing(connection.copy()) as second_connection, second_connection.cursor() as cursor:
            with self.assertRaises(IntegrityError) as caught:
                cursor.execute(
                    "INSERT INTO `org_labmembership` "
                    "(`user_id`, `lab_id`, `role`, `status`, `active_marker`, `joined_at`, `end_reason`) "
                    "SELECT `user_id`, `lab_id`, `role`, `status`, `active_marker`, `joined_at`, `end_reason` "
                    "FROM `org_labmembership` WHERE `id` = %s",
                    [membership.pk],
                )
        self.assertEqual(caught.exception.args[0], 1062)  # ER_DUP_ENTRY

    def test_multiple_ended_memberships_can_coexist_with_one_active_membership(self):
        ended_at = timezone.now()
        for _ in range(2):
            LabMembership.objects.create(
                user=self.applicant,
                lab=self.lab,
                status=LabMembership.Status.ENDED,
                active_marker=None,
                joined_at=ended_at,
                ended_at=ended_at,
            )
        LabMembership.objects.create(user=self.applicant, lab=self.lab)

        markers = LabMembership.objects.filter(user=self.applicant, lab=self.lab).values_list(
            "status", "active_marker"
        )
        self.assertCountEqual(markers, [("ENDED", None), ("ENDED", None), ("ACTIVE", 1)])

    def test_active_memberships_in_different_labs_are_allowed(self):
        other_lab = Lab.objects.create(name="Optics Lab", created_by=self.leader)
        for lab in (self.lab, other_lab):
            LabMembership.objects.create(user=self.applicant, lab=lab)

        lab_ids = LabMembership.objects.filter(user=self.applicant, status="ACTIVE").values_list(
            "lab_id", flat=True
        )
        self.assertCountEqual(lab_ids, [self.lab.pk, other_lab.pk])

    def test_invalid_status_marker_pairs_are_rejected_by_mysql(self):
        for status, marker in [("ACTIVE", None), ("ACTIVE", 2), ("ENDED", 1), ("UNKNOWN", None)]:
            with self.subTest(status=status, marker=marker):
                # ORM create issues an INSERT without running Django model validation.
                with self.assertRaises(IntegrityError) as caught:
                    LabMembership.objects.create(
                        user=self.applicant, lab=self.lab, status=status, active_marker=marker
                    )
                self.assertEqual(caught.exception.args[0], 3819)  # ER_CHECK_CONSTRAINT_VIOLATED

        self.assertFalse(LabMembership.objects.filter(user=self.applicant, lab=self.lab).exists())

    def test_created_lab_cannot_be_reused_by_another_request(self):
        values = {
            "applicant": self.leader,
            "proposed_name": self.lab.name,
            "status": LabCreationRequest.Status.APPROVED,
            "created_lab": self.lab,
        }
        LabCreationRequest.objects.create(**values)
        with self.assertRaises(IntegrityError) as caught:
            LabCreationRequest.objects.create(**values)
        self.assertEqual(caught.exception.args[0], 1062)

    def test_created_membership_cannot_be_reused_by_another_request(self):
        membership = LabMembership.objects.create(user=self.applicant, lab=self.lab)
        values = {
            "applicant": self.applicant,
            "lab": self.lab,
            "status": LabJoinRequest.Status.APPROVED,
            "created_membership": membership,
        }
        LabJoinRequest.objects.create(**values)
        with self.assertRaises(IntegrityError) as caught:
            LabJoinRequest.objects.create(**values)
        self.assertEqual(caught.exception.args[0], 1062)

    def test_multiple_pending_requests_can_have_null_results(self):
        for _ in range(2):
            LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="New Lab")
            LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)

        creation_results = LabCreationRequest.objects.filter(status="PENDING").values_list(
            "created_lab_id", flat=True
        )
        join_results = LabJoinRequest.objects.filter(status="PENDING").values_list(
            "created_membership_id", flat=True
        )
        self.assertCountEqual(creation_results, [None, None])
        self.assertCountEqual(join_results, [None, None])

    def assert_protected_by(self, target, source):
        with self.assertRaises(ProtectedError) as caught:
            target.delete()
        self.assertIn(source, caught.exception.protected_objects)

    def test_lab_creator_is_protected_in_django_and_mysql(self):
        self.assert_protected_by(self.leader, self.lab)
        with connection.cursor() as cursor, self.assertRaises(IntegrityError) as caught:
            cursor.execute("DELETE FROM accounts_user WHERE id = %s", [self.leader.pk])
        # ER_ROW_IS_REFERENCED and ER_ROW_IS_REFERENCED_2 both report a protected parent row.
        self.assertIn(caught.exception.args[0], (1217, 1451))
        self.assertTrue(get_user_model().objects.filter(pk=self.leader.pk).exists())
        self.lab.refresh_from_db(fields=["created_by"])
        self.assertEqual(self.lab.created_by_id, self.leader.pk)

    def test_membership_preserves_its_user_and_lab(self):
        membership = LabMembership.objects.create(user=self.applicant, lab=self.lab)
        self.assert_protected_by(self.applicant, membership)
        self.assert_protected_by(self.lab, membership)

    def test_creation_request_preserves_applicant_reviewer_and_result(self):
        admin = get_user_model().objects.create_user(username="reviewer", account_type="ADMIN")
        request = LabCreationRequest.objects.create(
            applicant=self.leader,
            proposed_name=self.lab.name,
            status=LabCreationRequest.Status.APPROVED,
            reviewed_by=admin,
            reviewed_at=timezone.now(),
            created_lab=self.lab,
        )
        self.assert_protected_by(self.leader, request)
        self.assert_protected_by(admin, request)
        self.assert_protected_by(self.lab, request)

    def test_join_request_preserves_applicant_reviewer_target_and_result(self):
        LabMembership.objects.create(user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER)
        membership = LabMembership.objects.create(user=self.applicant, lab=self.lab)
        request = LabJoinRequest.objects.create(
            applicant=self.applicant,
            lab=self.lab,
            status=LabJoinRequest.Status.APPROVED,
            reviewed_by=self.leader,
            reviewed_at=timezone.now(),
            created_membership=membership,
        )
        self.assert_protected_by(self.applicant, request)
        self.assert_protected_by(self.leader, request)
        self.assert_protected_by(self.lab, request)
        self.assert_protected_by(membership, request)

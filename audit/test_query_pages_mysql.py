from uuid import uuid4
from datetime import timedelta

from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.enums import ActorRole, Scope
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase


PLATFORM_URL = "/platform/audit/"


class AuditQueryPageMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.platform = self.login("b04-admin", admin=True)
        self.leader, self.leader_client = self.login("b04-leader")
        self.member, self.member_client = self.login("b04-member")
        self.other_leader, self.other_client = self.login("b04-other-leader")

        self.lab1 = Lab.objects.create(name="B04 Lab One", created_by=self.admin)
        self.lab2 = Lab.objects.create(name="B04 Lab Two", created_by=self.admin)
        LabMembership.objects.create(lab=self.lab1, user=self.leader, role=LabMembership.Role.LEADER)
        LabMembership.objects.create(lab=self.lab1, user=self.member, role=LabMembership.Role.MEMBER)
        LabMembership.objects.create(lab=self.lab2, user=self.other_leader, role=LabMembership.Role.LEADER)

    def login(self, username, admin=False):
        password = "B04-Pass-2026!"
        user = User.objects.create_user(
            username=username,
            password=password,
            account_type=User.AccountType.ADMIN if admin else User.AccountType.BUSINESS,
        )
        client = Client()
        url = "/platform/login/" if admin else "/login/"
        response = client.post(url, {"username": username, "password": password})
        self.assertEqual(response.status_code, 302)
        return user, client

    def log(self, *, lab=None, actor=None, action=Action.LOGIN, result=Result.SUCCESS,
            occurred_at=None, detail="internal-detail"):
        if lab is None:
            scope, lab_id, role = Scope.PLATFORM, None, ActorRole.PLATFORM_ADMIN
        else:
            scope, lab_id = Scope.LAB, lab.pk
            role = ActorRole.LEADER if actor != self.member else ActorRole.MEMBER
        return AuditLog.objects.create(
            actor=actor or self.admin,
            actor_role=role,
            scope=scope,
            lab_id=lab_id,
            action=action,
            target_type="USER" if action == Action.LOGIN else "",
            target_id=(actor or self.admin).pk if action == Action.LOGIN else None,
            result=result,
            detail=detail,
            source_ip="203.0.113.10",
            occurred_at=occurred_at or timezone.now(),
            request_id=uuid4().hex,
        )

    def test_platform_admin_sees_all_scopes_and_records_query_access(self):
        platform_log = self.log()
        lab1_log = self.log(lab=self.lab1, actor=self.leader)
        lab2_log = self.log(lab=self.lab2, actor=self.other_leader)

        response = self.platform.get(PLATFORM_URL)
        self.assertEqual(response.status_code, 200)
        ids = {row["id"] for row in response.context["page_obj"]}
        self.assertIn(platform_log.pk, ids)
        self.assertIn(lab1_log.pk, ids)
        self.assertIn(lab2_log.pk, ids)
        platform_row = next(row for row in response.context["page_obj"] if row["id"] == platform_log.pk)
        self.assertEqual(platform_row["source_ip"], "203.0.113.10")
        # The access event is written after the page query, so it does not shift this page.
        self.assertNotIn(Action.AUDIT_QUERIED, [row["action"] for row in response.context["page_obj"]])

        access = AuditLog.objects.get(action=Action.AUDIT_QUERIED, result=Result.SUCCESS)
        self.assertEqual((access.actor_id, access.scope, access.lab_id), (self.admin.pk, "PLATFORM", None))
        self.assertEqual(access.after_data, {"returned_count": len(response.context["page_obj"])})

        filtered = self.platform.get(PLATFORM_URL, {"lab": self.lab1.pk})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual([row["id"] for row in filtered.context["page_obj"]], [lab1_log.pk])
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.admin.pk).count(),
            2,
        )

    def test_head_and_background_get_use_audit_only_transaction(self):
        head_response = self.platform.head(PLATFORM_URL)
        self.assertEqual(head_response.status_code, 200)
        self.assertEqual(
            AuditLog.objects.filter(
                action=Action.AUDIT_QUERIED, actor_id=self.admin.pk, scope="PLATFORM",
            ).count(),
            1,
        )

        lab_url = f"/labs/{self.lab1.pk}/audit/"
        background_response = self.leader_client.get(lab_url, HTTP_HX_REQUEST="true")
        self.assertEqual(background_response.status_code, 200)
        self.assertEqual(
            AuditLog.objects.filter(
                action=Action.AUDIT_QUERIED, actor_id=self.leader.pk, scope="LAB",
            ).count(),
            1,
        )

    def test_platform_pagination_snapshot_excludes_new_access_events(self):
        base_time = timezone.now() - timedelta(minutes=5)
        seeded_ids = []
        for index in range(21):
            row = AuditLog.objects.create(
                actor=self.admin,
                actor_role=ActorRole.PLATFORM_ADMIN,
                scope=Scope.PLATFORM,
                lab_id=None,
                action=Action.AUDIT_QUERIED,
                result=Result.SUCCESS,
                target_type="",
                target_id=None,
                after_data={"returned_count": 0},
                source_ip="203.0.113.10",
                occurred_at=base_time + timedelta(seconds=index),
                request_id=uuid4().hex,
            )
            seeded_ids.append(row.pk)

        first = self.platform.get(PLATFORM_URL, {"action": Action.AUDIT_QUERIED})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.context["page_obj"]), 20)
        snapshot = first.context["request"].GET["as_of"]

        second = self.platform.get(PLATFORM_URL, {
            "action": Action.AUDIT_QUERIED,
            "page": 2,
            "as_of": snapshot,
        })
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.context["page_obj"]), 1)

        first_ids = {row["id"] for row in first.context["page_obj"]}
        second_ids = {row["id"] for row in second.context["page_obj"]}
        self.assertFalse(first_ids & second_ids)
        self.assertEqual(first_ids | second_ids, set(seeded_ids))
        self.assertEqual(
            AuditLog.objects.filter(
                action=Action.AUDIT_QUERIED,
                actor_id=self.admin.pk,
                after_data__returned_count__in=(20, 1),
            ).count(),
            2,
        )

    def test_lab_leader_is_scoped_to_current_lab(self):
        own = self.log(lab=self.lab1, actor=self.leader)
        self.log(lab=self.lab2, actor=self.other_leader)
        self.log()

        url = f"/labs/{self.lab1.pk}/audit/"
        response = self.leader_client.get(url)
        self.assertEqual(response.status_code, 200)
        ids = [row["id"] for row in response.context["page_obj"]]
        self.assertEqual(ids, [own.pk])

        access = AuditLog.objects.get(action=Action.AUDIT_QUERIED, scope="LAB")
        self.assertEqual((access.actor_id, access.lab_id), (self.leader.pk, self.lab1.pk))
        self.assertEqual(access.after_data, {"returned_count": 1})

        second_response = self.leader_client.get(url)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual([row["id"] for row in second_response.context["page_obj"]], [own.pk])
        self.assertNotIn(
            Action.AUDIT_QUERIED,
            [row["action"] for row in second_response.context["page_obj"]],
        )
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).count(),
            2,
        )

    def test_member_and_cross_lab_access_denied(self):
        self.log(lab=self.lab1, actor=self.leader)
        self.log(lab=self.lab2, actor=self.other_leader)

        member_response = self.member_client.get(f"/labs/{self.lab1.pk}/audit/")
        self.assertEqual(member_response.status_code, 403)
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.PROTECTED_ACCESS,
                result=Result.DENIED,
                actor_id=self.member.pk,
            ).exists()
        )

        cross_lab = self.leader_client.get(f"/labs/{self.lab2.pk}/audit/")
        self.assertEqual(cross_lab.status_code, 404)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).exists()
        )

        platform_as_business = self.leader_client.get(PLATFORM_URL)
        self.assertEqual(platform_as_business.status_code, 403)

    def test_filters_pagination_and_safe_output(self):
        now = timezone.now()
        old = self.log(
            lab=self.lab1,
            actor=self.leader,
            action=Action.LOGIN,
            occurred_at=now - timedelta(days=2),
        )
        rows = [
            self.log(
                lab=self.lab1,
                actor=self.leader,
                action=Action.LOGIN,
                occurred_at=now,
                detail="must-not-render",
            )
            for _ in range(21)
        ]
        denied = self.log(
            lab=self.lab1,
            actor=self.member,
            action=Action.LOGIN,
            result=Result.DENIED,
            occurred_at=now,
        )
        other_action = self.log(
            lab=self.lab1,
            actor=self.leader,
            action=Action.LOGOUT,
            occurred_at=now,
        )

        url = f"/labs/{self.lab1.pk}/audit/"
        recent_from = (now - timedelta(days=1)).isoformat(timespec="minutes")
        response = self.leader_client.get(url, {
            "action": Action.LOGIN,
            "result": Result.SUCCESS,
            "occurred_from": recent_from,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["page_obj"]), 20)
        self.assertNotIn(denied.pk, [r["id"] for r in response.context["page_obj"]])
        self.assertNotIn(other_action.pk, [r["id"] for r in response.context["page_obj"]])
        self.assertNotIn(old.pk, [r["id"] for r in response.context["page_obj"]])
        self.assertNotContains(response, "must-not-render")

        page2 = self.leader_client.get(url, {
            "action": Action.LOGIN,
            "result": Result.SUCCESS,
            "occurred_from": recent_from,
            "page": 2,
        })
        self.assertEqual([r["id"] for r in page2.context["page_obj"]], [rows[0].pk])

        by_actor = self.leader_client.get(url, {"actor": self.member.username})
        self.assertEqual([r["id"] for r in by_actor.context["page_obj"]], [denied.pk])

        by_time = self.leader_client.get(url, {
            "action": Action.LOGIN,
            "occurred_from": (now - timedelta(days=1)).isoformat(timespec="minutes"),
        })
        self.assertEqual(by_time.status_code, 200)
        self.assertEqual(by_time.context["page_obj"].paginator.count, 22)
        self.assertNotIn(old.pk, [r["id"] for r in by_time.context["page_obj"]])

        invalid = self.leader_client.get(url, {"action": "NOT_AN_ACTION"})
        self.assertEqual(invalid.status_code, 400)
        invalid_time = self.leader_client.get(url, {"occurred_from": "not-a-time"})
        self.assertEqual(invalid_time.status_code, 400)
        # Successful reads are audited; invalid input must not add an access event.
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).count(),
            4,
        )

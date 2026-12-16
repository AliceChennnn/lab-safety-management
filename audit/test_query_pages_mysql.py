from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

from django.db import DEFAULT_DB_ALIAS, connections, transaction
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

    def collect_pages(self, client, url, params=None, *, max_pages=10):
        params = dict(params or {})
        rows = []
        pages = 0
        while pages < max_pages:
            response = client.get(url, params)
            self.assertEqual(response.status_code, 200)
            page_rows = list(response.context["page_obj"])
            rows.extend(page_rows)
            pages += 1
            cursor = response.context["next_cursor"]
            if not cursor:
                return rows, pages
            params["cursor"] = cursor
        self.fail("分页超过预期页数。")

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
        self.assertNotIn("detail", platform_row)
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

    def test_lab_leader_is_scoped_to_current_lab(self):
        own = self.log(lab=self.lab1, actor=self.leader)
        self.log(lab=self.lab2, actor=self.other_leader)
        self.log()

        url = f"/labs/{self.lab1.pk}/audit/"
        response = self.leader_client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.context["page_obj"]], [own.pk])

        access = AuditLog.objects.get(action=Action.AUDIT_QUERIED, scope="LAB")
        self.assertEqual((access.actor_id, access.lab_id), (self.leader.pk, self.lab1.pk))
        self.assertEqual(access.after_data, {"returned_count": 1})

        second_response = self.leader_client.get(url)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual([row["id"] for row in second_response.context["page_obj"]], [own.pk])
        self.assertNotIn(Action.AUDIT_QUERIED, [row["action"] for row in second_response.context["page_obj"]])
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).count(),
            2,
        )

    def test_denied_queries_return_expected_status_and_record_one_safe_denial(self):
        self.log(lab=self.lab1, actor=self.leader)

        member_response = self.member_client.get(f"/labs/{self.lab1.pk}/audit/")
        self.assertEqual(member_response.status_code, 403)
        member_denials = AuditLog.objects.filter(
            action=Action.PROTECTED_ACCESS, result=Result.DENIED, actor_id=self.member.pk,
        )
        self.assertEqual(member_denials.count(), 1)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.member.pk).exists()
        )

        cross_lab_url = f"/labs/{self.lab2.pk}/audit/"
        cross_response = self.leader_client.get(cross_lab_url)
        self.assertEqual(cross_response.status_code, 404)
        denials = AuditLog.objects.filter(
            action=Action.PROTECTED_ACCESS, result=Result.DENIED, actor_id=self.leader.pk,
        )
        self.assertEqual(denials.count(), 1)
        denial = denials.get()
        self.assertEqual(denial.reason_code, "PERMISSION_DENIED")
        self.assertEqual(denial.actor_role, ActorRole.BUSINESS_USER)
        self.assertEqual(denial.scope, Scope.PLATFORM)
        self.assertIsNone(denial.lab_id)
        self.assertEqual(denial.target_type, "")
        self.assertIsNone(denial.target_id)
        self.assertIsNone(denial.before_data)
        self.assertIsNone(denial.after_data)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).exists()
        )

        # Repeating the unauthorized request records one new refusal, never a success query event.
        repeated = self.leader_client.get(cross_lab_url)
        self.assertEqual(repeated.status_code, 404)
        self.assertEqual(denials.count(), 2)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).exists()
        )

        outsider, outsider_client = self.login("b04-outsider")
        outsider_response = outsider_client.get(f"/labs/{self.lab1.pk}/audit/")
        self.assertEqual(outsider_response.status_code, 404)
        outsider_denials = AuditLog.objects.filter(
            action=Action.PROTECTED_ACCESS, result=Result.DENIED, actor_id=outsider.pk,
        )
        self.assertEqual(outsider_denials.count(), 1)
        self.assertEqual(outsider_denials.get().scope, Scope.PLATFORM)
        self.assertIsNone(outsider_denials.get().lab_id)
        self.assertIsNone(outsider_denials.get().target_id)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=outsider.pk).exists()
        )

        business_on_platform = self.leader_client.get(PLATFORM_URL)
        self.assertEqual(business_on_platform.status_code, 403)
        anonymous = Client().get(f"/labs/{self.lab1.pk}/audit/")
        self.assertEqual(anonymous.status_code, 302)

    def test_filters_cursor_pagination_and_safe_output(self):
        now = timezone.now()
        old = self.log(
            lab=self.lab1, actor=self.leader, action=Action.LOGIN,
            occurred_at=now - timedelta(days=2),
        )
        rows = [
            self.log(
                lab=self.lab1, actor=self.leader, action=Action.LOGIN,
                occurred_at=now, detail="must-not-render",
            )
            for _ in range(21)
        ]
        denied = self.log(
            lab=self.lab1, actor=self.member, action=Action.LOGIN, result=Result.DENIED,
            occurred_at=now,
        )
        other_action = self.log(
            lab=self.lab1, actor=self.leader, action=Action.LOGOUT, occurred_at=now,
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
            "cursor": response.context["next_cursor"],
        })
        self.assertEqual([r["id"] for r in page2.context["page_obj"]], [rows[0].pk])

        by_actor = self.leader_client.get(url, {"actor": self.member.username})
        self.assertEqual([r["id"] for r in by_actor.context["page_obj"]], [denied.pk])

        by_time_rows, _ = self.collect_pages(self.leader_client, url, {
            "action": Action.LOGIN,
            "occurred_from": recent_from,
        })
        self.assertEqual(len(by_time_rows), 22)
        self.assertNotIn(old.pk, [r["id"] for r in by_time_rows])
        self.assertEqual(len({r["id"] for r in by_time_rows}), 22)

        queried_before = AuditLog.objects.filter(
            action=Action.AUDIT_QUERIED, actor_id=self.leader.pk,
        ).count()
        invalid = self.leader_client.get(url, {"action": "NOT_AN_ACTION"})
        self.assertEqual(invalid.status_code, 400)
        invalid_time = self.leader_client.get(url, {"occurred_from": "not-a-time"})
        self.assertEqual(invalid_time.status_code, 400)
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).count(),
            queried_before,
        )

    def test_same_timestamp_multi_row_pagination_has_stable_total_order(self):
        base_time = timezone.now() - timedelta(minutes=5)
        seeded = [
            self.log(
                action=Action.LOGOUT, occurred_at=base_time,
                detail=f"same-timestamp-{index}",
            )
            for index in range(25)
        ]
        seeded_ids = [row.pk for row in seeded]

        first = self.platform.get(PLATFORM_URL, {"action": Action.LOGOUT})
        self.assertEqual(first.status_code, 200)
        first_ids = [row["id"] for row in first.context["page_obj"]]
        self.assertEqual(first_ids, sorted(seeded_ids, reverse=True)[:20])
        cursor = first.context["next_cursor"]
        self.assertTrue(cursor)

        newer = self.log(
            action=Action.LOGOUT, occurred_at=base_time + timedelta(minutes=1),
        )
        same_time_higher_pk = self.log(
            action=Action.LOGOUT, occurred_at=base_time,
        )
        second = self.platform.get(PLATFORM_URL, {
            "action": Action.LOGOUT,
            "cursor": cursor,
        })
        self.assertEqual(second.status_code, 200)
        second_ids = [row["id"] for row in second.context["page_obj"]]
        self.assertEqual(second_ids, sorted(seeded_ids, reverse=True)[20:])
        self.assertNotIn(newer.pk, second_ids)
        self.assertNotIn(same_time_higher_pk.pk, second_ids)
        self.assertEqual(set(first_ids) | set(second_ids), set(seeded_ids))
        self.assertFalse(set(first_ids) & set(second_ids))
        self.assertEqual(AuditLog.objects.filter(action=Action.AUDIT_QUERIED).count(), 2)

    def test_delayed_commit_historical_log_and_query_events_do_not_disturb_cursor(self):
        base_time = timezone.now() - timedelta(minutes=10)
        seeded = [
            self.log(
                action=Action.LOGOUT,
                occurred_at=base_time + timedelta(seconds=index),
            )
            for index in range(25)
        ]
        seeded_ids = {row.pk for row in seeded}

        first = self.platform.get(PLATFORM_URL, {"action": Action.LOGOUT})
        self.assertEqual(first.status_code, 200)
        first_ids = [row["id"] for row in first.context["page_obj"]]
        cursor = first.context["next_cursor"]
        self.assertEqual(len(first_ids), 20)
        self.assertTrue(cursor)

        inserted = Event()
        release = Event()

        def delayed_historical_insert():
            database = connections[DEFAULT_DB_ALIAS]
            try:
                with transaction.atomic():
                    delayed = AuditLog.objects.create(
                        actor=self.other_leader,
                        actor_role=ActorRole.PLATFORM_ADMIN,
                        scope=Scope.PLATFORM,
                        lab_id=None,
                        action=Action.LOGOUT,
                        target_type="",
                        target_id=None,
                        result=Result.SUCCESS,
                        source_ip="203.0.113.10",
                        occurred_at=base_time + timedelta(seconds=2, microseconds=500000),
                        request_id=uuid4().hex,
                    )
                    inserted.set()
                    self.assertTrue(release.wait(timeout=10))
                return delayed.pk
            finally:
                database.close()

        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(delayed_historical_insert)
            self.assertTrue(inserted.wait(timeout=10))
            before_commit = self.platform.get(PLATFORM_URL, {
                "action": Action.LOGOUT,
                "cursor": cursor,
            })
            self.assertEqual(before_commit.status_code, 200)
            before_ids = [row["id"] for row in before_commit.context["page_obj"]]
            self.assertEqual(len(before_ids), 5)
            self.assertTrue(set(before_ids).issubset(seeded_ids))
            release.set()
            delayed_id = future.result(timeout=10)

        newer = self.log(
            action=Action.LOGOUT, occurred_at=timezone.now(),
        )
        after_commit = self.platform.get(PLATFORM_URL, {
            "action": Action.LOGOUT,
            "cursor": cursor,
        })
        self.assertEqual(after_commit.status_code, 200)
        after_ids = [row["id"] for row in after_commit.context["page_obj"]]
        self.assertEqual(len(after_ids), 6)
        self.assertIn(delayed_id, after_ids)
        self.assertNotIn(newer.pk, after_ids)
        self.assertNotIn(Action.AUDIT_QUERIED, [row["action"] for row in after_commit.context["page_obj"]])
        self.assertFalse(set(first_ids) & set(after_ids))
        self.assertEqual(set(first_ids) | (set(after_ids) - {delayed_id}), seeded_ids)

    def test_cursor_validation_prevents_tampering_filter_swap_or_scope_bypass(self):
        base_time = timezone.now() - timedelta(minutes=5)
        for index in range(21):
            self.log(
                lab=self.lab1, actor=self.leader, action=Action.LOGIN,
                occurred_at=base_time + timedelta(seconds=index),
            )
        platform_response = self.platform.get(PLATFORM_URL, {"action": Action.LOGIN})
        self.assertEqual(platform_response.status_code, 200)
        platform_cursor = platform_response.context["next_cursor"]
        self.assertTrue(platform_cursor)

        queried_before = AuditLog.objects.filter(
            action=Action.AUDIT_QUERIED, actor_id=self.admin.pk,
        ).count()
        tampered = self.platform.get(PLATFORM_URL, {
            "action": Action.LOGIN,
            "cursor": platform_cursor + "x",
        })
        self.assertEqual(tampered.status_code, 400)
        changed_filter = self.platform.get(PLATFORM_URL, {
            "action": Action.LOGOUT,
            "cursor": platform_cursor,
        })
        self.assertEqual(changed_filter.status_code, 400)
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.admin.pk).count(),
            queried_before,
        )

        lab_url = f"/labs/{self.lab1.pk}/audit/"
        lab_before = AuditLog.objects.filter(
            action=Action.AUDIT_QUERIED, actor_id=self.leader.pk,
        ).count()
        cross_scope = self.leader_client.get(lab_url, {
            "action": Action.LOGIN,
            "cursor": platform_cursor,
        })
        self.assertEqual(cross_scope.status_code, 400)
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).count(),
            lab_before,
        )

        own_first = self.leader_client.get(lab_url, {"action": Action.LOGIN})
        own_cursor = own_first.context["next_cursor"]
        self.assertTrue(own_cursor)
        other_url = f"/labs/{self.lab2.pk}/audit/"
        scope_attempt = self.other_client.get(other_url, {
            "action": Action.LOGIN,
            "cursor": own_cursor,
        })
        # lab2 leader cannot reuse a lab1 cursor even though they are a valid lab2 leader.
        self.assertEqual(scope_attempt.status_code, 400)

    def test_invalid_numeric_filters_return_400_and_username_search_is_preserved(self):
        own = self.log(lab=self.lab1, actor=self.leader, action=Action.LOGIN)
        self.log(lab=self.lab1, actor=self.member, action=Action.LOGIN)
        url = f"/labs/{self.lab1.pk}/audit/"
        queried_before = AuditLog.objects.filter(
            action=Action.AUDIT_QUERIED, actor_id=self.leader.pk,
        ).count()
        bad_ids = ["0", "-1", "+1", "１２３", "²", "9" * 20, str(2**63)]
        for value in bad_ids:
            with self.subTest(value=value):
                response = self.leader_client.get(url, {"actor": value})
                self.assertEqual(response.status_code, 400)
                lab_response = self.platform.get(PLATFORM_URL, {"lab": value})
                self.assertEqual(lab_response.status_code, 400)
        for value in ("abc", "1.5", "1e3"):
            with self.subTest(lab_value=value):
                self.assertEqual(self.platform.get(PLATFORM_URL, {"lab": value}).status_code, 400)
        self.assertEqual(
            AuditLog.objects.filter(action=Action.AUDIT_QUERIED, actor_id=self.leader.pk).count(),
            queried_before,
        )

        numeric = self.leader_client.get(url, {"actor": str(self.leader.pk)})
        self.assertEqual(numeric.status_code, 200)
        self.assertEqual([row["id"] for row in numeric.context["page_obj"]], [own.pk])
        by_username = self.leader_client.get(url, {"actor": "b04-lead"})
        self.assertEqual(by_username.status_code, 200)
        self.assertIn(own.pk, [row["id"] for row in by_username.context["page_obj"]])
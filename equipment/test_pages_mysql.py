from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import Client

from accounts.models import User
from audit.models import AuditLog
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from notice.models import Notification
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase


class EquipmentPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.owner_client = self.login("owner")
        self.other, self.other_client = self.login("other")
        self.member, self.member_client = self.login("member")
        self.outside, self.outside_client = self.login("outside")
        self.lab = Lab.objects.create(name="Lab", created_by=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.owner, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=self.other, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=self.member, role="MEMBER")
        self.root = f"/labs/{self.lab.pk}/equipment/"

    def login(self, name):
        secret = uuid4().hex
        user = User.objects.create_user(username=name, password=secret)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        response = self.post(client, "/login/", username=name, password=secret)
        self.assertEqual(response.status_code, 302)
        return user, client

    def post(self, client, url, **data):
        data["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, data)

    def category(self, requires=True):
        return EquipmentCategory.objects.create(lab=self.lab, name="<laser>", requires_qualification=requires)

    def create_category(self, client, requires="true", **data):
        fields = dict(name="<laser>", description="<script>x</script>", requires_qualification=requires,
                      approval_mode="AUTO", training_requirement="care", reason="needed")
        return self.post(client, self.root + "categories/new/", **(fields | data))

    def test_member_read_xss_and_leader_create(self):
        response = self.create_category(self.owner_client)
        self.assertEqual(response.status_code, 302)
        row = EquipmentCategory.objects.get(lab=self.lab)
        self.assertEqual(response.url, self.root + f"categories/{row.pk}/")
        page = self.member_client.get(response.url)
        self.assertContains(page, "&lt;script&gt;x&lt;/script&gt;")
        self.assertNotContains(page, "<script>x</script>")
        self.assertContains(page, "&lt;laser&gt;")
        self.assertNotContains(page, "编辑普通信息")
        self.assertEqual(self.member_client.get(self.root + "categories/new/").status_code, 403)
        self.assertEqual(self.outside_client.get(response.url).status_code, 404)

    def test_special_category_approval_is_other_leader_only(self):
        response = self.create_category(self.owner_client, requires="false")
        self.assertEqual(response.status_code, 302)
        req = EquipmentPolicyRequest.objects.get()
        self.assertEqual((req.status, req.requested_by_id), ("PENDING", self.owner.pk))
        self.assertFalse(EquipmentCategory.objects.exists())
        listing = self.other_client.get(self.root + "requests/")
        self.assertContains(listing, f"申请 #{req.pk}")
        self.assertNotContains(listing, "<script>x</script>")
        self.assertContains(listing, "新增免资格类别")
        self.assertEqual(set(listing.context["page_obj"][0]), {
            "id", "request_type", "status", "created_at", "requested_by__username",
        })
        self.assertContains(self.other_client.get(response.url), "批准")
        self.assertNotContains(self.owner_client.get(response.url), ">批准</button>")
        self.assertEqual(self.post(self.owner_client, response.url + "approve/").status_code, 403)
        self.assertFalse(EquipmentCategory.objects.exists())
        approved = self.post(self.other_client, response.url + "approve/")
        self.assertEqual(approved.status_code, 302)
        req.refresh_from_db()
        self.assertEqual((req.status, req.reviewed_by_id), ("APPROVED", self.other.pk))
        self.assertTrue(EquipmentCategory.objects.filter(pk=req.target_id, lab=self.lab).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.owner, event_type="EQUIPMENT_POLICY_APPROVED").exists())

    def test_special_equipment_reject_and_cross_lab_requests(self):
        category = self.category(requires=False)
        url = self.root + f"categories/{category.pk}/equipment/new/"
        response = self.post(self.owner_client, url, name="A", asset_code="A1", reason="new")
        self.assertEqual(response.status_code, 302)
        req = EquipmentPolicyRequest.objects.get()
        self.assertEqual(req.target_type, "EQUIPMENT")
        self.assertFalse(Equipment.objects.exists())
        detail = self.other_client.get(response.url)
        self.assertContains(detail, "&lt;laser&gt;")
        self.assertContains(detail, "目标类别")
        self.assertEqual(self.post(self.other_client, response.url + "reject/", reason="invalid").status_code, 302)
        req.refresh_from_db()
        self.assertEqual((req.status, req.review_reason), ("REJECTED", "invalid"))
        foreign = Lab.objects.create(name="Other", created_by=self.outside)
        LabMembership.objects.create(user=self.outside, lab=foreign, role="LEADER")
        cross = f"/labs/{foreign.pk}/equipment/requests/{req.pk}/"
        self.assertEqual(self.outside_client.get(cross).status_code, 404)
        self.assertEqual(self.post(self.outside_client, cross + "approve/").status_code, 404)

    def test_direct_equipment_edit_and_field_whitelist(self):
        category = self.category()
        url = self.root + f"categories/{category.pk}/equipment/new/"
        self.assertEqual(self.post(self.owner_client, url, name="A", asset_code=" A ", reason="ok").status_code, 400)
        self.assertEqual(self.post(self.owner_client, url, name="A", asset_code="A", reason="ok", status="FAULTED").status_code, 400)
        response = self.post(self.owner_client, url, name="A", asset_code="A", reason="ok", location="old")
        self.assertEqual(response.status_code, 302)
        item = Equipment.objects.get()
        self.assertEqual((item.lab_id, item.category_id, item.status), (self.lab.pk, category.pk, "AVAILABLE"))
        edit = response.url + "edit/"
        self.assertEqual(self.post(self.owner_client, edit, name="B", location="new", status="FAULTED").status_code, 400)
        self.assertEqual(self.post(self.owner_client, edit, name="B", location="new").status_code, 302)
        item.refresh_from_db()
        self.assertEqual((item.name, item.location, item.status, item.asset_code), ("B", "new", "AVAILABLE", "A"))

    def test_category_edit_preserves_policy_and_rejects_foreign_object(self):
        category = self.category()
        url = self.root + f"categories/{category.pk}/edit/"
        self.assertEqual(self.post(self.owner_client, url, name="new", description="desc", approval_mode="MANUAL").status_code, 400)
        self.assertEqual(self.post(self.member_client, url, name="new").status_code, 403)
        self.assertEqual(self.post(self.owner_client, url, name="new", description="desc").status_code, 302)
        category.refresh_from_db()
        self.assertEqual((category.name, category.description, category.approval_mode, category.requires_qualification),
                         ("new", "desc", "AUTO", True))
        foreign = Lab.objects.create(name="Foreign", created_by=self.outside)
        foreign_category = EquipmentCategory.objects.create(lab=foreign, name="Foreign")
        cross = self.root + f"categories/{foreign_category.pk}/edit/"
        self.assertEqual(self.owner_client.get(cross).status_code, 404)
        self.assertEqual(self.post(self.owner_client, cross, name="bad").status_code, 404)
        foreign_category.refresh_from_db()
        self.assertEqual(foreign_category.name, "Foreign")

    def test_approval_rejects_extra_fields_and_stale_category_is_invalidated(self):
        category = self.category(requires=False)
        url = self.root + f"categories/{category.pk}/equipment/new/"
        response = self.post(self.owner_client, url, name="A", asset_code="A1", reason="ok")
        req = EquipmentPolicyRequest.objects.get()
        self.assertEqual(self.post(self.other_client, response.url + "approve/", status="APPROVED").status_code, 400)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        category.policy_version += 1
        category.save(update_fields=["policy_version"])
        self.assertEqual(self.post(self.other_client, response.url + "approve/").status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.status, "INVALIDATED")
        self.assertContains(self.other_client.get(response.url), "INVALIDATED")
        self.assertFalse(Equipment.objects.exists())

    def test_pagination_is_stable_and_scoped(self):
        for index in range(21):
            EquipmentCategory.objects.create(lab=self.lab, name=f"Category {index:02d}")
        foreign = Lab.objects.create(name="Foreign", created_by=self.outside)
        EquipmentCategory.objects.create(lab=foreign, name="Foreign category")
        page1 = self.member_client.get(self.root + "categories/")
        page2 = self.member_client.get(self.root + "categories/?page=2")
        self.assertEqual((page1.context["page_obj"].paginator.count, len(page2.context["page_obj"])), (21, 1))
        self.assertNotContains(page1, "Foreign category")
        self.assertNotContains(page2, "Foreign category")

    def test_get_head_read_only_csrf_and_revoked_session(self):
        category = self.category()
        create = self.root + f"categories/{category.pk}/equipment/new/"
        self.assertEqual(self.owner_client.get(create).status_code, 200)
        self.assertEqual(self.owner_client.head(create).status_code, 200)
        before = AuditLog.objects.count()
        self.assertEqual(self.owner_client.post(create, {"name": "A"}).status_code, 403)
        self.assertEqual(Equipment.objects.count(), 0)
        self.assertEqual(AuditLog.objects.count(), before)
        User.objects.filter(pk=self.owner.pk).update(session_version=self.owner.session_version + 1)
        response = self.post(self.owner_client, create, name="A", asset_code="A", reason="ok")
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertFalse(Equipment.objects.exists())

    def test_session_revoked_while_post_waits_on_account_lock(self):
        category = self.category()
        url = self.root + f"categories/{category.pk}/equipment/new/"
        waiting = Event()
        key = self.owner_client.cookies[settings.SESSION_COOKIE_NAME].value
        session_before = Session.objects.values("session_data", "expire_date").get(pk=key)
        def observe(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper() and User._meta.db_table in sql:
                waiting.set()
            return execute(sql, params, many, context)
        def submit():
            try:
                with connection.execute_wrapper(observe):
                    return self.post(self.owner_client, url, name="A", asset_code="A", reason="ok")
            finally:
                connection.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=self.owner.pk)
                future = pool.submit(submit)
                reached = waiting.wait(10)
                if future.done():
                    self.fail(f"Request exited before lock: {future.result().status_code}")
                self.assertTrue(reached)
                user.session_version += 1
                user.save(update_fields=["session_version"])
            response = future.result(timeout=20)
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertFalse(Equipment.objects.exists())
        self.assertFalse(EquipmentPolicyRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(Session.objects.values("session_data", "expire_date").get(pk=key), session_before)

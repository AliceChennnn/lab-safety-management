from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from qualification.models import Qualification, QualificationRequest
from qualification.selectors import qualification_application_action
from notice.models import Notification
from org.models import Lab, LabMembership
from equipment.models import EquipmentCategory
from tests.mysql import BusinessMySQLTestCase


class QualificationPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.owner_client = self.login("owner")
        self.other, self.other_client = self.login("other")
        self.member, self.member_client = self.login("member")
        self.member2, self.member2_client = self.login("member2")
        self.outside, self.outside_client = self.login("outside")
        self.lab = Lab.objects.create(name="光学实验室", created_by=self.owner)
        for user, role in (
            (self.owner, "LEADER"), (self.other, "LEADER"),
            (self.member, "MEMBER"), (self.member2, "MEMBER"),
        ):
            LabMembership.objects.create(lab=self.lab, user=user, role=role)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="激光设备", requires_qualification=True,
        )
        self.root = f"/labs/{self.lab.pk}/"
        self.training_date = (timezone.localdate() - timedelta(days=1)).isoformat()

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

    def apply_data(self, **overrides):
        return {
            "category_id": str(self.category.pk),
            "trainer": "王老师",
            "training_date": self.training_date,
            "training_evidence": "线下签到与操作确认 <script>x</script>",
        } | overrides

    def submit_request(self, client=None, user=None, **overrides):
        client = client or self.member_client
        response = self.post(client, self.root + "qualification-requests/new/",
                             **self.apply_data(**overrides))
        return response

    def test_member_apply_detail_escape_and_leader_approve(self):
        self.assertEqual(self.member_client.get(self.root + "my-qualifications/").status_code, 200)
        response = self.submit_request()
        self.assertEqual(response.status_code, 302)
        request = QualificationRequest.objects.get()
        detail_url = response.url
        self.assertEqual(detail_url, self.root + f"qualification-requests/{request.pk}/")

        own = self.member_client.get(detail_url)
        self.assertContains(own, "待审核")
        self.assertContains(own, "&lt;script&gt;x&lt;/script&gt;")
        self.assertNotContains(own, "<script>x</script>")

        listing = self.other_client.get(self.root + "qualification-requests/")
        self.assertContains(listing, self.member.username)

        approved = self.post(self.other_client, detail_url + "approve/")
        self.assertEqual(approved.status_code, 302)
        request.refresh_from_db()
        self.assertEqual(request.status, QualificationRequest.Status.APPROVED)
        qualification = Qualification.objects.get()
        self.assertEqual((qualification.status, qualification.granted_by_id),
                         ("ACTIVE", self.other.pk))
        self.assertTrue(Notification.objects.filter(
            recipient=self.member, event_type="QUALIFICATION_APPROVED").exists())

        mine = self.member_client.get(self.root + "my-qualifications/")
        self.assertContains(mine, "激光设备")
        detail = self.member_client.get(
            self.root + f"my-qualifications/{qualification.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "线下签到与操作确认")

    def test_pending_progress_and_stale_duplicate_return_to_same_application(self):
        first = self.submit_request()
        self.assertEqual(first.status_code, 302)
        mine = self.member_client.get(self.root + "my-qualifications/")
        self.assertContains(mine, "我的待审资格申请")
        self.assertContains(mine, f'href="{first.url}"')
        self.assertNotContains(mine, "线下签到与操作确认")
        self.assertNotContains(self.member2_client.get(self.root + "my-qualifications/"), first.url)

        new_url = self.root + "qualification-requests/new/"
        category_query = {"category": self.category.pk}
        self.assertContains(self.member_client.get(new_url, category_query), f'href="{first.url}"')
        self.assertNotContains(self.member_client.get(new_url), 'name="training_evidence"')
        other_form = self.member2_client.get(new_url, category_query)
        self.assertEqual(str(other_form.context["form"]["category_id"].value()), str(self.category.pk))

        notices = Notification.objects.count()
        duplicate = self.submit_request(training_evidence="另一段培训说明")
        self.assertRedirects(duplicate, first.url)
        self.assertEqual(Notification.objects.count(), notices)
        self.assertEqual(QualificationRequest.objects.get().training_evidence, self.apply_data()["training_evidence"])

    def test_invalid_application_keeps_progress_input_and_only_applicable_categories(self):
        pending_url = self.submit_request().url
        historical = EquipmentCategory.objects.create(lab=self.lab, name="旧类别", requires_qualification=True)
        historical_url = self.submit_request(category_id=str(historical.pk)).url
        self.assertEqual(self.post(self.other_client, historical_url + "approve/").status_code, 302)
        available = EquipmentCategory.objects.create(lab=self.lab, name="新类别", requires_qualification=True)

        submitted = {"category_id": str(available.pk), "trainer": "", "training_evidence": "保留培训说明"}
        response = self.submit_request(**submitted)
        self.assertContains(response, f'href="{pending_url}"', status_code=400)
        self.assertContains(response, reverse("qualification:my_history"), status_code=400)
        form = response.context["form"]
        self.assertIn("trainer", form.errors)
        self.assertEqual(form["training_evidence"].value(), submitted["training_evidence"])
        self.assertEqual(form["category_id"].value(), str(available.pk))
        self.assertEqual([pk for pk, _ in form.fields["category_id"].choices], [available.pk])
        self.assertEqual(QualificationRequest.objects.count(), 2)
        submitted["trainer"] = "补填的培训老师"
        self.assertEqual(self.submit_request(**submitted).status_code, 302)
        self.assertTrue(QualificationRequest.objects.filter(category=available, status="PENDING").exists())

    def test_qualification_action_tracks_current_membership_pending_first_and_regrant(self):
        def action():
            return qualification_application_action(user_id=self.member.pk, lab_id=self.lab.pk,
                                                    category_id=self.category.pk)

        form_url = reverse("qualification:request_create", args=[self.lab.pk], query={"category": self.category.pk})
        self.assertEqual(action()["url"], form_url)
        first = self.submit_request()
        self.assertEqual(action()["url"], first.url)
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        LabMembership.objects.filter(pk=member.pk).update(
            status="ENDED", active_marker=None, ended_at=timezone.now(), end_reason="LEFT",
        )
        LabMembership.objects.create(lab=self.lab, user=self.member)
        self.assertNotContains(self.member_client.get(self.root + "my-qualifications/"), first.url)
        self.assertEqual(action()["url"], form_url)
        second = self.submit_request()
        self.assertNotEqual(second.url, first.url)
        self.assertEqual(self.post(self.other_client, second.url + "approve/").status_code, 302)
        self.assertNotContains(self.member_client.get(self.root + "my-qualifications/"), second.url)
        self.assertEqual(action()["url"], reverse("qualification:my_history"))
        self.assertIn("负责人", action()["hint"])
        first_form = self.member_client.get(form_url)
        self.assertNotContains(first_form, 'name="training_evidence"')
        self.assertContains(first_form, "重新授予或延长")
        self.assertRedirects(self.submit_request(), reverse("qualification:mine", args=[self.lab.pk]))

    def test_self_approval_blocked_and_member_forbidden(self):
        response = self.submit_request(self.owner_client)
        self.assertEqual(response.status_code, 302)
        request = QualificationRequest.objects.get(requested_by=self.owner)
        url = self.root + f"qualification-requests/{request.pk}/"

        self.assertEqual(self.post(self.owner_client, url + "approve/").status_code, 403)
        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")

        self.assertEqual(self.member_client.get(self.root + "qualification-requests/").status_code, 403)
        self.assertEqual(self.post(self.member_client, url + "approve/").status_code, 403)

        self.assertEqual(self.post(self.other_client, url + "approve/").status_code, 302)
        self.assertEqual(Qualification.objects.filter(membership__user=self.owner).count(), 1)

    def test_applicant_isolation_and_cross_lab_returns_404(self):
        response = self.submit_request()
        url = response.url
        self.assertEqual(self.member2_client.get(url).status_code, 404)

        self.assertEqual(self.outside_client.get(self.root + "my-qualifications/").status_code, 404)
        self.assertEqual(self.outside_client.get(url).status_code, 404)
        self.assertEqual(self.post(self.outside_client, url + "approve/").status_code, 404)

        foreign = Lab.objects.create(name="外实验室", created_by=self.outside)
        LabMembership.objects.create(lab=foreign, user=self.outside, role="LEADER")
        foreign_category = EquipmentCategory.objects.create(
            lab=foreign, name="外室类别", requires_qualification=True)
        before_count = QualificationRequest.objects.count()
        cross = self.post(self.member_client, self.root + "qualification-requests/new/",
                          **self.apply_data(category_id=str(foreign_category.pk)))
        self.assertEqual(cross.status_code, 400)
        self.assertEqual(QualificationRequest.objects.count(), before_count)
        self.assertFalse(
            QualificationRequest.objects.filter(category=foreign_category).exists())

    def test_reject_requires_reason_then_succeeds(self):
        response = self.submit_request()
        url = response.url
        bad = self.post(self.other_client, url + "reject/", review_reason="  ")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(QualificationRequest.objects.get().status, "PENDING")

        rejected = self.post(self.other_client, url + "reject/", review_reason="培训日期存疑")
        self.assertEqual(rejected.status_code, 302)
        request = QualificationRequest.objects.get()
        self.assertEqual((request.status, request.review_reason, request.reviewed_by_id),
                         ("REJECTED", "培训日期存疑", self.other.pk))
        self.assertTrue(Notification.objects.filter(
            recipient=self.member, event_type="QUALIFICATION_REJECTED").exists())

    def test_direct_grant_for_other_member_and_single_leader_self_exception(self):
        grant_url = self.root + "qualifications/grant/"
        membership = LabMembership.objects.get(user=self.member2, lab=self.lab)
        response = self.post(self.owner_client, grant_url, **{
            "beneficiary_membership_id": str(membership.pk),
            "category_id": str(self.category.pk),
            "trainer": "李老师", "training_date": self.training_date,
            "training_evidence": "现场考核通过",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Qualification.objects.filter(
            membership=membership, granted_by=self.owner).exists())

        owner_membership = LabMembership.objects.get(user=self.owner, lab=self.lab)
        self.assertEqual(self.post(self.owner_client, grant_url, **{
            "beneficiary_membership_id": str(owner_membership.pk),
            "category_id": str(self.category.pk),
            "trainer": "李老师", "training_date": self.training_date,
            "training_evidence": "自授尝试",
        }).status_code, 403)
        self.assertEqual(self.member_client.get(grant_url).status_code, 403)

        solo_lab = Lab.objects.create(name="单人实验室", created_by=self.owner)
        solo_membership = LabMembership.objects.create(
            lab=solo_lab, user=self.owner, role="LEADER")
        solo_category = EquipmentCategory.objects.create(
            lab=solo_lab, name="独立设备", requires_qualification=True)
        solo_url = f"/labs/{solo_lab.pk}/qualifications/grant/"
        self.assertEqual(self.owner_client.get(solo_url).status_code, 200)
        solo_response = self.post(self.owner_client, solo_url, **{
            "beneficiary_membership_id": str(solo_membership.pk),
            "category_id": str(solo_category.pk),
            "trainer": "外部讲师", "training_date": self.training_date,
            "training_evidence": "唯一负责人例外自授确认",
        })
        self.assertEqual(solo_response.status_code, 302)
        self.assertTrue(Qualification.objects.filter(
            membership=solo_membership, category=solo_category).exists())

    def test_invalid_training_date_and_extra_fields_do_not_write(self):
        response = self.submit_request(training_date="2099-01-01")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(QualificationRequest.objects.exists())

        response = self.submit_request(status="APPROVED")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(QualificationRequest.objects.exists())

    def test_history_is_summary_only(self):
        response = self.submit_request()
        self.post(self.other_client, response.url + "approve/")
        history = self.member_client.get("/me/history/qualifications/")
        self.assertEqual(history.status_code, 200)
        self.assertContains(history, "激光设备")
        self.assertNotContains(history, "线下签到与操作确认")
        self.assertNotContains(history, "王老师")

    def test_exit_and_rejoin_does_not_restore_old_request_detail(self):
        response = self.submit_request()
        old_url = response.url
        # Close the first request so a new-membership first request is allowed.
        rejected = self.post(
            self.other_client, old_url + "reject/", review_reason="培训日期存疑")
        self.assertEqual(rejected.status_code, 302)
        self.assertEqual(self.member_client.get(old_url).status_code, 200)

        old_membership = LabMembership.objects.get(user=self.member, lab=self.lab)
        old_membership.status = LabMembership.Status.ENDED
        old_membership.active_marker = None
        old_membership.ended_at = timezone.now()
        old_membership.end_reason = "LEFT"
        old_membership.save()

        # Ended membership has no page access at all.
        ended_response = self.member_client.get(old_url)
        self.assertEqual(ended_response.status_code, 404)
        self.assertNotContains(
            ended_response, "线下签到与操作确认", status_code=404)

        # Rejoin creates a new membership row; the unchanged account id must not
        # rebind the old request to the new membership.
        new_membership = LabMembership.objects.create(
            lab=self.lab, user=self.member, role=LabMembership.Role.MEMBER)
        rejoined_response = self.member_client.get(old_url)
        self.assertEqual(rejoined_response.status_code, 404)
        self.assertNotContains(
            rejoined_response, "培训日期存疑", status_code=404)

        new_response = self.submit_request()
        self.assertEqual(new_response.status_code, 302)
        new_url = new_response.url
        self.assertNotEqual(new_url, old_url)
        self.assertEqual(self.member_client.get(new_url).status_code, 200)
        new_request = QualificationRequest.objects.get(pk=new_url.rstrip("/").split("/")[-1])
        self.assertEqual(new_request.beneficiary_membership_id, new_membership.pk)

        # Current leaders retain approval-duty read access to processed history.
        self.assertEqual(self.other_client.get(old_url).status_code, 200)
        self.assertEqual(self.other_client.get(new_url).status_code, 200)

    def test_demoted_leader_loses_lab_wide_access_but_keeps_own_request(self):
        response = self.submit_request()
        member_url = response.url
        self.assertEqual(
            self.post(self.other_client, member_url + "reject/",
                      review_reason="培训日期存疑").status_code, 302)
        self.assertEqual(self.other_client.get(member_url).status_code, 200)

        other_membership = LabMembership.objects.get(user=self.other, lab=self.lab)
        other_membership.role = LabMembership.Role.MEMBER
        other_membership.save(update_fields=["role"])

        # Demotion removes approval-duty access to another member's request,
        # including the already processed historical request.
        self.assertEqual(self.other_client.get(member_url).status_code, 404)

        # The demoted account's own current-membership request stays visible.
        own_response = self.submit_request(client=self.other_client)
        self.assertEqual(own_response.status_code, 302)
        self.assertEqual(self.other_client.get(own_response.url).status_code, 200)
        self.assertEqual(self.other_client.get(member_url).status_code, 404)

    def test_csrf_get_only_anonymous_and_revoked_session(self):
        response = self.submit_request()
        url = response.url

        bare = self.member_client.post(
            self.root + "qualification-requests/new/", self.apply_data())
        self.assertEqual(bare.status_code, 403)
        self.assertEqual(self.member_client.get(url + "approve/").status_code, 405)

        anonymous = Client()
        self.assertRedirects(
            anonymous.get(self.root + "my-qualifications/"), "/login/",
            fetch_redirect_response=False)

        User.objects.filter(pk=self.other.pk).update(
            session_version=self.other.session_version + 1)
        revoked = self.post(self.other_client, url + "approve/")
        self.assertRedirects(revoked, "/login/", fetch_redirect_response=False)
        self.assertEqual(QualificationRequest.objects.get().status, "PENDING")

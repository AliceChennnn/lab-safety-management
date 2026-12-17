from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from django.db import connections
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from common.context import RequestContext
from common.exceptions import ResourceConflict
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from workflows.reservation import submit_reservation


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ConcurrentAuditedReservationTests(BusinessMySQLTestCase):
    def login(self, username):
        password = uuid4().hex
        user = User.objects.create_user(username=username, password=password)
        logged_in = authenticate_login(
            username=username, password=password, expected_type="BUSINESS",
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return user, RequestContext(user.pk, logged_in.session_key, uuid4().hex, None)

    def test_conflicting_real_sessions_only_commit_one_booking_and_one_audit(self):
        first_user, first_context = self.login("first-c13")
        second_user, second_context = self.login("second-c13")
        lab = Lab.objects.create(name="C13 preview", created_by=first_user)
        category = EquipmentCategory.objects.create(lab=lab, name="C13", requires_qualification=False)
        equipment = Equipment.objects.create(
            lab=lab, category=category, name="C13 meter", asset_code="C13-PR38",
        )
        for user in (first_user, second_user):
            LabMembership.objects.create(user=user, lab=lab)
        start = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        rendezvous = Barrier(2)

        def book(ctx):
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                rendezvous.wait(timeout=10)
                try:
                    result = submit_reservation(
                        request_ctx=ctx, lab_id=lab.pk, equipment_id=equipment.pk,
                        start_at=start, end_at=start + timedelta(hours=1),
                    )
                except ResourceConflict:
                    return connection_id, None
                return connection_id, result.pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = [executor.submit(book, ctx) for ctx in (first_context, second_context)]
            first, second = [attempt.result(timeout=20) for attempt in attempts]
        self.assertNotEqual(first[0], second[0])
        winner = Reservation.objects.get()
        self.assertEqual(winner.status, Reservation.Status.APPROVED)
        self.assertCountEqual([first[1], second[1]], [winner.pk, None])
        self.assertEqual(ReservationSlot.objects.filter(reservation=winner).count(), 2)
        events = AuditLog.objects.filter(action="RESERVATION_SUBMITTED")
        audit = events.get(result=Result.SUCCESS)
        self.assertEqual((audit.actor_id, audit.lab_id, audit.target_id), (winner.membership.user_id, lab.pk, winner.pk))
        self.assertEqual(audit.after_data, {"status": "APPROVED", "approval_method": "AUTO"})
        denial = events.get(result=Result.DENIED)
        other_actor = ({first_context.actor_id, second_context.actor_id} - {audit.actor_id}).pop()
        self.assertEqual((denial.actor_id, denial.reason_code, denial.lab_id, denial.target_id),
                         (other_actor, "RESERVATION_CONFLICT", None, None))

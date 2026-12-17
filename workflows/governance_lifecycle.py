"""Lock and synchronize only the records in the authorized ORG transition."""
from django.utils import timezone

from audit.services import Action
from common.context import system_context
from common.enums import Scope
from common.exceptions import ServiceUnavailable
from equipment import lifecycle as policies
from equipment.models import Equipment, EquipmentPolicyRequest
from fault.models import ActiveFault, FaultReport
from fault.services import close_fault_for_lab_dissolution
from leave.models import LeaveRequest
from org import governance
from org.models import LabJoinRequest
from qualification.lifecycle import expire_membership_qualifications
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import list_unstarted_reservation_ids
from reservation.validation import START_GRACE_PERIOD
from usage.models import ActiveUsage

from . import governance_events as events
from .leave_events import expire_leaves, reservation_events


def _pending_policies(lab_id):
    return EquipmentPolicyRequest.objects.filter(lab_id=lab_id, status="PENDING")


def dissolution_users(lab_id):
    # Requests can belong to former members. Plan these locks before Session.
    return set(_pending_policies(lab_id).values_list("requested_by_id", flat=True)) | set(
        LabJoinRequest.objects.filter(lab_id=lab_id, status="PENDING").values_list("applicant_id", flat=True)
    )


def _locked_ids(rows):
    return list(rows.select_for_update().order_by("pk").values_list("pk", flat=True))


class Lifecycle:
    def __init__(self, scope, member, action):
        self.lab_id = scope.lab.pk
        self.member = member
        self.members = scope.members if member is None else {member.pk: member}
        self.deadlines = set()
        self.leaves = {}
        self.bookings = {pk: {} for pk in self.members}
        if action == Action.LAB_LEADER_APPOINTED:
            return
        pending = _pending_policies(self.lab_id)
        if member is not None:
            pending = pending.filter(requested_by_id=member.user_id)
        _locked_ids(pending)
        if action == Action.LAB_LEADER_REMOVED:
            return
        if member is None:
            self.pending_joins = list(LabJoinRequest.objects.select_for_update().filter(
                lab_id=self.lab_id, status="PENDING",
            ).order_by("pk"))
            devices = list(Equipment.objects.select_for_update().filter(
                lab_id=self.lab_id,
            ).order_by("pk").values_list("pk", "booking_open"))
            self.device_ids = [pk for pk, _ in devices]
            self.open_devices = [pk for pk, opened in devices if opened]
            self.open_faults = list(FaultReport.objects.select_for_update().filter(
                equipment__lab_id=self.lab_id, status__in=FaultReport.OPEN_STATUSES,
            ).order_by("equipment_id", "pk").values_list("equipment_id", "pk"))
            _locked_ids(ActiveFault.objects.filter(equipment__lab_id=self.lab_id))
            _locked_ids(ActiveUsage.objects.filter(equipment__lab_id=self.lab_id))
        else:
            _locked_ids(ActiveUsage.objects.filter(usage__reservation__membership=member))
        _locked_ids(QualificationRequest.objects.filter(
            beneficiary_membership_id__in=self.members, status="PENDING",
        ))
        grants = Qualification.objects.select_for_update().filter(
            membership_id__in=self.members, status="ACTIVE",
        ).order_by("pk")
        self.deadlines.update(t for t in grants.values_list("expires_at", flat=True) if t is not None)
        leaves = LeaveRequest.objects.select_for_update().filter(
            membership__lab_id=self.lab_id, status__in=("PENDING", "APPROVED"),
        )
        if member is not None:
            leaves = leaves.filter(membership=member)
        for row in leaves.order_by("pk"):
            if row.membership_id not in self.members:
                raise ServiceUnavailable()
            self.leaves[row.pk] = (row.status, self.members[row.membership_id].user_id)
            self.deadlines.add(row.start_at if row.status == "PENDING" else row.effective_end_at)
        ids = list_unstarted_reservation_ids(lab_id=self.lab_id, membership_id=member.pk if member else None)
        rows = Reservation.objects.select_for_update().filter(
            membership__lab_id=self.lab_id, status__in=("PENDING", "APPROVED"),
        )
        if member is not None:
            rows = rows.filter(membership=member)
        locked = list(rows.order_by("pk"))
        if [row.pk for row in locked] != ids:
            raise ServiceUnavailable()
        for row in locked:
            if row.membership_id not in self.members:
                raise ServiceUnavailable()
            self.bookings[row.membership_id][row.pk] = row.status
            self.deadlines.add(row.start_at if row.status == "PENDING" else row.start_at + START_GRACE_PERIOD)
        _locked_ids(ReservationSlot.objects.filter(reservation_id__in=ids))

    def expire(self, now):
        ctx = system_context(scope=Scope.LAB, lab_id=self.lab_id, now=now, event_key="governance_due")
        for m in self.members.values():
            ids = expire_membership_qualifications(ctx=ctx, membership_id=m.pk)
            events.qualification_events(ctx, m, Action.QUALIFICATION_EXPIRED, ids)
            snapshot = self.bookings[m.pk]
            for pk in reservation_events(ctx, m, snapshot, expire=True):
                del snapshot[pk]
        if self.leaves:
            before = {pk: status for pk, (status, _) in self.leaves.items()}
            for pk in expire_leaves(ctx, before):
                del self.leaves[pk]

    def decision_time(self, now):
        # Every additional pass must cross a distinct locked deadline.
        for _ in range(len(self.deadlines) + 1):
            self.expire(now)
            sampled = timezone.now()
            if sampled < now:
                raise ServiceUnavailable()
            if not any(now < deadline <= sampled for deadline in self.deadlines):
                return sampled
            now = sampled
        raise ServiceUnavailable()

    def _close_faults(self, ctx):
        # FAULT owns marker validation and the single FAULT_CLOSED audit.
        closed = []
        for device_id in self.device_ids:
            fault_id = close_fault_for_lab_dissolution(equipment_id=device_id, ctx=ctx)
            if fault_id is not None:
                if type(fault_id) is not int:
                    raise ServiceUnavailable()
                closed.append((device_id, fault_id))
        if closed != self.open_faults:
            raise ServiceUnavailable()

    def revoke(self, ctx, reason, locked_users):
        for member in self.members.values():
            events.revoke_member(ctx, member, reason)
            events.cancel_reservations(ctx, member, self.bookings[member.pk], reason)
        events.terminate_leaves(ctx, self.member, self.leaves, reason)
        if self.member is None:
            ids = policies.invalidate_dissolved_lab_requests(ctx=ctx, lab_id=self.lab_id)
            events.policy_events(ctx, ids, locked_users.keys())
            governance._invalidate_joins(ctx, self.pending_joins, locked_users)
            for row in self.pending_joins:
                events.success(ctx, Action.LAB_JOIN_INVALIDATED, "LAB_JOIN_REQUEST", row.pk,
                               {"status": "PENDING"}, {"status": "INVALIDATED", "invalidated_reason": reason})
                events.deliver(ctx, "LAB_JOIN_INVALIDATED", "LAB_JOIN_REQUEST", row.pk,
                               {row.applicant_id}, "2:invalidated")
            self._close_faults(ctx)
            closed = policies.close_dissolved_lab_booking(ctx=ctx, lab_id=self.lab_id)
            if closed != self.open_devices:
                raise ServiceUnavailable()

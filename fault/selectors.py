from datetime import datetime

from django.db.models import F, Q
from django.utils.timezone import is_aware

from accounts.models import User
from audit.models import AuditLog, Result
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable
from reservation.models import Reservation
from reservation.validation import START_GRACE_PERIOD
from usage.models import UsageAnomaly, UsageRecord

from .models import FaultBookingRecovery, FaultReport


def local_fault_reports(lab_id):
    return FaultReport.objects.filter(
        equipment__lab_id=lab_id,
        equipment__category__lab_id=lab_id,
        reporter__lab_id=lab_id,
    ).select_related("equipment")


def current_fault_detail(membership, fault_id, *, manage=False):
    """Read an existing report under the current lab detail scope."""
    rows = local_fault_reports(membership.lab_id)
    if not manage:
        rows = rows.filter(reporter=membership)
    item = rows.filter(pk=fault_id).first() if 0 < fault_id < 2**63 else None
    if item is None:
        raise ResourceNotFound()
    return item


def get_open_fault(equipment_id: int) -> FaultReport | None:
    """Look up the open fault for equipment already scoped by the caller."""
    if type(equipment_id) is not int or not 0 < equipment_id < 2**63:
        raise InvalidInput()

    # Observe both ends in one query. A missing marker must not hide an open
    # report, and a marker on the wrong device makes both sides unreliable.
    relevant = FaultReport.objects.filter(
        Q(active_marker__equipment_id=equipment_id)
        | Q(equipment_id=equipment_id, status__in=FaultReport.OPEN_STATUSES)
        | Q(equipment_id=equipment_id, active_marker__isnull=False),
    ).annotate(marked_equipment_id=F("active_marker__equipment_id"))
    reports = list(relevant[:2])
    if not reports:
        return None
    fault = reports[0]
    if (len(reports) != 1 or fault.equipment_id != equipment_id
            or fault.marked_equipment_id != equipment_id or fault.status not in FaultReport.OPEN_STATUSES):
        raise ServiceUnavailable()
    return fault


def get_booking_recovery_in_lab(*, lab_id: int, fault_id: int, recovery_id: int) -> FaultBookingRecovery:
    """Bind all three identifiers to a stored recovery in the caller's authorized lab."""
    if any(type(value) is not int or not 0 < value < 2**63 for value in (lab_id, fault_id, recovery_id)):
        raise InvalidInput()

    try:
        return FaultBookingRecovery.objects.select_related("fault__equipment").get(
            pk=recovery_id, fault_id=fault_id,
            fault__equipment__lab_id=lab_id, fault__equipment__category__lab_id=lab_id,
        )
    except FaultBookingRecovery.DoesNotExist:
        raise ResourceNotFound() from None


def _dismissal_fault(*, lab_id: int, fault_id: int) -> FaultReport:
    if any(type(value) is not int or not 0 < value < 2**63 for value in (lab_id, fault_id)):
        raise InvalidInput()
    fault = FaultReport.objects.select_related("reporter").filter(
        pk=fault_id, equipment__lab_id=lab_id, equipment__category__lab_id=lab_id,
        reporter__lab_id=lab_id, reporter__user__account_type=User.AccountType.BUSINESS,
    ).first()
    if fault is None:
        raise ResourceNotFound()
    return fault


def _first_report_anomaly_owner(*, lab_id: int, fault: FaultReport) -> int | None:
    original_audits = AuditLog.objects.filter(
        scope=Scope.LAB, lab_id=lab_id, result=Result.SUCCESS, reason_code="", before_data__isnull=True,
        occurred_at=fault.reported_at, actor_id=fault.reporter.user_id,
    )
    reports = list(original_audits.filter(
        action="FAULT_REPORTED", target_type="FAULT_REPORT", target_id=fault.pk,
        actor_role__in=(ActorRole.MEMBER, ActorRole.LEADER),
        after_data={"status": FaultReport.Status.REPORTED, "occurrence_stage": fault.occurrence_stage},
    ).values_list("request_id", "actor_role")[:2])
    if len(reports) != 1:
        return None
    request_id, actor_role = reports[0]
    usage_ids = original_audits.filter(
        request_id=request_id, actor_role=actor_role, action="USAGE_ANOMALY_MARKED", target_type="USAGE_RECORD",
        after_data={"anomaly_type": UsageAnomaly.Type.EQUIPMENT_FAULT},
    ).values("target_id")
    owners = list(UsageAnomaly.objects.filter(
        usage_id__in=usage_ids, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
        occurred_at=fault.reported_at, detected_at=fault.reported_at,
        usage__reservation__equipment_id=fault.equipment_id,
        usage__reservation__membership__lab_id=lab_id,
        usage__reservation__membership__user__account_type=User.AccountType.BUSINESS,
    ).values_list("usage__reservation__membership__user_id", flat=True)[:2])
    # A first report can mark at most one actual occupation.
    return owners[0] if len(owners) == 1 else None


def _dismissal_subject_ids(*, lab_id: int, fault: FaultReport) -> set[int]:
    subjects = {fault.reporter.user_id}
    if fault.usage_id is not None:
        linked_owner = UsageRecord.objects.filter(
            pk=fault.usage_id, reservation__equipment_id=fault.equipment_id,
            reservation__membership__lab_id=lab_id,
            reservation__membership__user__account_type=User.AccountType.BUSINESS,
        ).values_list("reservation__membership__user_id", flat=True).first()
        if linked_owner is not None:
            subjects.add(linked_owner)
    anomaly_owner = _first_report_anomaly_owner(lab_id=lab_id, fault=fault)
    if anomaly_owner is not None:
        subjects.add(anomaly_owner)
    return subjects


def get_fault_dismissal_subject_ids(*, lab_id: int, fault_id: int) -> tuple[int, ...]:
    """Resolve the time-independent subjects for the dismissal workflow's lock plan."""
    fault = _dismissal_fault(lab_id=lab_id, fault_id=fault_id)
    return tuple(sorted(_dismissal_subject_ids(lab_id=lab_id, fault=fault)))


def get_fault_dismissal_recipient_ids(*, lab_id: int, fault_id: int, now: datetime) -> tuple[int, ...]:
    """Resolve first-delivery recipients at the dismissal decision in the caller's locked transaction.

    This lookup works before or after saving the close. It does not resolve historical replays.
    """
    if not isinstance(now, datetime) or not is_aware(now):
        raise InvalidInput()
    fault = _dismissal_fault(lab_id=lab_id, fault_id=fault_id)
    subjects = _dismissal_subject_ids(lab_id=lab_id, fault=fault)
    reservation_owners = Reservation.objects.filter(
        Q(status=Reservation.Status.PENDING, start_at__gt=now)
        | Q(status=Reservation.Status.APPROVED, start_at__gt=now - START_GRACE_PERIOD),
        equipment_id=fault.equipment_id, membership__lab_id=lab_id,
        membership__user__account_type=User.AccountType.BUSINESS,
    ).values_list("membership__user_id", flat=True)
    return tuple(sorted(subjects.union(reservation_owners)))

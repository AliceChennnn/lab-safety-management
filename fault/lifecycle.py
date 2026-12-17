"""Internal FAULT lifecycle persistence for a caller-owned business transaction."""

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from equipment.models import Equipment
from equipment.services import (
    archive_scrapped_equipment,
    complete_equipment_repair,
    confirm_equipment_fault,
    dismiss_equipment_fault,
    reopen_equipment_booking,
)
from org.permissions import require_lab_leader
from reservation.selectors import list_unstarted_reservation_ids

from .models import ActiveFault, FaultBookingRecovery, FaultReport


def _lock_target(*, ctx, equipment_id, fault_id):
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
        raise AccessDenied()
    if any(type(value) is not int or not 0 < value < 2**63
           for value in (ctx.lab_id, ctx.actor_id, equipment_id, fault_id)):
        raise InvalidInput()
    require_lab_leader(ctx.actor_id, ctx.lab_id)
    equipment_scope = Equipment.objects.filter(
        pk=equipment_id, lab_id=ctx.lab_id, category__lab_id=ctx.lab_id,
    )
    fault_scope = FaultReport.objects.filter(
        pk=fault_id, equipment_id=equipment_id, reporter__lab_id=ctx.lab_id,
        equipment__lab_id=ctx.lab_id, equipment__category__lab_id=ctx.lab_id,
    )
    # Resolve the scope before a primary-key locking read can touch another lab's row.
    if not equipment_scope.exists() or not fault_scope.exists():
        raise ResourceNotFound()
    equipment = equipment_scope.select_for_update(of=("self",)).first()
    if equipment is None:
        raise ResourceNotFound()
    fault = fault_scope.select_for_update(of=("self",)).first()
    if fault is None:
        raise ResourceNotFound()
    return equipment, fault


def _has_confirmed_fact(fault, now):
    return (
        fault.confirmed_by_id is not None
        and fault.confirmed_at is not None
        and fault.reported_at <= fault.confirmed_at <= now
    )


def _lock_open_marker(*, ctx, equipment, fault, expected_status):
    if expected_status == FaultReport.Status.CONFIRMED:
        history_matches = _has_confirmed_fact(fault, ctx.now)
    else:
        history_matches = (
            fault.confirmed_by_id is None and fault.confirmed_at is None and fault.reported_at <= ctx.now
        )
    if (fault.status != expected_status or fault.closed_at is not None or fault.closed_by_id is not None
            or not history_matches or FaultBookingRecovery.objects.filter(fault_id=fault.pk).exists()):
        raise StateConflict("当前故障状态不允许此操作。")
    marker = ActiveFault.objects.select_for_update().filter(
        equipment_id=equipment.pk, fault_id=fault.pk,
    ).first()
    if marker is None:
        raise StateConflict("缺少对应的开放故障标记。")
    return marker


def _note(note):
    if not isinstance(note, str):
        raise InvalidInput()
    note = note.strip()
    if not 0 < len(note) <= 500:
        raise InvalidInput("故障处理说明须包含 1～500 个字符。")
    return note


def _close_fault(*, ctx, fault, marker, status, note):
    fault.status = status
    fault.closed_by_id = ctx.actor_id
    fault.closed_at = ctx.now
    fault.closure_note = note
    fault.save(update_fields=("status", "closed_by", "closed_at", "closure_note"))
    marker.delete()


def confirm_fault_report(
    *, ctx: OperationContext, equipment_id: int, fault_id: int, confirmation_note: str,
) -> FaultReport:
    """Confirm the currently reported fault and stop booking in the caller's savepoint.

    The caller revalidates Session under locks and owns reservation cancellation,
    the business audit, and required notifications and publication.
    """
    with business_savepoint():
        equipment, fault = _lock_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
        note = _note(confirmation_note)
        _lock_open_marker(ctx=ctx, equipment=equipment, fault=fault, expected_status=FaultReport.Status.REPORTED)
        fault.status = FaultReport.Status.CONFIRMED
        fault.confirmed_by_id = ctx.actor_id
        fault.confirmed_at = ctx.now
        fault.confirmation_note = note
        fault.save(update_fields=("status", "confirmed_by", "confirmed_at", "confirmation_note"))
        changed = confirm_equipment_fault(ctx=ctx, equipment_id=equipment.pk, fault_id=fault.pk)
        if changed != equipment.pk:
            raise StateConflict("确认故障须对应本次设备停用。")
        return fault


def dismiss_fault_report(
    *, ctx: OperationContext, equipment_id: int, fault_id: int, closure_note: str,
) -> FaultReport:
    """Dismiss a reported fault while preserving reservations and keeping booking closed."""
    with business_savepoint():
        equipment, fault = _lock_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
        note = _note(closure_note)
        marker = _lock_open_marker(
            ctx=ctx, equipment=equipment, fault=fault, expected_status=FaultReport.Status.REPORTED,
        )
        _close_fault(ctx=ctx, fault=fault, marker=marker, status=FaultReport.Status.DISMISSED, note=note)
        changed = dismiss_equipment_fault(ctx=ctx, equipment_id=equipment.pk, fault_id=fault.pk)
        if changed != equipment.pk:
            raise StateConflict("误报关闭须对应本次设备健康状态变化。")
        return fault


def scrap_fault_report(
    *, ctx: OperationContext, equipment_id: int, fault_id: int, closure_note: str,
) -> FaultReport:
    """Close a confirmed fault as scrapped after pending reservations are processed."""
    with business_savepoint():
        equipment, fault = _lock_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
        note = _note(closure_note)
        marker = _lock_open_marker(
            ctx=ctx, equipment=equipment, fault=fault, expected_status=FaultReport.Status.CONFIRMED,
        )
        if list_unstarted_reservation_ids(lab_id=ctx.lab_id, equipment_id=equipment.pk):
            raise StateConflict("须先处理未执行预约才可报废归档。")
        _close_fault(ctx=ctx, fault=fault, marker=marker, status=FaultReport.Status.SCRAPPED, note=note)
        changed = archive_scrapped_equipment(ctx=ctx, equipment_id=equipment.pk, fault_id=fault.pk)
        if changed != equipment.pk:
            raise StateConflict("报废须对应本次设备归档。")
        return fault


def _record_actual_reopening(*, ctx, equipment, fault, with_repair):
    previous = FaultBookingRecovery.objects.select_for_update().filter(fault_id=fault.pk).first()
    if previous is not None and not equipment.booking_open:
        raise StateConflict("本次故障已记录过恢复开放。")

    changed = reopen_equipment_booking(ctx=ctx, equipment_id=equipment.pk, fault_id=fault.pk)
    if changed is None:
        if previous is None:
            raise StateConflict("设备已开放，但无对应的故障恢复记录。")
        return None
    if changed != equipment.pk or previous is not None:
        raise ServiceUnavailable()
    return FaultBookingRecovery.objects.create(
        fault=fault, reopened_by_id=ctx.actor_id, reopened_at=ctx.now, with_repair=with_repair,
    )


def complete_fault_repair(
    *, ctx: OperationContext, equipment_id: int, fault_id: int, closure_note: str,
    reopen_booking: bool = False,
) -> FaultBookingRecovery | None:
    """Resolve a confirmed fault and optionally reopen in that same operation.

    The caller locks the User, Session and relevant rows before sampling ctx.now
    and revalidates the Session. It writes required business audit and publication
    in the same caller-owned savepoint. A repair without reopening returns None.
    """
    with business_savepoint():
        if type(reopen_booking) is not bool:
            raise InvalidInput()
        equipment, fault = _lock_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
        note = _note(closure_note)
        marker = _lock_open_marker(
            ctx=ctx, equipment=equipment, fault=fault, expected_status=FaultReport.Status.CONFIRMED,
        )
        _close_fault(ctx=ctx, fault=fault, marker=marker, status=FaultReport.Status.RESOLVED, note=note)
        changed = complete_equipment_repair(ctx=ctx, equipment_id=equipment.pk, fault_id=fault.pk)
        if changed != equipment.pk:
            raise StateConflict("维修须对应本次设备健康状态变化。")
        if reopen_booking:
            return _record_actual_reopening(ctx=ctx, equipment=equipment, fault=fault, with_repair=True)
        return None


def reopen_fault_booking(
    *, ctx: OperationContext, equipment_id: int, fault_id: int,
) -> FaultBookingRecovery | None:
    """Reopen booking after a separate repair or a dismissed fault.

    The caller owns Session revalidation and required audit/publication as in
    complete_fault_repair. An already-open device with matching history is a no-op.
    """
    with business_savepoint():
        equipment, fault = _lock_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
        if (fault.status not in (FaultReport.Status.RESOLVED, FaultReport.Status.DISMISSED)
                or fault.closed_by_id is None or fault.closed_at is None
                or not fault.reported_at <= fault.closed_at <= ctx.now
                or (fault.status == FaultReport.Status.RESOLVED
                    and not _has_confirmed_fact(fault, fault.closed_at))):
            raise StateConflict("须先关闭故障才可恢复开放。")
        return _record_actual_reopening(ctx=ctx, equipment=equipment, fault=fault, with_repair=False)

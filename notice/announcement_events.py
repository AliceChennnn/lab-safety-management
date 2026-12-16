"""C02 event contracts and available bindings. No personal notification payloads."""
from common.context import OperationContext
from common.enums import ActorRole, Scope
from equipment.models import Equipment
from equipment.selectors import get_equipment_in_lab
from common.exceptions import ResourceNotFound
from fault.models import FaultBookingRecovery, FaultReport
from fault.selectors import get_booking_recovery_in_lab, get_open_fault
from usage.selectors import get_active_usage
from org.permissions import require_lab_leader


class AnnouncementEventConflict(RuntimeError):
    """A required system announcement cannot be bound to the claimed event."""


_TEMPLATES = {
    "FAULT_CONFIRMED": ("设备故障确认", "设备 #{equipment_id}（{name}）已确认故障，暂停使用和预约。"),
    "REPAIR_COMPLETED": ("设备维修完成", "设备 #{equipment_id}（{name}）已完成维修，暂未开放预约。"),
    "BOOKING_REOPENED": ("设备恢复预约", "设备 #{equipment_id}（{name}）已恢复开放预约。"),
    "REPAIR_AND_REOPEN": ("设备维修完成并恢复预约", "设备 #{equipment_id}（{name}）已完成维修，已恢复开放预约。"),
}


_RECOVERY_EVENTS = {"BOOKING_REOPENED", "REPAIR_AND_REOPEN"}


def incompatible_keys(fault_id, event_type):
    """Combined and separate announcements are mutually exclusive for one fault."""
    if event_type == "REPAIR_AND_REOPEN":
        others = ("repair_completed", "booking_reopened")
    elif event_type in ("REPAIR_COMPLETED", "BOOKING_REOPENED"):
        others = ("repair_and_reopen",)
    else:
        others = ()
    return tuple(f"fault:{fault_id}:1:{other}" for other in others)


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _contract(lab_id, event_type, event_key, data, ctx):
    if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
            or not _valid_id(lab_id) or lab_id != ctx.lab_id or ctx.actor_role is not ActorRole.LEADER
            or not isinstance(event_type, str) or event_type not in _TEMPLATES
            or type(data) is not dict):
        raise AnnouncementEventConflict("Invalid announcement scope or event.")
    required = {"fault_id", "recovery_id"} if event_type in _RECOVERY_EVENTS else {"fault_id"}
    if set(data) != required or not all(_valid_id(value) for value in data.values()):
        raise AnnouncementEventConflict("Invalid announcement scope or event.")
    # A fault can be confirmed and resolved only once. Bind purpose and occurrence.
    expected = f"fault:{data['fault_id']}:1:{event_type.lower()}"
    if event_key != expected or ctx.event_key != expected:
        raise AnnouncementEventConflict("Invalid fault announcement key.")


def fault_message(*, lab_id, event_type, event_key, data, ctx):
    _contract(lab_id, event_type, event_key, data, ctx)
    require_lab_leader(ctx.actor_id, lab_id)
    fault = FaultReport.objects.filter(
        pk=data["fault_id"], equipment__lab_id=lab_id, equipment__category__lab_id=lab_id, reporter__lab_id=lab_id,
    ).only("equipment_id", "status", "reported_at", "confirmed_by_id", "confirmed_at",
           "closed_by_id", "closed_at").first()
    if fault is None:
        raise AnnouncementEventConflict("Missing fault in this lab.")
    dismissed = fault.status == FaultReport.Status.DISMISSED
    if dismissed:
        if event_type != "BOOKING_REOPENED":
            raise AnnouncementEventConflict("A dismissed report is not a confirmed or repaired fault.")
    elif fault.confirmed_at is None or fault.confirmed_by_id is None:
        raise AnnouncementEventConflict("Missing confirmed fault in this lab.")
    equipment = get_equipment_in_lab(lab_id, fault.equipment_id)
    title, template = _TEMPLATES[event_type]

    confirmation = event_type == "FAULT_CONFIRMED"
    if confirmation:
        operator, occurred = fault.confirmed_by_id, fault.confirmed_at
    else:
        earliest = fault.reported_at if dismissed else fault.confirmed_at
        if ((not dismissed and fault.status != FaultReport.Status.RESOLVED)
                or fault.closed_by_id is None or fault.closed_at is None or fault.closed_at < earliest):
            raise AnnouncementEventConflict("No matching fault closure.")
        operator, occurred = fault.closed_by_id, fault.closed_at
        if event_type in _RECOVERY_EVENTS:
            try:
                recovery = get_booking_recovery_in_lab(
                    lab_id=lab_id, fault_id=fault.pk, recovery_id=data["recovery_id"],
                )
            except ResourceNotFound as error:
                raise AnnouncementEventConflict("Recovery outside this fault or lab.") from error
            combined = event_type == "REPAIR_AND_REOPEN"
            if (recovery.with_repair != combined or recovery.reopened_at < fault.closed_at
                    or (combined and (recovery.reopened_by_id, recovery.reopened_at) != (operator, occurred))):
                raise AnnouncementEventConflict("Recovery does not match repair mode, operator or time.")
            operator, occurred = recovery.reopened_by_id, recovery.reopened_at
        else:
            recovery = FaultBookingRecovery.objects.filter(fault_id=fault.pk).first()
            if recovery and (recovery.with_repair or recovery.reopened_at < fault.closed_at):
                raise AnnouncementEventConflict("Not a separate repair.")
    if (operator != ctx.actor_id or occurred is None or occurred > ctx.now
            or fault.status == FaultReport.Status.REPORTED):
        raise AnnouncementEventConflict("No matching historical fault action.")

    def validate(existing=None):
        if existing is not None:
            # Validate against immutable revision 1, never today's display name.
            first = existing.revisions.filter(revision_no=1).first()
            prefix, suffix = template.format(equipment_id=equipment.pk, name="{name}").split("{name}")
            if (first is None or existing.published_at != occurred or first.created_at != occurred
                    or first.title != title or existing.content != first.content
                    or not first.content.startswith(prefix) or not first.content.endswith(suffix)
                    or not first.content[len(prefix):-len(suffix)].strip()):
                raise AnnouncementEventConflict("Historical announcement binding mismatch.")
            return
        if event_type == "REPAIR_COMPLETED" and recovery is not None:
            raise AnnouncementEventConflict("Repair announcement cannot be backfilled after recovery.")
        if not equipment.name.strip() or occurred != ctx.now:
            raise AnnouncementEventConflict("Cannot reconstruct an unrecorded event.")

        marker = get_open_fault(equipment.pk)
        if event_type == "FAULT_CONFIRMED":
            valid = (
                fault.status == FaultReport.Status.CONFIRMED and fault.closed_at is None
                and marker is not None and marker.pk == fault.pk
                and equipment.status == Equipment.Status.FAULTED and not equipment.booking_open
            )
        else:
            reopened = event_type in _RECOVERY_EVENTS
            valid = (
                marker is None and equipment.status == Equipment.Status.AVAILABLE
                and equipment.booking_open == reopened
                and (not reopened or get_active_usage(equipment.pk) is None)
            )
        if not valid:
            raise AnnouncementEventConflict("Fault transition does not support this announcement.")

    return title, template.format(equipment_id=equipment.pk, name=equipment.name), validate

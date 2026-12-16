from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable

from .models import ActiveFault, FaultBookingRecovery, FaultReport


def get_open_fault(equipment_id: int) -> FaultReport | None:
    """Look up the open fault for equipment already scoped by the caller."""
    if type(equipment_id) is not int or not 0 < equipment_id < 2**63:
        raise InvalidInput()

    try:
        marker = ActiveFault.objects.select_related("fault").get(equipment_id=equipment_id)
    except ActiveFault.DoesNotExist:
        return None

    fault = marker.fault
    if fault.equipment_id != equipment_id or fault.status not in FaultReport.OPEN_STATUSES:
        # An inconsistent marker must not be treated as permission to open another fault.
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

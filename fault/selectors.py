from common.exceptions import InvalidInput, ServiceUnavailable

from .models import ActiveFault, FaultReport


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

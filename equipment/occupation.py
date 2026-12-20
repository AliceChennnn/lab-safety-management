"""Equipment-page adapter for the actual-use projection owned by USAGE."""
from usage.selectors import equipment_occupation_states_for_viewer


def occupation_by_equipment(*, lab_id, equipment_ids, user_id, leader=False):
    """Lists request state only; detail fields still require a verified current role."""
    return equipment_occupation_states_for_viewer(
        user_id=user_id, lab_id=lab_id, equipment_ids=equipment_ids, include_details=leader,
    )

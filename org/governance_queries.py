"""Read-only governance projections. Never reuse results as write authority."""
from django.db.models import Q

from accounts.models import User
from accounts.permissions import require_business_account, require_platform_admin
from common.context import RequestContext
from common.exceptions import InvalidInput

from .models import LabMembership
from .permissions import require_active_lab, require_lab_leader, require_lab_member
from .selectors import _active_lab_memberships, get_effective_leader_count
from .services import _validate_id


def _validate(ctx):
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    _validate_id(ctx.actor_id)


def list_leader_targets(*, ctx: RequestContext, lab_id: int) -> list[dict]:
    """Only current eligible accounts. A single effective leader cannot be dismissed."""
    _validate(ctx)
    _validate_id(lab_id)
    require_platform_admin(ctx)
    require_active_lab(lab_id)
    effective = get_effective_leader_count(lab_id)
    eligible = Q(role=LabMembership.Role.MEMBER, user__is_active=True)
    if effective:
        leaders = Q(role=LabMembership.Role.LEADER)
        if effective == 1:
            leaders &= Q(user__is_active=False)
        eligible |= leaders
    return list(
        _active_lab_memberships(lab_id).filter(eligible, user__account_type=User.AccountType.BUSINESS)
        .order_by("pk").values("id", "user__username", "role")
    )


def get_my_current_membership(*, ctx: RequestContext, lab_id: int) -> dict:
    _validate(ctx)
    _validate_id(lab_id)
    actor = require_business_account(ctx)
    row = require_lab_member(actor.pk, lab_id)
    return {"id": row.pk, "lab_id": row.lab_id, "role": row.role, "joined_at": row.joined_at}


def list_current_members(*, ctx: RequestContext, lab_id: int) -> list[dict]:
    """Local leader roster. Ordinary members only see their own membership."""
    _validate(ctx)
    _validate_id(lab_id)
    actor = require_business_account(ctx)
    require_lab_leader(actor.pk, lab_id)
    return list(
        _active_lab_memberships(lab_id).filter(user__account_type=User.AccountType.BUSINESS)
        .order_by("pk").values("id", "user__username", "role")
    )


def list_my_membership_history(*, ctx: RequestContext) -> list[dict]:
    """Ended records only. The retained lab supplies only its name, never current permissions."""
    _validate(ctx)
    actor = require_business_account(ctx)
    return list(
        LabMembership.objects.filter(user=actor, status=LabMembership.Status.ENDED)
        .order_by("-ended_at", "-pk").values("id", "lab_id", "lab__name", "joined_at", "ended_at", "end_reason")
    )

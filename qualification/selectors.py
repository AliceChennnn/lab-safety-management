from dataclasses import dataclass
from datetime import UTC, datetime

from django.db.models import F, Q, QuerySet
from django.urls import reverse
from django.utils.timezone import is_aware

from accounts.models import User
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from equipment.models import EquipmentCategory
from equipment.selectors import PolicySnapshot, get_equipment_policy
from org.models import LabMembership
from org.permissions import require_lab_member
from org.selectors import _effective_lab_memberships

from .models import Qualification, QualificationRequest


@dataclass(frozen=True, slots=True)
class QualificationSummary:
    id: int
    category_name_snapshot: str
    lab_name_snapshot: str
    status: str
    valid_from: datetime
    expires_at: datetime | None
    granted_at: datetime
    training_version: int


def _validate_id(value: int) -> None:
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()


def _as_utc(value: datetime) -> datetime:
    try:
        if not isinstance(value, datetime) or not is_aware(value):
            raise InvalidInput()
        return value.astimezone(UTC)
    except (OverflowError, ValueError) as error:
        raise InvalidInput() from error


def _policy_for_member(membership_id: int, equipment_id: int) -> PolicySnapshot:
    _validate_id(membership_id)
    policy = get_equipment_policy(equipment_id)
    try:
        user_id = LabMembership.objects.values_list("user_id", flat=True).get(pk=membership_id, lab_id=policy.lab_id)
    except LabMembership.DoesNotExist:
        raise ResourceNotFound() from None
    if require_lab_member(user_id, policy.lab_id).pk != membership_id:
        raise ResourceNotFound()
    return policy


def current_qualification_rows(*, now: datetime) -> QuerySet[Qualification]:
    """Current grants across memberships; the caller binds the authorized subject and scope."""
    return Qualification.objects.filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now),
        category__lab_id=F("membership__lab_id"),
        category__requires_qualification=True,
        training_version=F("category__training_version"),
        status=Qualification.Status.ACTIVE,
        active_marker=1,
        valid_from__lte=now,
    )


def _current_qualifications(membership_id: int, now: datetime) -> QuerySet[Qualification]:
    return current_qualification_rows(now=now).filter(membership_id=membership_id)


class QualificationIntervalNotCovered(StateConflict):
    def __init__(self, category_id: int):
        super().__init__("当前资格未覆盖完整预约时段。")
        self.category_id = category_id


def require_qualification_for_interval(
    *, membership_id: int, equipment_id: int, start_at: datetime, end_at: datetime, now: datetime,
) -> None:
    """Require eligibility now and for the entire half-open reservation interval."""
    start_at, end_at, now = _as_utc(start_at), _as_utc(end_at), _as_utc(now)
    if end_at <= start_at:
        raise InvalidInput()
    policy = _policy_for_member(membership_id, equipment_id)
    if not policy.requires_qualification:
        return
    if not _current_qualifications(membership_id, now).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gte=end_at),
        category_id=policy.category_id, valid_from__lte=start_at,
    ).exists():
        raise QualificationIntervalNotCovered(policy.category_id)


def is_qualification_requirement_satisfied(*, membership_id: int, equipment_id: int, now: datetime) -> bool:
    """Evaluate qualification at the supplied instant for the bound member and equipment."""
    now = _as_utc(now)
    try:
        policy = _policy_for_member(membership_id, equipment_id)
    except ResourceNotFound:
        return False
    return not policy.requires_qualification or _current_qualifications(membership_id, now).filter(
        category_id=policy.category_id,
    ).exists()


def _summaries(qualifications: QuerySet[Qualification]) -> list[QualificationSummary]:
    fields = (
        "id", "category_name_snapshot", "lab_name_snapshot", "status", "valid_from",
        "expires_at", "granted_at", "training_version",
    )
    rows = qualifications.order_by("-granted_at", "-pk").values(*fields)
    return [QualificationSummary(**row) for row in rows]


def list_current_qualifications(*, user_id: int, lab_id: int, now: datetime) -> list[QualificationSummary]:
    """List the verified account's currently eligible qualifications in one lab."""
    _validate_id(user_id)
    _validate_id(lab_id)
    now = _as_utc(now)
    membership = require_lab_member(user_id, lab_id)
    return _summaries(_current_qualifications(membership.pk, now))


def list_own_qualification_history(*, user_id: int) -> list[QualificationSummary]:
    """List only the verified account's stored snapshots, including from past memberships."""
    _validate_id(user_id)
    qualifications = Qualification.objects.filter(
        membership__user_id=user_id,
        membership__user__account_type=User.AccountType.BUSINESS,
        membership__user__is_active=True,
        category__lab_id=F("membership__lab_id"),
    )
    return _summaries(qualifications)


@dataclass(frozen=True, slots=True)
class LabQualificationRow:
    id: int
    membership_id: int
    username: str
    category_id: int
    category_name: str
    status: str
    invalidated_reason: str
    valid_from: datetime
    expires_at: datetime | None
    granted_at: datetime
    training_version: int


def _lab_rows(rows: QuerySet[Qualification]) -> list[LabQualificationRow]:
    values = rows.select_related("membership__user", "category").order_by("-granted_at", "-pk").values(
        "id", "membership_id", "membership__user__username", "category_id",
        "category_name_snapshot", "status", "invalidated_reason", "valid_from",
        "expires_at", "granted_at", "training_version",
    )
    return [
        LabQualificationRow(
            id=row["id"], membership_id=row["membership_id"], username=row["membership__user__username"],
            category_id=row["category_id"], category_name=row["category_name_snapshot"],
            status=row["status"], invalidated_reason=row["invalidated_reason"],
            valid_from=row["valid_from"], expires_at=row["expires_at"],
            granted_at=row["granted_at"], training_version=row["training_version"],
        )
        for row in values
    ]


def list_lab_current_qualifications(*, lab_id: int, now: datetime) -> list[LabQualificationRow]:
    _validate_id(lab_id)
    now = _as_utc(now)
    rows = Qualification.objects.filter(
        membership__lab_id=lab_id, category__lab_id=lab_id,
        status=Qualification.Status.ACTIVE, active_marker=1, valid_from__lte=now,
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
    return _lab_rows(rows)


def list_lab_qualification_history(*, lab_id: int) -> list[LabQualificationRow]:
    _validate_id(lab_id)
    rows = Qualification.objects.filter(membership__lab_id=lab_id, category__lab_id=lab_id)
    return _lab_rows(rows)


def get_lab_qualification(*, lab_id: int, qualification_id: int) -> LabQualificationRow:
    _validate_id(lab_id)
    _validate_id(qualification_id)
    row = Qualification.objects.filter(
        pk=qualification_id, membership__lab_id=lab_id, category__lab_id=lab_id,
    ).select_related("membership__user", "category").first()
    if row is None:
        raise ResourceNotFound()
    return _lab_rows(Qualification.objects.filter(pk=row.pk))[0]


def list_due_qualification_ids(
    *, now: datetime, lab_id: int | None = None, after_id: int = 0, limit: int = 100,
) -> list[int]:
    """Read-only bounded candidate IDs for C03 scheduling, ordered by primary key.

    Includes due ACTIVE temporary grants even when their lab is archived, their
    membership has ended, or the account is disabled. Permanent grants
    (``expires_at=None``), future grants, and non-ACTIVE terminal history are
    excluded. Pass ``after_id`` as the last processed ID to resume stably.
    """
    if (not isinstance(now, datetime) or not is_aware(now)
            or type(after_id) is not int or not 0 <= after_id < 2**63
            or type(limit) is not int or not 0 < limit < 2**63
            or (lab_id is not None and (type(lab_id) is not int or not 0 < lab_id < 2**63))):
        raise InvalidInput()
    rows = Qualification.objects.filter(
        status=Qualification.Status.ACTIVE,
        expires_at__isnull=False,
        expires_at__lte=now,
        pk__gt=after_id,
    )
    if lab_id is not None:
        rows = rows.filter(membership__lab_id=lab_id)
    return list(rows.order_by("pk").values_list("pk", flat=True)[:limit])


# M2.B12 page read models. These only project fields the calling page is
# authorized to show; write authorization and object binding stay in workflows.

# Leader list rows only render identity, category and status; proof text and
# review reasons stay on the detail projection to keep list payloads minimal.
_REQUEST_LIST_FIELDS = (
    "id", "status", "created_at", "category__name",
    "beneficiary_membership_id", "beneficiary_membership__user_id",
    "beneficiary_membership__user__username",
)

_REQUEST_DETAIL_FIELDS = (
    "id", "status", "created_at", "category_id", "category__name",
    "beneficiary_membership_id", "beneficiary_membership__user_id",
    "beneficiary_membership__user__username",
    "requested_by_id", "requested_by__username",
    "requested_expires_at", "trainer", "training_date", "training_evidence",
    "expected_training_version", "reviewed_at", "reviewed_by_id", "review_reason",
    "granted_qualification_id",
)


def own_pending_requests(*, lab_id: int, membership_id: int):
    """Project the applicant's pending rows for a verified current membership."""
    return QualificationRequest.objects.filter(
        beneficiary_membership_id=membership_id,
        beneficiary_membership__in=_effective_lab_memberships(lab_id),
        category__lab_id=lab_id,
        status=QualificationRequest.Status.PENDING,
    ).order_by("-created_at", "-pk").values("id", "category_id", "category__name", "created_at")


def qualification_application_action(*, user_id: int, lab_id: int, category_id: int) -> dict:
    """Resolve the next step against the current category and the viewer's own records."""
    member = require_lab_member(user_id, lab_id)
    try:
        category = EquipmentCategory.objects.get(pk=category_id, lab_id=lab_id)
    except EquipmentCategory.DoesNotExist:
        raise ResourceNotFound() from None
    if not category.requires_qualification:
        return {"url": reverse("qualification:mine", args=[lab_id]), "label": "查看我的资格"}
    pending_id = own_pending_requests(lab_id=lab_id, membership_id=member.pk).filter(
        category_id=category_id,
    ).values_list("id", flat=True).first()
    if pending_id is not None:
        return {"url": reverse("qualification:request_detail", args=[lab_id, pending_id]),
                "label": "查看待审资格申请"}
    if Qualification.objects.filter(membership_id=member.pk, category_id=category_id).exists():
        return {"url": reverse("qualification:my_history"),
                "label": "查看本人资格历史", "hint": "如需重新授予或延长资格，请联系本实验室负责人。"}
    return {"url": reverse("qualification:request_create", args=[lab_id], query={"category": category_id}),
            "label": "申请该类别资格"}


def list_qualification_requests_in_lab(*, lab_id: int):
    """Leader review list for one laboratory; caller has verified current LEADER scope."""
    _validate_id(lab_id)
    return (
        QualificationRequest.objects.filter(
            beneficiary_membership__lab_id=lab_id, category__lab_id=lab_id,
        )
        .order_by("-created_at", "-pk")
        .values(*_REQUEST_LIST_FIELDS)
    )


def get_qualification_request_in_lab(*, lab_id: int, request_id: int) -> dict:
    """Load one request within a lab; the view decides leader or beneficiary access."""
    _validate_id(lab_id)
    _validate_id(request_id)
    row = (
        QualificationRequest.objects.filter(
            pk=request_id, beneficiary_membership__lab_id=lab_id, category__lab_id=lab_id,
        )
        .values(*_REQUEST_DETAIL_FIELDS)
        .first()
    )
    if row is None:
        raise ResourceNotFound()
    return row


def get_own_current_qualification_detail(*, user_id: int, lab_id: int, qualification_id: int,
                                        now: datetime) -> dict:
    """Detail of one currently eligible qualification under the caller's membership.

    Past or invalidated rows are not exposed here; the cross-lab personal history
    stays on the summary-only ``list_own_qualification_history`` boundary.
    """
    _validate_id(user_id)
    _validate_id(lab_id)
    _validate_id(qualification_id)
    now = _as_utc(now)
    membership = require_lab_member(user_id, lab_id)
    row = (
        _current_qualifications(membership.pk, now)
        .filter(pk=qualification_id)
        .values(
            "id", "category_name_snapshot", "lab_name_snapshot", "status",
            "valid_from", "expires_at", "granted_at", "training_version",
            "trainer", "training_date", "training_evidence",
        )
        .first()
    )
    if row is None:
        raise ResourceNotFound()
    return row


def list_grant_members(*, lab_id: int) -> list[dict]:
    """Effective membership choices for the direct-grant form; leader-only page."""
    _validate_id(lab_id)
    return list(
        _effective_lab_memberships(lab_id)
        .order_by("user_id")
        .values("id", "role", "user__username")
    )


def list_grant_categories(*, lab_id: int) -> list[dict]:
    """Categories that require qualification and can therefore be granted."""
    _validate_id(lab_id)
    return list(
        EquipmentCategory.objects.filter(lab_id=lab_id, requires_qualification=True)
        .order_by("name", "pk")
        .values("id", "name", "training_version")
    )

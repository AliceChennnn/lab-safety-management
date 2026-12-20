"""Send advance reminders from a scheduled job using current business facts."""

from django.db.models import CharField, Exists, OuterRef, Value
from django.db.models.functions import Cast, Concat
from django.utils import timezone

from common.context import system_context
from common.enums import Scope
from common.exceptions import InvalidInput, ServiceUnavailable
from common.transactions import business_transaction, lock_users
from notice import services as notice
from notice.models import Notification
from notice.reminder_sources import REMINDER_RULES, reminder_rows


MAX_BATCH_SIZE = 100


def deliver_reminder(*, event_type: str, target_id: int) -> bool:
    """Return True only when this transaction adds a new inbox entry."""
    if (not isinstance(event_type, str) or event_type not in REMINDER_RULES
            or type(target_id) is not int or not 0 < target_id < 2**63):
        raise InvalidInput()
    rule = REMINDER_RULES[event_type]
    key = rule.key(target_id)
    with business_transaction():
        candidates = reminder_rows(event_type, now=timezone.now()).filter(pk=target_id)
        binding = candidates.values_list("reminder_owner_id", "reminder_lab_id").first()
        if binding is None:
            return False
        owner_id, lab_id = binding
        lock_users(user_ids=(owner_id,))
        model = candidates.model
        if not model.objects.select_for_update().filter(pk=target_id).exists():
            return False

        # The recipient and the deadline may have changed while waiting for a lock.
        now = timezone.now()
        eligible = reminder_rows(event_type, now=now).filter(
            pk=target_id, reminder_owner_id=owner_id, reminder_lab_id=lab_id,
        )
        if not eligible.exists():
            return False
        already_sent = Notification.objects.filter(recipient_id=owner_id, event_key=key).exists()
        ctx = system_context(now=now, scope=Scope.LAB, lab_id=lab_id, event_key=key)
        receipt = notice.create_notification(
            recipient_id=owner_id, event_type=event_type, event_key=key, target_type=rule.target_type,
            target_id=target_id, data={}, ctx=ctx,
        )
        if not isinstance(receipt, Notification) or receipt.pk is None:
            raise ServiceUnavailable()
        if (receipt.recipient_id, receipt.lab_id, receipt.event_key, receipt.event_type,
                receipt.target_type, receipt.target_id) != (owner_id, lab_id, key, event_type, rule.target_type, target_id):
            raise ServiceUnavailable()
        return not already_sent


def send_business_reminders(*, batch_size: int = MAX_BATCH_SIZE) -> dict[str, int]:
    """Scan finite pages outside the write lock, then recheck each unsent target."""
    if type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise InvalidInput()
    scan_time = timezone.now()
    counts = dict.fromkeys(REMINDER_RULES, 0)
    for event_type, rule in REMINDER_RULES.items():
        rows = reminder_rows(event_type, now=scan_time)
        last_id = rows.model.objects.order_by("-pk").values_list("pk", flat=True).first()
        if last_id is None:
            continue
        delivered = Notification.objects.filter(
            event_key=Concat(Value(f"{rule.target_type.lower()}:"), Cast(OuterRef("pk"), CharField()),
                             Value(f":1:{rule.purpose}"), output_field=CharField()),
            event_type=event_type, target_type=rule.target_type, target_id=OuterRef("pk"),
            recipient_id=OuterRef("reminder_owner_id"), lab_id=OuterRef("reminder_lab_id"),
        )
        rows = rows.filter(~Exists(delivered), pk__lte=last_id).order_by("pk")
        after = 0
        while after < last_id:
            ids = list(rows.filter(pk__gt=after).values_list("pk", flat=True)[:batch_size])
            if not ids:
                break
            for target_id in ids:
                if deliver_reminder(event_type=event_type, target_id=target_id):
                    counts[event_type] += 1
            after = ids[-1]
    return counts

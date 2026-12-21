from django.db import migrations, transaction


def backfill(apps, schema_editor):
    db = schema_editor.connection.alias
    leaves = apps.get_model("leave", "LeaveRequest").objects.using(db)
    links = apps.get_model("leave", "LeaveReservationCancellation").objects.using(db)
    reservations = apps.get_model("reservation", "Reservation").objects.using(db)
    logs = apps.get_model("audit", "AuditLog").objects.using(db).filter(scope="LAB", result="SUCCESS")
    approvals = logs.filter(target_type="LEAVE_REQUEST", action__in=["LEAVE_APPROVED", "LEAVE_AUTO_APPROVED"])

    for approval in approvals.order_by("pk").iterator(chunk_size=500):
        leave = leaves.filter(
            pk=approval.target_id, membership__lab_id=approval.lab_id,
            reviewed_at=approval.occurred_at, reviewed_by_id=approval.actor_id,
            cancelled_reservation_count__isnull=True,
        ).first()
        same_leave = approvals.filter(lab_id=approval.lab_id, target_id=approval.target_id)
        if leave is None or same_leave.exclude(pk=approval.pk).exists():
            continue
        decision = dict(lab_id=approval.lab_id, actor_id=approval.actor_id,
                        occurred_at=approval.occurred_at, request_id=approval.request_id)
        if approvals.filter(**decision).exclude(pk=approval.pk).exists():
            continue
        audited_ids = set(logs.filter(
            **decision, action="RESERVATION_CANCELLED", reason_code="LEAVE_APPROVED",
            target_type="RESERVATION",
        ).values_list("target_id", flat=True))
        cancelled = reservations.filter(
            membership_id=leave.membership_id, equipment__lab_id=approval.lab_id,
            equipment__category__lab_id=approval.lab_id, cancelled_at=approval.occurred_at,
            cancelled_by_id=approval.actor_id, status="CANCELLED", cancel_reason="LEAVE_APPROVED",
        )
        actual_ids = set(cancelled.values_list("pk", flat=True))
        # Missing or ambiguous evidence is kept unknown, including partially purged audit batches.
        if audited_ids != actual_ids or cancelled.exclude(start_at__lt=leave.end_at, end_at__gt=leave.start_at).exists():
            continue
        with transaction.atomic(using=db):
            links.bulk_create([links.model(leave_id=leave.pk, reservation_id=pk) for pk in actual_ids])
            leaves.filter(pk=leave.pk).update(cancelled_reservation_count=len(actual_ids))


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("leave", "0002_leave_reservation_impact"), ("audit", "0001_initial")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]

from django.core.management.base import BaseCommand, CommandError
from django.utils.timezone import now

from leave.models import LeaveRequest
from leave.selectors import list_due_leave_ids
from qualification.models import Qualification
from qualification.selectors import list_due_qualification_ids
from reservation.models import Reservation
from reservation.selectors import list_due_reservation_ids
from usage.models import UsageRecord
from usage.selectors import list_due_usage_ids
from workflows.leave import process_due_leaves
from workflows.qualification_expiry import process_due_qualifications
from workflows.reservation_expiry import process_due_reservations
from workflows.usage_overdue import process_due_usages


_DEFAULT_BATCH_SIZE = 25
_MAX_BATCH_SIZE = 100
_DEFAULT_MAX_BATCHES = 10


def _process_pages(*, candidate_time, batch_size, max_batches, candidates, model, lab_field, worker):
    after_id = 0
    changed = 0
    for _ in range(max_batches):
        ids = candidates(now=candidate_time, after_id=after_id, limit=batch_size)
        if not ids:
            break

        by_lab = {}
        rows = model.objects.filter(pk__in=ids).order_by("pk").values_list(lab_field, "pk")
        for lab_id, pk in rows:
            by_lab.setdefault(lab_id, []).append(pk)

        # Each lab batch owns its transaction and rechecks due state after locking.
        for lab_id, batch in by_lab.items():
            changed += len(worker(lab_id, batch))

        after_id = ids[-1]
        if len(ids) < batch_size:
            break
    return changed


class Command(BaseCommand):
    help = "Process bounded batches of due leaves, reservations, usage and qualifications."
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument(
            "--batch-size",
            type=int,
            default=_DEFAULT_BATCH_SIZE,
            help=f"Candidate page size from 1 to {_MAX_BATCH_SIZE} (default {_DEFAULT_BATCH_SIZE}).",
        )
        parser.add_argument(
            "--max-batches",
            type=int,
            default=_DEFAULT_MAX_BATCHES,
            help=f"Maximum candidate pages per work type per run (default {_DEFAULT_MAX_BATCHES}).",
        )

    def handle(self, *args, batch_size, max_batches, **options):
        if type(batch_size) is not int or not 1 <= batch_size <= _MAX_BATCH_SIZE:
            raise CommandError(f"--batch-size must be between 1 and {_MAX_BATCH_SIZE}.")
        if type(max_batches) is not int or max_batches < 1:
            raise CommandError("--max-batches must be a positive integer.")

        candidate_time = now()
        settings = {"candidate_time": candidate_time, "batch_size": batch_size, "max_batches": max_batches}
        leaves = _process_pages(
            **settings, candidates=list_due_leave_ids, model=LeaveRequest, lab_field="membership__lab_id",
            worker=lambda lab, ids: process_due_leaves(lab_id=lab, leave_ids=ids),
        )
        reservations = _process_pages(
            **settings, candidates=list_due_reservation_ids, model=Reservation, lab_field="membership__lab_id",
            worker=lambda lab, ids: process_due_reservations(lab_id=lab, reservation_ids=ids),
        )
        # Qualification loss can predate an overdue usage discovered in the same pass.
        qualifications = _process_pages(
            **settings, candidates=list_due_qualification_ids, model=Qualification, lab_field="membership__lab_id",
            worker=lambda lab, ids: process_due_qualifications(lab_id=lab, qualification_ids=ids),
        )
        usages = _process_pages(
            **settings, candidates=list_due_usage_ids, model=UsageRecord, lab_field="reservation__membership__lab_id",
            worker=lambda lab, ids: process_due_usages(lab_id=lab, usage_ids=ids),
        )
        self.stdout.write(f"LEAVE updated {leaves} request(s).")
        self.stdout.write(f"RES updated {reservations} reservation(s).")
        self.stdout.write(f"USAGE recorded {usages} overdue event(s).")
        self.stdout.write(f"QUAL expired {qualifications} qualification(s).")

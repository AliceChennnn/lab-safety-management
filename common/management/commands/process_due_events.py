from django.core.management.base import BaseCommand, CommandError
from django.utils.timezone import now

from leave.models import LeaveRequest
from leave.selectors import list_due_leave_ids
from workflows.leave import process_due_leaves


_DEFAULT_BATCH_SIZE = 25
_MAX_BATCH_SIZE = 100
_DEFAULT_MAX_BATCHES = 10


class Command(BaseCommand):
    help = "Process a bounded, one-shot batch of due LEAVE requests."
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
            help=f"Maximum candidate pages per run (default {_DEFAULT_MAX_BATCHES}).",
        )

    def handle(self, *args, batch_size, max_batches, **options):
        if type(batch_size) is not int or not 1 <= batch_size <= _MAX_BATCH_SIZE:
            raise CommandError(f"--batch-size must be between 1 and {_MAX_BATCH_SIZE}.")
        if type(max_batches) is not int or max_batches < 1:
            raise CommandError("--max-batches must be a positive integer.")

        candidate_time = now()
        after_id = 0
        changed = 0
        for _ in range(max_batches):
            leave_ids = list_due_leave_ids(now=candidate_time, after_id=after_id, limit=batch_size)
            if not leave_ids:
                break

            by_lab = {}
            memberships = LeaveRequest.objects.filter(pk__in=leave_ids).order_by("pk").values_list(
                "membership__lab_id", "pk",
            )
            for lab_id, leave_id in memberships:
                by_lab.setdefault(lab_id, []).append(leave_id)

            # Each lab batch owns its transaction and rechecks due state after locking.
            for lab_id, ids in by_lab.items():
                changed += len(process_due_leaves(lab_id=lab_id, leave_ids=ids))

            after_id = leave_ids[-1]
            if len(leave_ids) < batch_size:
                break

        self.stdout.write(f"LEAVE updated {changed} request(s).")

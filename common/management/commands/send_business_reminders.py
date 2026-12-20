from django.core.management.base import BaseCommand, CommandError

from workflows.reminders import MAX_BATCH_SIZE, send_business_reminders


class Command(BaseCommand):
    help = "发送资格即将到期、预约即将开始及使用即将结束的站内提醒。"
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=MAX_BATCH_SIZE,
                            help=f"每页读取的候选数，范围 1 至 {MAX_BATCH_SIZE}。")

    def handle(self, *args, batch_size, **options):
        if type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise CommandError(f"--batch-size must be between 1 and {MAX_BATCH_SIZE}.")
        counts = send_business_reminders(batch_size=batch_size)
        for event, sent in counts.items():
            self.stdout.write(f"{event}: {sent}")

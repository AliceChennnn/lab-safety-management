from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Prevent password changes outside the application session revocation flow."

    def add_arguments(self, parser):
        parser.add_argument("username", nargs="?")

    def handle(self, *args, **options):
        raise CommandError("请使用项目的改密流程，以撤销旧会话并记录审计。")

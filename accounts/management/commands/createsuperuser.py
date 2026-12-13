from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "禁止创建 Django 超级用户，请使用 create_platform_admin。"

    def add_arguments(self, parser):
        # Accept the standard options so scripted calls receive the same refusal.
        parser.add_argument("--username")
        parser.add_argument("--email")
        parser.add_argument("--database")
        parser.add_argument("--noinput", "--no-input", action="store_false", dest="interactive")

    def handle(self, *args, **options):
        raise CommandError(self.help)

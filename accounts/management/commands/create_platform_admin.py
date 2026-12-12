from getpass import GetPassWarning, getpass
from uuid import uuid4
from warnings import catch_warnings, simplefilter

from django.core.management.base import BaseCommand, CommandError

from common.exceptions import BusinessError

from ...services import LoginRequest, create_platform_admin


class Command(BaseCommand):
    help = "Interactively create a platform ADMIN account."
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        try:
            with catch_warnings():
                simplefilter("error", GetPassWarning)
                password = getpass("密码：")
                confirmation = getpass("确认密码：")
        except (GetPassWarning, EOFError, KeyboardInterrupt):
            raise CommandError("请在支持隐藏密码输入的终端执行。") from None
        if password != confirmation:
            raise CommandError("两次输入的密码不一致。")
        try:
            create_platform_admin(username=options["username"], password=password,
                                  request_ctx=LoginRequest(uuid4().hex, None))
        except BusinessError as error:
            raise CommandError(error.safe_message) from None
        self.stdout.write(self.style.SUCCESS("平台管理账号已创建。"))

"""Controlled first-time demonstration seed, using normal business entry points."""
import os
from datetime import timedelta
from uuid import uuid4

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login, create_platform_admin, register_business, logout_current
from common.context import RequestContext
from common.models import SystemWriteLock
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from notice.models import Announcement
from workflows import accounts, announcements, equipment, equipment_policy, fault, fault_lifecycle, governance, leave
from workflows import org, qualification, reservation
from workflows.reminders import send_business_reminders


ADMIN = "demo_admin"
LEADERS = ("demo_lin", "demo_zhou", "demo_qian", "demo_sun")
MEMBERS = ("demo_chen", "demo_wang", "demo_liu", "demo_zhao", "demo_he", "demo_xu")
VISITOR = "demo_guest"
USERNAMES = (ADMIN, *LEADERS, *MEMBERS, VISITOR)
COMPLETE_TITLE = "M4 验收数据初始化完成"
COMPLETE_CONTENT = "M4 acceptance seed v1；演示数据由正常业务流程生成。"
BUSINESS_APPS = ("accounts", "org", "equipment", "qualification", "reservation", "usage", "fault", "leave", "notice", "audit", "sessions")


def check_environment(cloud_demo):
    module = settings.SETTINGS_MODULE
    db = connection.settings_dict
    expected = "lab_safety_prod" if cloud_demo else "lab_safety_acceptance"
    expected_module = "config.production_settings" if cloud_demo else "config.settings"
    token = "cloud-demo" if cloud_demo else "local"
    if (os.environ.get("LAB_SAFETY_ACCEPTANCE_SEED") != token or module != expected_module
            or db["NAME"] != expected or db["HOST"] not in ("127.0.0.1", "::1", "localhost")
            or connection.vendor != "mysql" or (cloud_demo and (settings.DEBUG or db["USER"] != "lab_safety_app"))):
        raise CommandError("验收模式、settings、数据库或显式授权不匹配，拒绝初始化。")
    if connection.mysql_is_mariadb:
        raise CommandError("验收初始化要求 MySQL/InnoDB。")
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE(), CURRENT_USER()")
        actual, user = cursor.fetchone()
        if actual != expected or user.split("@", 1)[0] != db["USER"] or db["USER"] == "root":
            raise CommandError("数据库实际身份不匹配，拒绝初始化。")
        cursor.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                       "AND TABLE_TYPE = 'BASE TABLE' AND ENGINE <> 'InnoDB'")
        if cursor.fetchall():
            raise CommandError("验收库存在非 InnoDB 表。")


class Seed:
    def __init__(self, password, stdout):
        self.password = password
        self.stdout = stdout
        self.users = {}
        self.sessions = {}

    def call(self, actor, operation, **fields):
        user = self.users[actor]
        if actor not in self.sessions:
            result = authenticate_login(username=actor, password=self.password, expected_type=user.account_type,
                                        request_ctx=LoginRequest(uuid4().hex, None))
            if not result.session_key:
                raise CommandError(f"演示账号登录失败：{actor}")
            self.sessions[actor] = result.session_key
        ctx = RequestContext(user.pk, self.sessions[actor], uuid4().hex, None)
        return operation(request_ctx=ctx, **fields)

    def create_users(self):
        for name in USERNAMES:
            operation = create_platform_admin if name == ADMIN else register_business
            self.users[name] = operation(username=name, password=self.password,
                                         request_ctx=LoginRequest(uuid4().hex, None))

    def lab(self, owner, name, description):
        request = self.call(owner, org.submit_lab_creation_request, proposed_name=name,
                            proposed_description=description)
        return self.call(ADMIN, org.approve_lab_creation_request, request_id=request.pk).created_lab

    def join(self, actor, lab, leader):
        request = self.call(actor, org.submit_lab_join_request, lab_id=lab.pk)
        result = self.call(leader, org.approve_lab_join_request, lab_id=lab.pk, request_id=request.pk)
        return result.created_membership

    def category(self, lab, leader, reviewer, name, required, mode):
        row = self.call(leader, equipment.create_category, lab_id=lab.pk, name=name,
                        requires_qualification=required, approval_mode=mode, reason="演示设备分类",
                        training_requirement="完成仪器操作及安全培训" if required else "")
        if isinstance(row, EquipmentPolicyRequest):
            row = self.call(reviewer, equipment.approve_creation_request, lab_id=lab.pk, request_id=row.pk)
            return EquipmentCategory.objects.get(pk=row.target_id)
        return row

    def device(self, lab, leader, reviewer, category, code, name):
        row = self.call(leader, equipment.add_equipment, lab_id=lab.pk, category_id=category.pk,
                        asset_code=code, name=name, reason="验收演示设备", location="实验教学楼")
        if isinstance(row, EquipmentPolicyRequest):
            row = self.call(reviewer, equipment.approve_creation_request, lab_id=lab.pk, request_id=row.pk)
            return Equipment.objects.get(pk=row.target_id)
        return row

    def booking(self, actor, lab, device, start, *, approve=False, leader=None):
        row = self.call(actor, reservation.submit_reservation, lab_id=lab.pk, equipment_id=device.pk,
                        start_at=start, end_at=start + timedelta(hours=1))
        if approve and row.status == "PENDING":
            row = self.call(leader, reservation.approve_reservation, lab_id=lab.pk, reservation_id=row.pk)
        return row

    def report(self, actor, lab, device, description):
        return self.call(actor, fault.report_fault, lab_id=lab.pk, equipment_id=device.pk,
                         description=description, occurrence_stage="OTHER").report

    def disable(self, actor):
        self.call(ADMIN, accounts.disable_account, target_user_id=self.users[actor].pk)
        self.sessions.pop(actor, None)

    def run(self):
        lin, zhou, qian, sun = LEADERS
        chen, wang, liu, zhao, he, xu = MEMBERS
        self.create_users()
        materials = self.lab(lin, "先进材料与微纳表征实验室", "共享材料制备、显微分析与测试平台。")
        optics = self.lab(sun, "光电信息与传感实验室", "开展光学成像、传感和电子测量研究。")
        chemistry = self.lab(qian, "环境化学分析实验室", "水质分析与环境样品检测。")
        archived = self.lab(sun, "旧版基础物理教学实验室", "已结束教学任务，保留历史记录。")
        second = self.join(zhou, materials, lin)
        self.call(ADMIN, governance.appoint_lab_leader, lab_id=materials.pk, membership_id=second.pk)
        for actor in (chen, wang, liu, zhao, xu, sun):
            self.join(actor, materials, lin)
        for actor in (chen, he, lin):
            self.join(actor, optics, sun)
        self.join(he, chemistry, qian)
        self.call(ADMIN, governance.dissolve_lab, lab_id=archived.pk, confirmed=True)
        self.call(VISITOR, org.submit_lab_creation_request, proposed_name="智能机器人联合实验室",
                  proposed_description="待平台审批的科研协作申请。")
        self.call(VISITOR, org.submit_lab_join_request, lab_id=materials.pk)

        # Six categories, sixteen devices. Cross-approval applies to exempt categories in the dual-leader lab.
        groups = (
            (materials, lin, zhou, "显微表征", True, "MANUAL", ("扫描电子显微镜", "原子力显微镜", "金相显微镜")),
            (materials, lin, zhou, "材料制备", True, "AUTO", ("真空热压炉", "等离子清洗机", "旋涂仪")),
            (materials, lin, zhou, "基础测量", False, "AUTO", ("精密电子天平", "数字万用表", "超声清洗机", "台式离心机", "恒温干燥箱", "备用电子天平")),
            (optics, sun, sun, "光学成像", True, "MANUAL", ("激光共聚焦成像台", "光谱仪")),
            (optics, sun, sun, "电子测量", False, "AUTO", ("数字示波器",)),
            (chemistry, qian, qian, "环境检测", True, "AUTO", ("紫外可见分光光度计",)),
        )
        categories, devices = {}, {}
        for lab, leader, reviewer, name, required, mode, names in groups:
            category = self.category(lab, leader, reviewer, name, required, mode)
            categories[name] = category
            for device_name in names:
                code = f"DEMO-{len(devices) + 1:03d}"
                devices[device_name] = self.device(lab, leader, reviewer, category, code, device_name)

        self.disable(qian)  # The chemistry lab retains a formal, but no effective, leader.
        self.report(wang, materials, devices["超声清洗机"], "清洗过程中出现异常振动，待负责人确认。")
        report = self.report(liu, materials, devices["台式离心机"], "转速异常，暂停设备使用。")
        self.call(lin, fault_lifecycle.apply_fault_decision, lab_id=materials.pk, fault_id=report.pk,
                  decision="confirm", note="已现场核实故障")
        repaired = self.report(liu, materials, devices["恒温干燥箱"], "温控显示异常。")
        self.call(lin, fault_lifecycle.apply_fault_decision, lab_id=materials.pk, fault_id=repaired.pk,
                  decision="confirm", note="确认温控异常")
        self.call(lin, fault_lifecycle.apply_fault_decision, lab_id=materials.pk, fault_id=repaired.pk,
                  decision="repair", note="完成维修，待恢复预约")
        self.call(lin, equipment_policy.archive_equipment, lab_id=materials.pk, equipment_id=devices["备用电子天平"].pk)

        today = timezone.localdate()
        for actor, category_name, expiry, approved in (
            (chen, "显微表征", timezone.now() + timedelta(days=1), True),
            (wang, "显微表征", None, False),
            (liu, "材料制备", None, True),
        ):
            row = self.call(actor, qualification.submit_qualification_request, lab_id=materials.pk,
                            category_id=categories[category_name].pk, trainer="仪器平台主管",
                            training_date=today, training_evidence="演示：已完成安全操作培训", requested_expires_at=expiry)
            if approved:
                self.call(lin, qualification.approve_qualification_request, lab_id=materials.pk, request_id=row.pk)

        # Keep qualification and future reservations within their genuine validity periods.
        tomorrow = (timezone.now() + timedelta(hours=8)).replace(minute=0, second=0, microsecond=0)
        self.booking(chen, materials, devices["扫描电子显微镜"], tomorrow)
        self.booking(liu, materials, devices["真空热压炉"], tomorrow)
        self.booking(wang, materials, devices["精密电子天平"], tomorrow)
        cancelled = self.booking(zhao, materials, devices["数字万用表"], tomorrow)
        self.call(zhao, reservation.cancel_reservation, lab_id=materials.pk, reservation_id=cancelled.pk,
                  reason="演示历史取消记录")
        self.booking(zhao, materials, devices["数字万用表"], tomorrow + timedelta(hours=2))
        leave_row = self.call(zhao, leave.submit_leave, lab_id=materials.pk, start_at=tomorrow + timedelta(hours=2),
                              end_at=tomorrow + timedelta(hours=3), reason="参加校外学术交流")
        self.call(lin, leave.approve_leave, lab_id=materials.pk, leave_id=leave_row.pk)
        self.call(wang, leave.submit_leave, lab_id=materials.pk, start_at=tomorrow + timedelta(hours=3),
                  end_at=tomorrow + timedelta(hours=4), reason="参加研究生课程")
        self.call(lin, equipment_policy.submit_policy_change, lab_id=materials.pk,
                  kind=EquipmentPolicyRequest.Kind.CHANGE_APPROVAL_MODE, target_id=categories["基础测量"].pk,
                  value="MANUAL", reason="演示双负责人交叉审批")
        self.call(lin, announcements.publish_manual_announcement, lab_id=materials.pk,
                  title="共享仪器安全使用提醒", content="预约前完成培训，使用后确认设备安全停止并登记。")
        self.call(sun, announcements.publish_manual_announcement, lab_id=optics.pk,
                  title="光学平台开放通知", content="进入光学实验室须遵守激光安全操作规范。")

        # A real usage can only start in the legal 15-minute window. Leave the approved
        # reservations for the operator to start and finish through the normal UI.
        now = timezone.now()
        start = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0) + timedelta(minutes=30)
        if start - now < timedelta(minutes=2):
            start += timedelta(minutes=30)
        live = self.booking(xu, materials, devices["精密电子天平"], start)
        finished = self.booking(chen, materials, devices["数字万用表"], start)
        send_business_reminders()
        self.stdout.write(f"实时演示预约开始：{timezone.localtime(start):%Y-%m-%d %H:%M %Z}；预约 ID {live.pk} / {finished.pk}。")
        self.call(ADMIN, announcements.publish_manual_announcement, lab_id=None,
                  title=COMPLETE_TITLE, content=COMPLETE_CONTENT)
        self.logout_all()

    def logout_all(self):
        for name, key in list(self.sessions.items()):
            logout_current(RequestContext(self.users[name].pk, key, uuid4().hex, None))
            self.sessions.pop(name)


class Command(BaseCommand):
    help = "首次受控生成 M4 验收演示数据；已完成或非空数据库不会被覆盖。"

    def add_arguments(self, parser):
        parser.add_argument("--cloud-demo", action="store_true", help="受控首次云端演示初始化")

    def handle(self, *args, cloud_demo, **options):
        check_environment(cloud_demo)
        # Advisory lock serializes only initialization commands. Operators must stop normal writers during the seed.
        lock = "lab-safety:acceptance-seed:" + connection.settings_dict["NAME"]
        with connection.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, 0)", [lock])
            if cursor.fetchone()[0] != 1:
                raise CommandError("已有验收初始化正在运行。")
        try:
            executor = MigrationExecutor(connection)
            if executor.migration_plan(executor.loader.graph.leaf_nodes()) or not SystemWriteLock.objects.filter(pk=1).exists():
                raise CommandError("请先完整执行数据库迁移。")
            complete = Announcement.objects.filter(lab__isnull=True, title=COMPLETE_TITLE, content=COMPLETE_CONTENT,
                                                   published_by__username=ADMIN).exists()
            if complete and set(User.objects.values_list("username", flat=True)) == set(USERNAMES):
                self.stdout.write("验收初始化已完成，安全跳过；保留当前业务数据及密码。")
                return
            if any(model.objects.exists() for label in BUSINESS_APPS for model in apps.get_app_config(label).get_models()):
                raise CommandError("数据库已有业务数据或初始化未完整完成，拒绝追加或覆盖；请核查后使用新的空验收库。")
            password = os.environ.get("LAB_SAFETY_ACCEPTANCE_PASSWORD", "")
            try:
                for username in USERNAMES:
                    validate_password(password, User(username=username))
            except ValidationError:
                raise CommandError("请设置独立、随机生成且符合账号密码策略的 LAB_SAFETY_ACCEPTANCE_PASSWORD。") from None
            self.stdout.write("开始初始化；请保持 Web 与后台任务停止，直至命令结束。")
            Seed(password, self.stdout).run()
            self.stdout.write(self.style.SUCCESS("验收数据初始化完成。账号：" + "、".join(USERNAMES)))
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", [lock])

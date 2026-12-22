# C 线发布候选集成验收 · 2026-12-21

**macOS 全量通过；Windows 全量首轮有 1 项失败，定向复测通过。合入 #88 后，Ubuntu + MySQL 最终全量在 [2ee8d02](../2ee8d02/README.md) 上完成。**

验收基线为 `01875bb37cecc5b9229310067d3cd274be440fcf`。验证对象为该提交导出的干净副本。macOS 27.0.1 arm64，Python 3.13.12，Django 5.2.20，mysqlclient 2.3.2，MySQL 8.0.46/InnoDB。MySQL 通过临时本地 socket 提供服务，验收结束后实例已关闭。

| 检查 | 命令或操作 | 本轮结果 |
|---|---|---|
| 全量业务回归 | `python manage.py test --noinput --verbosity 2` | 1633/1633，159.311 秒，0 失败、错误、跳过。包含验收数据初始化及重复执行。见[mysql-suite.txt](mysql-suite.txt)。 |
| 空库 | `manage.py check --database default`、`makemigrations --check --dry-run`、`migrate --noinput`、`migrate --check` | 38 项迁移，无模型漂移、无待迁移项。 |
| 旧库升级 | 独立实例通过 MigrationExecutor 写入旧结构样本，再应用 equipment.0005、leave.0002/0003 | 两笔可信取消回填、缺失证据保留未知、旧设备策略单保留申请值。见 [upgrade.txt](upgrade.txt)。 |
| 浏览器 | 成员预约两台设备，负责人批准请假，成员核对取消影响、取消请假，再从周视图预填并正式提交 | Chrome 真实 HTTP 自动走查 8/8 项断言，见 [chrome.txt](chrome.txt)。 |
| 部署配置 | `python -m unittest -v deploy.tests.test_deployment_config` | 29/29，3.300 秒，见 [deploy.txt](deploy.txt)。 |
| 生产设置 | 合成环境执行 `manage.py check --deploy` | security.W004，首次 HTTPS 验收后按部署手册分阶段启用 HSTS。见 [prod-check.txt](prod-check.txt)。 |
| 静态安全扫描 | `python -m bandit -r . -f json` | Bandit 1.9.4，55,550 行，0 文件错误，退出码 1。High 0、Medium 1、Low 29。见 [bandit.csv](bandit.csv)。 |

## Windows 本地 MySQL 复验

以下为 Windows 执行方反馈的三次独立运行结果。现有附件中的全量用例清单及耗时来自 macOS。

| 运行范围 | 通过数 / 执行数 | 观察结果 |
|---|---|---|
| 首轮全量 | 1632/1633 | 仅设备使用提醒的授权详情链接测试失败。 |
| 原失败用例单项复测 | 1/1 | 通过。 |
| 所在模块复测 | 3/3 | 通过。 |

原失败暂未稳定复现，根因尚未确认。按本轮发布决议记为偶发测试失败，不阻塞发布准备，候选代码维持原版。

## 安全需求抽核

各行列出本次实际通过的代表用例。SEC-REQ-12 同时静态核对 equipment/views.py 的 ORM 包含搜索。此表记录应用层证据的覆盖范围。SEC-REQ-16 的样本为部署模板；SEC-REQ-17 的 90 天留存、SEC-REQ-22 的真实云端权限、备份恢复及 HTTPS 需另附运维证据。

| 安全需求 | 业务检查 | 本轮代表用例 |
|---|---|---|
| SEC-REQ-01 | 密码与哈希 | `accounts.tests.UserModelTests.test_password_uses_django_hashing` |
| SEC-REQ-02 | 失败锁定 | `accounts.test_authentication.LoginPolicyTests.test_fifth_failure_locks_without_extending_and_expiry_restarts_count` |
| SEC-REQ-03 | 会话及 Cookie | `accounts.test_authentication.AuthenticationEndpointTests.test_confirmed_login_sets_secure_cookie_and_rotates_csrf` |
| SEC-REQ-04 | 撤权 | `workflows.test_account_disable_mysql.AccountDisableWorkflowMySQLTests.test_waiting_admin_session_is_revoked_after_concurrent_disable_commits` |
| SEC-REQ-05 | 实验室范围 | `fault.test_report_fault_mysql.FaultReportServiceMySQLTests.test_rejects_cross_lab_target_and_inactive_membership` |
| SEC-REQ-06 | 角色与最后管理员 | `workflows.test_account_disable_mysql.AccountDisableWorkflowMySQLTests.test_permission_self_last_admin_and_repeated_transitions_are_denied` |
| SEC-REQ-07 | 负责人交叉审批 | `equipment.test_creation_mysql.CreationTests.test_disabled_second_leader_still_counts_and_old_request_never_self_approved` |
| SEC-REQ-08 | 资格区间 | `usage.test_usage_lifecycle_mysql.UsageLifecycleMySQLTests.test_start_uses_full_qualification_and_only_remaining_approved_leave` |
| SEC-REQ-09 | 预约时段互斥 | `reservation.test_reservation_mysql.ReservationMySQLTests.test_same_equipment_slot_is_unique_against_a_waiting_second_connection` |
| SEC-REQ-10 | 实际占用唯一 | `usage.test_usage_mysql.UsageMySQLTests.test_same_equipment_occupation_is_unique_across_connections` |
| SEC-REQ-11 | 请假批准联动 | `leave.test_workflows_mysql.LeaveWorkflowTests.test_approval_rechecks_leave_overlap_and_exact_recipient_set` |
| SEC-REQ-12 | 设备搜索使用 ORM 参数查询 | `equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_search_filter_and_archived_detail` |
| SEC-REQ-13 | 字段校验与转义 | `leave.test_workflows_mysql.LeaveWorkflowTests.test_pages_csrf_strict_fields_escaped_reason_and_target_revocation` |
| SEC-REQ-14 | CSRF | `common.test_ui_components.AccountTemplateTests.test_missing_csrf_rejected_on_all_four_routes` |
| SEC-REQ-15 | 本人隐私及使用入口 | `fault.test_report_fault_mysql.FaultReportServiceMySQLTests.test_usage_link_requires_the_same_device_and_current_membership` |
| SEC-REQ-16 | 凭据与部署模板 | `deploy.tests.test_deployment_config.DeploymentTemplateTests.test_deployment_files_are_lf_and_contain_no_real_secrets` |
| SEC-REQ-17 | 审计最小字段 | `audit.test_announcement_contract.AnnouncementAuditContractTests.test_rejects_private_text_and_unexpected_fields` |
| SEC-REQ-18 | 审计查询权限 | `audit.test_query_pages_mysql.AuditQueryPageMySQLTests.test_denied_queries_return_expected_status_and_record_one_safe_denial` |
| SEC-REQ-19 | 改密撤销旧会话 | `accounts.test_authentication_mysql.AuthenticationMySQLTests.test_changed_password_invalidates_both_sessions` |
| SEC-REQ-20 | 受保护状态变更 | `notice.test_announcement_pages.AnnouncementPageTests.test_manual_post_routes_reject_get_head_and_missing_csrf` |
| SEC-REQ-21 | 成功与失败审计事务边界 | `audit.test_org_mysql.OrgAuditMySQLTests.test_rollback_removes_success_and_independent_denial_persists` |
| SEC-REQ-22 | 生产数据库身份 | `deploy.tests.test_deployment_config.ProductionSettingsTests.test_rejects_development_or_lab4_database_and_unsafe_accounts` |
| SEC-REQ-23 | 故障首报并发唯一 | `fault.test_report_fault_mysql.FaultReportServiceMySQLTests.test_two_connections_report_the_same_open_event` |
| SEC-REQ-24 | 业务通知共同回滚 | `notice.test_notifications_mysql.NotificationMySQLTests.test_callers_business_rollback_also_removes_notifications` |

## 发布交接

C 线 macOS 集成通过，Windows 首轮与复测结果见上。Ubuntu 最终全量在合入四项 SQLI 测试的 2ee8d02 上通过，Windows 首轮偶发项在该次全量中通过。A 的最终人工验收与文档独立归档；B 确认部署前置条件后，由全组决定冻结。云端 systemd、MySQL、HTTPS、备份恢复、回滚依实际演练归档。本轮未操作云端或生产业务数据库。

# 设备搜索 SQL 注入与实验室隔离专项测试（B.4）

- 分支：`test/sql-injection-regression`
- 被测测试代码提交：`afdbc4cc1dc73d05065765de7d1cdfca5669929e`
- C 原始提交（直接继承，保留原作者与提交信息）：`ceaf810d00e9c51e8a0557678542e69cc1373a7e`
- 集成基线 / `main`：`01875bb37cecc5b9229310067d3cd274be440fcf`
- 测试环境：独立一次性 MySQL **8.0.46 / InnoDB / utf8mb4**；测试 schema 由本地一次性实例创建并在结束后删除，未使用生产数据库，未修改服务器配置。
- 原始日志：[`mysql-discovery22-booking5-20261221.txt`](./mysql-discovery22-booking5-20261221.txt)
- 日志 SHA256：`737a8077ba0d6cc98aa523218f02b19dce8fbe813975082e5ee89b2d23f0bfad`

## 1. B.4 专项测试表

| 测试编号 | 测试目的 | 测试条件 | 测试操作及输入 | 预期结果 | 实际结果 | 是否通过 | 测试代码位置 | 对应业务代码位置 | 测试版本 SHA | 原始测试日志路径 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SQLI-01（C 实现） | 验证引号、LIKE 通配符等特殊搜索文本按字面量处理，且不会跨实验室扩大结果。 | 甲实验室类别下建设备 `O'Brien 50% UV_A`（`OPT-1`）和相似对照设备 `OBrien 500 UVXA`（`OPT-2`）；乙实验室建设备 `OPT-3`，位置含 `Annex 80%`；使用甲实验室成员登录态。 | GET `/labs/<甲实验室>/equipment/devices/`，分别传入 `q=O'Brien`、`q=50%`、`q=UV_A`、完整名称、`q=80%`。 | 前四组只返回 `OPT-1`；`80%` 不返回乙实验室设备；分页 `count` 与当前页 ID 集合精确匹配，不把 `%`、`_` 解释为 SQL/LIKE 通配语义以外的注入语法。 | 集成后的 `EquipmentDiscoveryMySQLTests` 实际运行通过；断言的是返回对象 ID、数量和实验室范围，而非仅 HTTP 200。 | 通过 | `equipment/test_discovery_mysql.py:58`，方法 `test_search_treats_sql_special_characters_as_literal_text_within_lab` | `equipment/views.py:80-83`；`equipment/selectors.py:120-129` | `afdbc4cc1dc73d05065765de7d1cdfca5669929e` | `docs/verification/m4-b/sql-injection-regression/mysql-discovery22-booking5-20261221.txt` |
| SQLI-02（C 实现） | 用真实数据库调用观察 SQL 与参数，证明搜索词通过绑定参数进入查询。 | 使用 Django `connection.execute_wrapper` 观察设备表 LIKE 查询；搜索词为 `O'Brien optics`。 | GET 设备列表并传入 `q=O'Brien optics`；检查实际 SQL 文本和参数序列。 | 设备表 LIKE SQL 文本中不直接拼接完整搜索词；参数中存在完整绑定值 `%O'Brien optics%`。 | 包装器捕获到绑定参数且断言通过；该测试为真实 MySQL 调用链上的参数观察，不使用 Bandit 结果替代。 | 通过 | `equipment/test_discovery_mysql.py:77`，方法 `test_search_passes_quoted_term_to_mysql_as_a_bound_parameter` | `equipment/views.py:80-83`；Django ORM `Q(...__icontains=...)` 生成参数化 LIKE 查询 | `afdbc4cc1dc73d05065765de7d1cdfca5669929e` | 同上 |
| SQLI-03（B 实现） | 验证含 SQL 特殊字符的搜索词与类别、健康状态、预约开放状态组合时，结果严格等于全部条件交集。 | 甲实验室目标设备满足：目标类别、`AVAILABLE`、`booking_open=True`、无开放故障；另建搜索不匹配、类别不匹配、显式状态不匹配、预约开关关闭、开放故障导致有效健康条件不满足的对照设备；再建乙实验室同类目标对照设备。数据库约束 `equip_open_only_when_available` 要求非 `AVAILABLE` 设备必须 `booking_open=False`，因此显式状态反例同时满足该不变量。 | GET 设备列表，同时传入 `q=O'R"illy \ 50%_UV -- SELECT`、目标 `category` ID、`status=AVAILABLE`、`booking=open`。 | 分页总数为 1，当前页 ID 集合恰为目标设备；搜索、类别、状态、预约开放、开放故障及外实验室对照设备均不出现；请求前后设备业务行快照一致，不发生非预期写入、删除或状态变化。 | 实际返回 `count=1` 且 ID 集合等于 `[target.pk]`；所有对照资产号均未出现在响应中；设备行快照前后一致；InnoDB 表引擎断言通过。 | 通过 | `equipment/test_discovery_mysql.py:92`，方法 `test_sqli_03_special_search_intersects_all_equipment_filters` | `equipment/views.py:80-94`；`equipment/selectors.py:50-67`、`equipment/selectors.py:120-129`；`equipment/models.py:71-74` | `afdbc4cc1dc73d05065765de7d1cdfca5669929e` | 同上 |
| SQLI-04（B 实现） | 验证仅属于甲实验室的普通成员不能通过直接请求乙实验室设备列表并传入命中搜索词绕过隔离。 | 测试账号仅属于甲实验室，`is_staff=False`、`is_superuser=False`，且不是乙实验室成员；乙实验室独立建设备、类别和可被特殊搜索词命中的设备。随后给 `outside` 账号创建乙实验室 `LEADER` 成员关系作为正向对照。 | 先以甲实验室成员 GET `/labs/<乙实验室>/equipment/devices/?q=O'R"illy \ 50%_UV -- SELECT`；再以具备乙实验室权限的账号请求同一 URL 和查询。 | 按现有权限契约，未授权实验室资源返回 **404**（`ObjectAccessDenied` 映射为 404，以隐藏资源是否存在；普通 `AccessDenied` 才是 403），响应体不含乙实验室设备资产号、名称或类别名；授权账号返回 200、`count=1` 且仅含目标设备，证明搜索数据和条件本身有效；设备业务行不被 GET 改变。 | 拒绝请求实际为 404，响应体未包含受保护字段；授权正向对照实际为 200，分页 ID 集合为 `[foreign_device.pk]`；未修改权限契约。 | 通过 | `equipment/test_discovery_mysql.py:165`，方法 `test_sqli_04_cross_lab_direct_list_access_denied_with_matching_search` | `equipment/views.py:27-32`、`equipment/views.py:68-73`；`common/page_responses.py:141-147`；`equipment/selectors.py:120-129` | `afdbc4cc1dc73d05065765de7d1cdfca5669929e` | 同上 |

## 2. 实际执行记录

### 2.1 B 集成后的真实 MySQL 定向回归

在被测提交 `afdbc4cc1dc73d05065765de7d1cdfca5669929e` 上执行：

```powershell
& ".\.venv\Scripts\python.exe" "..\run_pr80_isolated_mysql.py" `
  equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests `
  equipment.test_booking_open_scope_mysql
```

包装器为一次性本地 MySQL 8.0.46/InnoDB 实例生成随机端口、临时 schema 和专用账号；其底层等价于：

```text
manage.py test equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests equipment.test_booking_open_scope_mysql --noinput --verbosity 2
```

实际结果（完整输出见原始日志）：

- Django 发现测试：**27** 项。
- `EquipmentDiscoveryMySQLTests`：**22/22 通过**（含 C 的 SQLI-01、SQLI-02，B 的 SQLI-03、SQLI-04，以及继承的设备页面测试）。
- `BookingOpenScopeMySQLTests`：**5/5 通过**，覆盖实验室、类别、健康状态、预约开放标记和数据库异常路径。
- 失败：**0**；错误：**0**；跳过：**0**。
- 耗时：**73.797 秒**。
- 结果：`OK`；临时测试 schema 已删除，一次性 MySQL 数据目录已清理。
- `git diff --check`：退出码 **0**，无空白错误。

说明：若直接以模块标签运行 `equipment.test_discovery_mysql`，由于该文件顶部导入并继承 `EquipmentPagesMySQLTests`，Django 还会把导入的基类作为同模块测试额外收集；本证据按交接口径使用 `EquipmentDiscoveryMySQLTests` 类标签统计为 22 项，并用 `equipment.test_booking_open_scope_mysql` 补充预约开放选择器回归。

### 2.2 C 原始结果与 B 集成结果的边界

- C 原始分支 `test/equipment-search-sql-parameters` / `ceaf810d00e9c51e8a0557678542e69cc1373a7e`：C 交接报告为独立 MySQL 8.0.46/InnoDB **20/20 通过，0 跳过，耗时 12.285 秒**。该结果属于 C 原始分支，本目录不将其改写为 B 的执行计数。
- B 未覆盖或弱化 C 的两项测试，直接继承 C 提交；B 新增 SQLI-03、SQLI-04，并在集成后的 `afdbc4c` 上实际执行上述 27 项定向回归。
- Ubuntu + MySQL 最终全量回归仍由 C 按团队发布计划执行；本次不替代全量回归，不重跑 Windows 全量回归。

## 3. 静态核查与安全结论

- 对 `equipment/` 生产代码检索 `.raw(`、`RawSQL`、`connection.cursor`、`cursor.execute`、`.extra(`、`executemany(`：生产代码无匹配；仅 `equipment/test_equipment_mysql.py` 在并发/锁测试中使用游标执行测试辅助 SQL。
- 设备搜索入口使用 Django ORM `Q(name__icontains=...) | Q(asset_code__icontains=...) | Q(model__icontains=...) | Q(location__icontains=...)`，类别、状态和预约开放条件均通过 ORM 过滤；未发现用户输入直接拼接进原生 SQL、动态 SQL 或 `.extra()` 的设备查询路径。
- 设备列表选择器以 `Equipment.objects.filter(lab_id=lab_id, category__lab_id=lab_id)` 作为实验室作用域；视图先执行 `_member()`，未通过成员校验时抛出 `ObjectAccessDenied`，现有页面装饰器将其映射为 404。
- 本次未修改运行时代码；分支相对 `main` 的代码变更仅为 `equipment/test_discovery_mysql.py`，另在本目录追加测试日志和 B.4 证据。
- 未发现实际 SQL 注入、查询语义被特殊输入改变或跨实验室列表隔离缺陷；未通过修改断言、弱化权限检查或改变 404/403 契约使测试通过。

## 4. 后续边界

- 本 PR 不自行合并，不冻结发布 SHA，不执行正式云端部署、生产迁移或演示数据初始化。
- 合并后由 C 将本分支纳入 Ubuntu + MySQL 最终全量回归。
- 服务器环境继续保持 READY；M4.B01 业务状态继续保持 `IN_PROGRESS`，直到团队按发布流程完成冻结、部署和正式验收。

# 设备搜索 SQL 注入与实验室隔离专项测试（B.4）

- PR：#88 `test(security): 补齐设备搜索SQL注入与跨实验室隔离专项回归`
- 分支：`test/sql-injection-regression`
- C 评审基线 HEAD：`98b161ce5e4b5b7503bc5bd4ee47b021a1530299`
- 本轮增量测试代码提交：`f213fde99eae5dbcaba29fe5edc480389b049045`
- 初始 B 集成测试代码提交：`afdbc4cc1dc73d05065765de7d1cdfca5669929e`
- C 原始提交（直接继承，保留原作者与提交信息）：`ceaf810d00e9c51e8a0557678542e69cc1373a7e`
- 集成基线 / `main`：`01875bb37cecc5b9229310067d3cd274be440fcf`
- 测试环境：独立一次性 MySQL **8.0.46 / InnoDB / utf8mb4**；临时 schema 与数据目录在每次测试后删除，未使用生产数据库，未修改服务器配置。
- 原始集成日志：[`mysql-discovery22-booking5-20261221.txt`](./mysql-discovery22-booking5-20261221.txt)
- PR #88 增量日志：[`mysql-sqli03-sqli04-incremental-20261221.txt`](./mysql-sqli03-sqli04-incremental-20261221.txt)
- 三份主证据 SHA256 清单：[`SHA256SUMS.txt`](./SHA256SUMS.txt)
- 新增增量日志与干净副本校验记录清单：[`SHA256SUMS-incremental.txt`](./SHA256SUMS-incremental.txt)
- 干净 worktree 校验原始记录：[`clean-worktree-sha256-60fbf9a.txt`](./clean-worktree-sha256-60fbf9a.txt)

## 1. B.4 专项测试表

| 测试编号 | 测试目的 | 测试条件 | 测试操作及输入 | 预期结果 | 实际结果 | 是否通过 | 测试代码位置 | 对应业务代码位置 | 测试版本 SHA | 原始测试日志路径 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SQLI-01（C 实现） | 验证引号、LIKE 通配符等特殊搜索文本按字面量处理，且不会跨实验室扩大结果。 | 甲实验室类别下建设备 `O'Brien 50% UV_A`（`OPT-1`）和相似对照设备 `OBrien 500 UVXA`（`OPT-2`）；乙实验室建设备 `OPT-3`，位置含 `Annex 80%`；使用甲实验室成员登录态。 | GET `/labs/<甲实验室>/equipment/devices/`，分别传入 `q=O'Brien`、`q=50%`、`q=UV_A`、完整名称、`q=80%`。 | 前四组只返回 `OPT-1`；`80%` 不返回乙实验室设备；分页 `count` 与当前页 ID 集合精确匹配，不把 `%`、`_` 解释为注入语法。 | 初始集成与 PR #88 增量代码中均保留 C 原断言；初始 22 项类测试全部通过。 | 通过 | `equipment/test_discovery_mysql.py:59`，`test_search_treats_sql_special_characters_as_literal_text_within_lab` | `equipment/views.py:80-83`；`equipment/selectors.py:120-129` | `f213fde99eae5dbcaba29fe5edc480389b049045` | `docs/verification/m4-b/sql-injection-regression/mysql-discovery22-booking5-20261221.txt` |
| SQLI-02（C 实现） | 用真实数据库调用观察 SQL 与参数，证明搜索词通过绑定参数进入查询。 | 使用 Django `connection.execute_wrapper` 观察设备表 LIKE 查询；搜索词为 `O'Brien optics`。 | GET 设备列表并传入 `q=O'Brien optics`；检查实际 SQL 文本和参数序列。 | 设备表 LIKE SQL 文本中不直接拼接完整搜索词；参数中存在完整绑定值 `%O'Brien optics%`。 | 包装器捕获到绑定参数且断言通过；该测试为真实 MySQL 调用链上的参数观察，不使用 Bandit 结果替代。 | 通过 | `equipment/test_discovery_mysql.py:78`，`test_search_passes_quoted_term_to_mysql_as_a_bound_parameter` | `equipment/views.py:80-83`；Django ORM `Q(...__icontains=...)` 生成参数化 LIKE 查询 | `f213fde99eae5dbcaba29fe5edc480389b049045` | 同上 |
| SQLI-03（B 实现，PR #88 增强） | 验证特殊搜索词与类别、显式健康状态、预约开放状态组合时，结果严格等于全部条件交集；并独立证明 `status=SUSPECTED_FAULT` 筛选生效。 | 甲实验室目标设备满足目标类别、`AVAILABLE`、`booking_open=True`、无开放故障；另建搜索不匹配、类别不匹配、显式状态不匹配、预约开关关闭、开放故障导致有效健康条件不满足的对照设备；再建乙实验室对照设备。数据库约束 `equip_open_only_when_available` 要求非 `AVAILABLE` 设备必须 `booking_open=False`。 | 第一组同时传入 `q=O'R"illy \ 50%_UV -- SELECT`、目标类别、`status=AVAILABLE`、`booking=open`；第二组保持相同 `q` 和类别，改传 `status=SUSPECTED_FAULT`、`booking=closed`。 | 第一组分页总数为 1，ID 集合恰为目标设备；第二组分页总数恰为 1，ID 集合仅为疑似故障设备 `health_miss`；健康但关闭预约、开放故障、搜索/类别不匹配及外实验室设备均不出现；请求前后设备业务行快照一致。 | PR #88 增量复跑通过：第一组和第二组断言均执行；临时移除显式状态过滤的变异验证中，第二组实际返回 3 条并触发 `count != 1` 失败，恢复运行时代码后通过。 | 通过 | `equipment/test_discovery_mysql.py:93`；第二组查询位于 `:158`，方法 `test_sqli_03_special_search_intersects_all_equipment_filters` | `equipment/views.py:80-94`；`equipment/selectors.py:50-67`、`equipment/selectors.py:120-129`；`equipment/models.py:71-74` | `f213fde99eae5dbcaba29fe5edc480389b049045` | 初始日志与 `mysql-sqli03-sqli04-incremental-20261221.txt` |
| SQLI-04（B 实现，PR #88 增强） | 验证仅属于甲实验室的普通成员不能通过直接请求乙实验室设备列表并传入命中搜索词绕过隔离；同时避免 HTML 转义导致名称断言假通过。 | 测试账号仅属于甲实验室，`is_staff=False`、`is_superuser=False`，且不是乙实验室成员；乙实验室设备名称包含唯一明文标识 `SQLI04-PLAIN-NAME` 和含引号/反斜杠/注释符的特殊搜索词；随后给 `outside` 账号创建乙实验室 `LEADER` 成员关系作为正向对照。 | 先以甲实验室成员 GET `/labs/<乙实验室>/equipment/devices/?q=...`；对响应做 HTML 实体解码后核对资产号、完整设备名、唯一明文标识和类别名均不存在；再以具备乙实验室权限的账号请求同一 URL 和查询，并在解码后的正向响应中核对相同标识和设备名存在。 | 按现有权限契约，未授权实验室资源返回 **404**（`ObjectAccessDenied` 映射为 404，以隐藏资源是否存在；普通 `AccessDenied` 才是 403），响应体不含乙实验室受保护字段；授权账号返回 200、`count=1` 且仅含目标设备；设备业务行不被 GET 改变。 | PR #88 增量复跑通过；未授权 404 与授权 200 均保留，HTML 解码后的负向/正向名称断言均通过，未修改权限契约。 | 通过 | `equipment/test_discovery_mysql.py:183`；明文标识位于 `:186`，负向解码断言位于 `:206`，正向解码断言位于 `:219` | `equipment/views.py:27-32`、`equipment/views.py:68-73`；`common/page_responses.py:141-147`；`equipment/selectors.py:120-129` | `f213fde99eae5dbcaba29fe5edc480389b049045` | `mysql-sqli03-sqli04-incremental-20261221.txt` |

## 2. 测试历史与本轮增量结果

### 2.1 已保留的历史结果

- C 原始分支 `test/equipment-search-sql-parameters` / `ceaf810d00e9c51e8a0557678542e69cc1373a7e`：C 交接报告为 MySQL 8.0.46/InnoDB **20/20 通过，0 跳过，耗时 12.285 秒**。该结果属于 C 原始分支。
- B 初始集成提交 `afdbc4cc1dc73d05065765de7d1cdfca5669929e`：真实 MySQL 执行 `EquipmentDiscoveryMySQLTests` 22 项与 `BookingOpenScopeMySQLTests` 5 项，合计 **27/27 通过，0 失败、0 错误、0 跳过，耗时 73.797 秒**；日志为 `mysql-discovery22-booking5-20261221.txt`。
- C 在 PR #88 评审基线 `98b161ce5e4b5b7503bc5bd4ee47b021a1530299` 上独立复跑相同 27 项：**27/27 通过，0 跳过，耗时 13.574 秒**。该结果由 C 提供，作为评审基线历史保留，不表述为 B 本轮整改后的实测结果。

### 2.2 PR #88 本轮增量复验

在测试代码提交 `f213fde99eae5dbcaba29fe5edc480389b049045` 上，使用一次性独立 MySQL 8.0.46/InnoDB 执行：

```powershell
& ".\.venv\Scripts\python.exe" "..\run_pr80_isolated_mysql.py" `
  equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_sqli_03_special_search_intersects_all_equipment_filters `
  equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_sqli_04_cross_lab_direct_list_access_denied_with_matching_search
```

实际结果（完整输出见 `mysql-sqli03-sqli04-incremental-20261221.txt`）：

- 发现并执行 **2** 项测试：SQLI-03、SQLI-04。
- 通过 **2**；失败 **0**；错误 **0**；跳过 **0**。
- 耗时 **6.383 秒**；结果为 `OK`。
- `git diff --check` 退出码 **0**。
- 临时 schema 已删除，一次性 MySQL 数据目录已清理。

### 2.3 SQLI-03 断言有效性的临时变异验证

为确认第二组 `status=SUSPECTED_FAULT&booking=closed` 查询不是无效断言，曾在隔离本地工作区临时移除 `equipment/views.py` 中显式 `status` 过滤。仅运行 SQLI-03 时，测试如预期失败：第二组分页实际返回 3 条设备，断言 `count == 1` 失败（`AssertionError: 3 != 1`）。随后立即通过 Git 恢复 `equipment/views.py`，最终提交中不含任何运行时代码变异，`git diff main...HEAD -- equipment/views.py` 为空。

## 3. PR #88 评审整改说明

### P2-1：证据文件 SHA256 跨平台校验

- 仓库根 `.gitattributes` 已有 `* text=auto` 与 `*.md text eol=lf`，但未统一覆盖证据目录中的 `*.txt`；Windows 工作区可能出现 `w/crlf`，而 Git 索引/干净克隆保存 LF blob，导致直接用工作区字节生成的摘要在 C 的干净副本中失败。
- 本目录新增局部 `.gitattributes`，仅对 `docs/verification/m4-b/sql-injection-regression/` 下的 `*.md`、`*.txt` 设置 `text eol=lf`，不改变其他历史证据目录。
- 证据文本已统一为 LF；`SHA256SUMS.txt` 的三份主证据摘要按 **Git 索引/提交 blob 的实际字节**重新生成，而不是按 Windows 工作区可能被转换的 CRLF 字节生成。
- 主清单覆盖：`README.md`、`mysql-discovery22-booking5-20261221.txt`、`git-diff-check.txt`；新增增量日志单独列入 `SHA256SUMS-incremental.txt`。
- 整改提交 `60fbf9a18ede92d7da50d874beba0e5c973d2a8b` 后，已使用临时 Git worktree 创建 detached 干净副本，并以 Git for Windows 自带 `sha256sum -c` 执行等价于 `shasum -a 256 -c SHA256SUMS.txt` 的校验；三份主证据均为 OK，原始输出归档为 `clean-worktree-sha256-60fbf9a.txt`，归档提交后的最终 HEAD 复验结果同步记录在 PR #88 整改评论中。

### P2-2：SQLI-03 健康状态筛选独立验证

- 保留第一组 `AVAILABLE + open` 交集断言和全部既有对照设备。
- 新增第二组相同特殊搜索词、相同类别下的 `SUSPECTED_FAULT + closed` 查询，精确断言仅返回 `health_miss`，分页总数为 1。
- 第二组同时排除目标设备、搜索/类别不匹配设备、健康但关闭预约设备、开放故障设备和外实验室设备。
- 临时移除显式状态过滤会使该查询返回多条并导致测试失败，证明新增断言能捕获状态筛选缺失。

### P3：SQLI-04 响应内容断言

- 设备名称加入唯一且无需转义的明文标识 `SQLI04-PLAIN-NAME`。
- 未授权响应先经 `html.unescape` 解码，再断言完整设备名、明文标识、资产号和类别名不存在。
- 授权正向响应同样解码，并断言相同明文标识与完整设备名存在，证明该标识和名称断言能够识别目标设备，而不是因 HTML 转义形成假通过。
- 现有 404 权限契约和授权账号 200 正向对照均未改变。

## 4. 静态核查与安全结论

- 对 `equipment/` 生产代码检索 `.raw(`、`RawSQL`、`connection.cursor`、`cursor.execute`、`.extra(`、`executemany(`：生产代码无匹配；仅测试文件在并发/锁测试中使用游标执行测试辅助 SQL。
- 设备搜索使用 Django ORM `Q(name__icontains=...) | Q(asset_code__icontains=...) | Q(model__icontains=...) | Q(location__icontains=...)`，类别、状态和预约开放条件均通过 ORM 过滤；未发现用户输入直接拼接进原生 SQL、动态 SQL 或 `.extra()` 的设备查询路径。
- 设备列表选择器以 `Equipment.objects.filter(lab_id=lab_id, category__lab_id=lab_id)` 作为实验室作用域；视图先执行 `_member()`，未通过成员校验时抛出 `ObjectAccessDenied`，现有页面装饰器将其映射为 404。
- 本轮未修改运行时代码；分支相对 `main` 的变更仅为 `equipment/test_discovery_mysql.py` 与本证据目录。
- 未发现实际 SQL 注入、查询语义异常或跨实验室列表隔离缺陷；未通过修改断言、弱化权限检查或改变 404/403 契约使测试通过。

## 5. 后续边界

- 本 PR 不自行合并，不冻结发布 SHA；合并后由 C 纳入 Ubuntu + MySQL 最终全量回归。
- 不重跑 Windows 全量回归，不修改服务器配置，不执行正式云端部署、生产迁移或演示数据初始化。
- 服务器环境继续保持 READY；M4.B01 业务状态继续保持 `IN_PROGRESS`，直到团队按发布流程完成冻结、部署和正式验收。

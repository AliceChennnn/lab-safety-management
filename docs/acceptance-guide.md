# M4 人工验收数据初始化指南

适用版本为包含 PR #84 及 `seed_acceptance_data` 的固定版本。所有演示写入通过现有账号、组织、设备、资格、预约、请假、故障、通知及公告业务入口执行。初始化请在本项目 Web、到期任务和提醒任务停止后执行，完成后再启动服务。

## 1. Windows 本地验收

本地验收库固定为 `lab_safety_acceptance`，应用连接沿用现有开发 settings。由本机数据库管理员一次性创建独立库并为本机专用账号授予该库权限。例如 A 已使用以下授权（其他数据库及权限不变）。

```sql
CREATE DATABASE IF NOT EXISTS lab_safety_acceptance CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
GRANT ALL PRIVILEGES ON lab_safety_acceptance.* TO 'lab_safety_dev_user'@'127.0.0.1';
```

使用已有环境配置脚本加载本机连接，再仅覆盖当前 PowerShell 进程的数据库名及演示初始化变量。脚本路径按成员自己的环境填写。

```powershell
. 'F:\Projects\lab-safety-env.ps1'
$env:MYSQL_DATABASE = 'lab_safety_acceptance'
$env:DJANGO_SETTINGS_MODULE = 'config.settings'
$env:LAB_SAFETY_ACCEPTANCE_SEED = 'local'
$env:LAB_SAFETY_ACCEPTANCE_PASSWORD = 'A1' + [guid]::NewGuid().ToString('N')
& .\.venv\Scripts\python.exe manage.py migrate --noinput
& .\.venv\Scripts\python.exe manage.py check
& .\.venv\Scripts\python.exe manage.py seed_acceptance_data
```

首次执行前妥善保存本机独立随机演示密码。A 本次实际验收库的演示密码已单独保存在本机 DPAPI 加密文件 `%TEMP%\lab-safety-acceptance-demo.dpapi`，用当前 Windows 用户在本机终端读取即可（切勿粘贴到仓库或截图）。演示账号共用本次环境生成的随机密码，仅用于本次受控验收。

```powershell
$demoSecure = Get-Content "$env:TEMP\lab-safety-acceptance-demo.dpapi" | ConvertTo-SecureString
[System.Net.NetworkCredential]::new('', $demoSecure).Password
Remove-Variable demoSecure
```

初始化后的服务运行只需数据库连接，移除初始化授权变量和演示密码环境变量即可。

```powershell
Remove-Item Env:LAB_SAFETY_ACCEPTANCE_SEED -ErrorAction SilentlyContinue
Remove-Item Env:LAB_SAFETY_ACCEPTANCE_PASSWORD -ErrorAction SilentlyContinue
& .\.venv\Scripts\python.exe manage.py runserver
```

原开发库继续保留。重新打开此前开发环境时，加载原脚本即可恢复原连接；切换验收库时每次明确设置 `MYSQL_DATABASE`。

## 2. Ubuntu 云端首次受控演示初始化（B 执行）

参照 [部署手册](deployment-guide.md) 第 5 节。遵循固定版本部署、空库基线核查及备份、使用迁移账号迁移、使用应用账号检查、演示数据初始化、静态资源准备、启动 Web、HTTPS 验证、启用定时任务的顺序。初始化仅适用于专门批准用于首次演示的空 `lab_safety_prod`，要求无已有业务账号、申请、通知、审计、会话等数据。由 B 确认演示实例与既有应用隔离并负责云端验收。

在部署手册 5.3 节应用账号检查通过后、启动服务前执行以下命令。使用独立应用账号 `lab_safety_app`，加载已有生产环境文件，不改变生产安全 settings。生产 settings 默认拒绝初始化，须同时指定 `--cloud-demo` 和独立授权环境变量。

```bash
sudo -u lab-safety env -i \
  PATH=/opt/lab-safety/current/venv/bin:/usr/local/bin:/usr/bin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    export DJANGO_SETTINGS_MODULE=config.production_settings
    export LAB_SAFETY_ACCEPTANCE_SEED=cloud-demo
    read -rs -p "独立随机演示密码（至少 8 字符、含英文字母与数字）: " LAB_SAFETY_ACCEPTANCE_PASSWORD
    printf "\n"
    export LAB_SAFETY_ACCEPTANCE_PASSWORD
    /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py seed_acceptance_data \
      --cloud-demo --settings=config.production_settings
    unset LAB_SAFETY_ACCEPTANCE_PASSWORD LAB_SAFETY_ACCEPTANCE_SEED
  '
```

在可信终端或密码管理器中独立随机生成云端演示密码（例如 `python -c 'import secrets; print("A1"+secrets.token_urlsafe(24))'`），与 A 的本地演示密码分开。演示密码及初始化授权变量无需写入生产环境文件。只有在该命令成功退出后才继续部署手册的静态资源、Web、HTTPS、定时任务等后续步骤。

## 3. 账号与数据分布

| 用户名 | 初始角色及验收职责 |
| --- | --- |
| `demo_admin` | 平台管理员，平台工作台、建组审批、账号停用、治理、审计 |
| `demo_lin` | 材料实验室负责人、光电实验室普通成员；简介编辑及各类审批 |
| `demo_zhou` | 材料实验室第二位负责人，交叉审批 |
| `demo_sun` | 光电实验室唯一负责人、材料实验室普通成员 |
| `demo_qian` | 环境化学实验室正式负责人，已停用，验证无有效负责人统计 |
| `demo_chen` | 材料及光电成员；有效临时资格、待审预约、正常使用演示 |
| `demo_wang` | 材料成员；待审资格、已批准预约、待审请假 |
| `demo_liu` | 材料成员；有效资格、未来预约、故障记录 |
| `demo_zhao` | 材料成员；历史取消预约、已批准请假及取消回执 |
| `demo_he` | 光电与环境化学成员 |
| `demo_xu` | 材料成员；启动使用后停用账号演示 |
| `demo_guest` | 未加入实验室，预置创建与加入待审批申请 |

| 实验室 | 初始数据 |
| --- | --- |
| 先进材料与微纳表征实验室 | 双负责人、3 类别、12 台设备。正常、疑似故障、已确认故障、维修后未开放预约、归档设备均可核对。跨实验室成员及五类当地审批入口完备。 |
| 光电信息与传感实验室 | 单负责人、2 类别、3 台设备，成员包括材料负责人。 |
| 环境化学分析实验室 | ACTIVE，1 类别、1 台设备，唯一正式负责人已停用。 |
| 旧版基础物理教学实验室 | ARCHIVED 实验室及已结束成员关系，保留治理历史。 |

预约、资格到期、请假及提醒按执行时刻动态生成。命令输出两条实时使用演示的预约 ID 和本地时段。其余预约含待审、已批准及已取消记录；系统公告、站内通知及审计由业务流程产生。

## 4. 连续人工演示流程

1. **平台管理员**登录 `/platform/login/`，查看平台工作台的无有效负责人数量、待审建组申请、账号治理和审计。可审批 `demo_guest` 的建组申请，也可留给演示最后处理。初始环境化学实验室应为运行中且无有效负责人。
2. **负责人** `demo_lin` 登录材料实验室，编辑简介并确认成功提示；再次提交完全相同简介，审计新增数应为 0。通过 `demo_chen` 确认最新简介可见，普通成员无法编辑。负责人工作台应显示加入、资格、预约、请假和设备策略待办。
3. **设备与预约**，以 `demo_wang` 搜索基础测量类别、打开精密电子天平周视图；查看已批准的未来预约，并以另一成员在相同时段尝试预约，核对冲突反馈及同类可用设备推荐、预填后正常确认。以 `demo_lin` 审批 `demo_chen` 的扫描电子显微镜待审预约，确保时段及资格仍有效。
4. **资格、请假、交叉审批**，以 `demo_lin` 审批 `demo_wang` 的显微表征资格、审批待审请假；查看 `demo_zhao` 已批准请假及被取消预约回执。以 `demo_zhou` 审批 `demo_lin` 提交的基础测量类别审批方式变更（实时使用演示之后执行，避免改变演示设备预约方式）；核查申请、通知与审计关联。
5. **故障**，超声清洗机为疑似故障，台式离心机已确认故障，恒温干燥箱维修完成但预约仍关闭。以成员对正常设备首报故障，再由负责人确认及处理；核查新增故障审计、公告和通知。避免对下节两台实际使用演示设备提前报障。

### 实时使用、停用及安全停止

初始预约均为未来已批准预约。以命令输出、各账号“我的预约”页面的实际时段为准；两笔预约在同一整点/半点开始，持续一小时。初始化命令立即返回，真实使用由人员在合法开始窗口操作。

| 场景 | 账号 | 设备 |
| --- | --- | --- |
| 正常结束 | `demo_chen` | 数字万用表（先进材料实验室） |
| 停用后实际占用 | `demo_xu` | 精密电子天平（先进材料实验室） |

1. 在预约开始后 15 分钟内，`demo_chen` 登录，进入对应预约，确认现场安全后开始实际使用；随后选择正常结束、实际安全停止并提交。个人历史、负责人监控与审计应显示已结束使用，相应占用已释放。
2. 在同一合法窗口，`demo_xu` 登录并开始精密电子天平实际使用。由 `demo_admin` 停用 `demo_xu`，确认旧会话无法继续操作、负责人监控仍显示实际占用及账号停用异常，设备不会因权限撤销自动释放。
3. `demo_lin` 根据现场已确认安全停止的事实进入实际使用监控，执行代结束、填写理由并确认实际安全停止。验证占用释放、使用历史、账号停用和代结束审计。操作前不得把真实设备尚未停止描述为已停止；课堂演示使用虚构设备数据。
4. 错过开始窗口时，通过正常预约页面选择新的未来连续整点/半点时段（若已修改审批方式，先由其他负责人批准）；待时段开始再操作。对于已停用账号，须由平台管理员依法恢复账号并重新登录，重新预约；原预约与实际占用历史保留。不要直接改时间、状态或系统时钟。

## 5. 重复执行及重新初始化

完成标记为平台公告“M4 验收数据初始化完成”。重复执行会识别已完成且账号集合匹配的数据，安全返回，不重置密码或刷新历史日期；其他非空库（含未完成初始化）一律拒绝写入。

需要全新一轮数据时，先停止本项目的服务和任务、保留当前验收库备份。由本机管理员核实目标、按明确单独授权重建新的空验收库并执行迁移，再生成新的随机演示密码和种子数据。命令本身不提供删除、覆盖、强制重新初始化参数。云端正在使用的数据库不可通过该命令重置；须由 B 按部署手册另行维护和验收。

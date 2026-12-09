# 校园科研实验室安全与设备预约管理平台

NIS3368 安全开发模型及安全编程 · 小组项目

多实验室组织、认证、设备与资格、预约、实际使用、故障、请假、公告通知及审计；安全优先、动态授权与并发一致性。当前 M1，已合并 v1.2-MVP 需求基线（PR #1），本分支 v1.3-MVP 为待评审候选，Django 尚未初始化。材料为 AI 辅助的内部开发评审稿，不声称为独立课程交付；正式材料按教师要求完成。

## 技术路线

Django 单体、MySQL InnoDB、Django Templates + HTML/CSS/JS。候选 Python 3.13.x/venv；A 的 Windows 已安装 Django 5.2.20、mysqlclient 2.3.2、Bandit 1.9.4，其他平台未验证。Windows/macOS 本地独立库；华为云 Ubuntu 22.04.5 最终部署，Nginx、应用服务待验证。尚无项目启动命令，先评审再初始化。

## 分工

A：ORG/NOTICE/LEAVE、common 与协调；B：AUTH/EQUIP/QUAL/AUDIT、安全编码；C：RES/USAGE/FAULT、集成测试。各自实现、测试、交叉评审。跨模块写入由触发业务负责人组织 workflows；不直接修改 main，不自动提交、推送或合并。

## 文档索引

- [项目章程](docs/charter.md)
- [业务规则](docs/business-rules.md)：258原编号及24安全需求
- [SRS](docs/SRS.md)：24正常用例、12滥用用例、24安全需求
- [SDD](docs/SDD.md)：设计、事务及安全机制
- [数据字典](docs/data-dictionary.md)：23个暂定模型
- [接口约定](docs/interfaces.md)：公共接口候选
- [威胁模型](docs/threat-model.md)：DFD 源、20条候选威胁与验证索引
- [22 份 PlantUML 源文件](docs/uml/)及[对应的 22 张 SVG](docs/img/)。本轮修订的三张活动图和两张时序图已重新渲染，待成员核对。
- [开发规范](AGENTS.md)；[进度](docs/PROGRESS.md)

首版不包含物理设备控制、活动考勤、在线培训考试、维修工单、实时通信；计划策略变更、线上管理员密码重置、可视化预约日历延后。验收目标为10模块、24安全需求可追踪、STRIDE 六类、≥20功能测试及≥5安全测试、Bandit 高危整改和部署检查；均待实施。

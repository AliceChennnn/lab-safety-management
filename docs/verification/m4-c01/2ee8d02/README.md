# Ubuntu + MySQL 最终全量回归

实际被测提交 `2ee8d02b046a26c7cae873c3d11bb9f010035cce`。从该提交执行 git archive 导出源码，校对 tar 内嵌提交号，并在 Ubuntu 端核对源码包 SHA256 为 `1270d4776b4a0ced5fe7ad62b83daab84ea6a7d15e821df7092aed6b72805119`。

在本机托管的独立 Ubuntu ARM64 虚拟机中运行，MySQL 使用专用本地账号和新建数据库。版本、隔离级别、UTC 执行时间见 [环境与迁移输出](migration.txt)。正式云主机未参与本轮执行。

| 验收项 | 结果 |
|---|---|
| 系统与迁移 | Django check、makemigrations --check --dry-run 通过；空库 38 项迁移通过，migrate --check 通过。 |
| 全量业务回归 | `python manage.py test --noinput -v 2`，1637/1637 通过，206.170 秒，零失败、错误和跳过。见 [逐项执行日志](full.txt)。 |
| 设备搜索专项 | 四项分别通过，已逐条匹配测试方法、所在类和 ok 状态。见 [执行结果摘录](focus.txt)。 |
| Windows 历史偶发项 | 提醒授权详情链接用例本次在 Ubuntu 全量中通过。Windows 原首轮及定向复测记录沿用 #87。 |

本轮结论限于上述被测 SHA 的应用集成验收。全组冻结、正式部署及真实云端验收分别确认。

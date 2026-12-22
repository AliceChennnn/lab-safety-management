# 2026-12-22 正式部署补充验收定位

正式发布 SHA `2ee8d02b046a26c7cae873c3d11bb9f010035cce`。执行人为B，证据来自《M4-B01-正式部署报告-20261222.md》、首发证据包的解包目录和《M4-B01-补充验收报告-20261222.md》及补充证据包。以下路径以课程交付材料中 `M4-B01-supplement-evidence-20261222.zip` 内部目录为基准。首发 zip 本体当前目录未附，已核验其解包目录的完整清单。

- 补充 zip SHA256 `3a56d580622bba0b0d3433b509745b9fd12a15b243f8471eb4505c5b86750a5a`，与同目录 sidecar 和原解压验证记录一致。
- 本轮按补充 zip 内 SHA256SUMS.txt 核验39项，39项匹配。首次部署解包目录 SHA256SUMS.txt 核验186项，186项匹配；此清单自身SHA256为 `8b00713d1d3598413b319adfff02e56a8339bdf6de7e1311e99d311e94bc707c`。
- 补充包附带的敏感扫描记录为 `M4-B01-supplement-final-zip-sensitive-scan.txt`，B记录37个文本文件及3个独立截图，扫描通过。原始资料由成员受控存放。

## EV-33 正式 HSTS及课堂证书

| 原始文件 | 核对记录 |
|---|---|
| evidence/server-logs/20-hsts-precheck.log | HSTS=0，W004，首次HTTPS响应没有HSTS |
| evidence/server-logs/22-hsts-enable-initial-3600.log、22-hsts-config-diff.txt | 初次修改步骤报错，配置保持原值 |
| evidence/server-logs/23-hsts-enable-initial-3600.log、23-hsts-config-diff.txt | 修正脚本成功设置3600秒，W004消除，仍有W005、W021 |
| evidence/server-logs/24-hsts-final-include-preload.log | L30–32 生效值3600、True、True；L49–50 输出 System check identified no issues (0 silenced).、CHECK_DEPLOY_FINAL_RC=0；L63 strict-transport-security: max-age=3600; includeSubDomains; preload |
| evidence/browser/windows-tunnel-https-check.txt | L11 证书有效期至2026-12-28 16:27:51 +08:00；L13证书链及主机名验证PASS；L14登录页200、L20 CSRF表单、L22 CSS 200；登录后的工作台、CSRF退出及匿名跳转见L26列出的截图和B补充验收报告§2.5 |
| evidence/server-logs/26-final-health-after-browser.log、29-final-readonly-status.txt | 最终状态复核，29文件L6 current仍指向冻结SHA，服务正常 |

课堂私有域名未提交公共HSTS preload列表，响应包含指令。2026-12-28上午课堂汇报在证书有效期内，后续使用须到期前续签并验证信任链。

## EV-34 首次自动备份

原始文件 `evidence/server-logs/21-backup-automatic-timer.log`。

- L30、L72–75确认2026-12-22 03:30:00（UTC+8）自动触发、03:30:01完成，Result=success、ExecMainStatus=0。
- L99–108确认备份文件与校验文件权限0600、服务账号所有，SHA256与文件名绑定且gzip完整性检查退出码0。
- 首发手动备份与隔离恢复仍见EV-30/31；本次自动备份未单独执行恢复。

## EV-35 部署配置测试维护

[PR #89](https://github.com/AliceChennnn/lab-safety-management/pull/89) 合并 SHA `d2a8ec33db40790b8c3f2da368a308972b0d0353`，最终 HEAD `ad95215dfb443e3a0fd549d971a535a9f6491687`。最终测试文件 Git blob `f7c3873f8206a8baa53d505bcd91b225baa1a520`。

B在[第四轮整改回应](https://github.com/AliceChennnn/lab-safety-management/pull/89#issuecomment-7946478368)记录三环境29/29（33.247、33.828、33.545秒），第四轮变异20/20、第三轮历史16/16（按修订后GFM预期）、第二轮历史18/18，GFM渲染对照18/18。C提出边界问题及B回应记录于PR讨论，实质安全断言和编号、状态、证据校验完整保留。补充zip内 `evidence/test-coupling/` 是前期复现及候选测试维护证据，最终结果以PR最后的记录为准。

[返回证据索引](../evidence-index.md)

# PR #81 最终定向整改浏览器回归（2026-12-20）

本目录是最终整改版本（基线 `ff3c37a` + 本轮 `ReservationForm.clean` 安全时间转换与空推荐文案统一）独立新增的实际浏览器证据，不复用历史截图；历史 `../review-remediation/`、`../merge-walkthrough.json`、`../week-merge-mobile.png` 等均未作为本轮证据。

- 环境：PR #81 worktree runserver + 一次性本地 MySQL 8.0/InnoDB，内置 Chromium 493×644；一次性环境已停止清理。
- 真实 MySQL 定向测试：`reservation.test_review_remediation_mysql` **6/6 通过（1.716 秒）**。
- 结构化记录见 `walkthrough.json`。

| 重点 | 结果 | 本轮截图 |
| --- | --- | --- |
| 非法日期及极端时间输入不 500 | 通过：非法/不存在日期进入安全访问提示；实际 POST 开始/结束极端时间分别显示“预约时间无效。” | `final-invalid-week-date.png`、`final-invalid-week-format.png`、`final-extreme-prefill-query.png`、`final-extreme-start-post.png`、`final-extreme-end-post.png` |
| 周视图提交失败进入普通预约页 | 通过：保留 14:00-15:00，无 `slot_starts`，冲突提示与推荐展示 | `final-week-slot-selected.png`、`final-week-conflict-create.png` |
| 手动修改时间再次提交 | 通过：改 16:00-17:00 → 查询无占用 → 确认页无 `slot_starts` → 提交成功 `/labs/1/my-reservations/6/` | `final-week-manual-availability.png`、`final-week-manual-confirm.png`、`final-week-manual-resubmitted.png` |
| 连续选段及时间预填 | 通过：12-23 10:00/10:30 自动填入 10:00-11:00，规范带时区预填链接，确认页预填并提交成功 `/labs/1/my-reservations/7/` | `final-week-view.png`、`final-week-normal-selected.png`、`final-week-prefill-link.png`、`final-week-prefill-confirm.png`、`final-week-prefill-submitted.png` |
| 查询、确认、正式提交按钮文案 | 通过 | `final-availability-next-step.png`、`final-confirm-page.png`、`final-week-view.png` |
| 推荐设备审批方式 | 通过：自动/人工类别分别显示“审批方式：自动审批/人工审批” | `final-recommendation-auto.png`、`final-recommendation-manual.png` |
| 空推荐与查询不可用提示 | 通过：空结果与创建页同口径；临时表名异常模拟显示“推荐查询暂时不可用”后恢复 | `final-recommendation-empty.png`、`final-recommendation-unavailable.png` |

说明：极端 POST 场景通过浏览器页面内构造带 CSRF 的 POST 请求实际提交（浏览器原生 datetime-local 无法表达 `+14:00` 等带时区字符串），页面实际返回字段错误而非 500；定向测试同时断言 HTTP 400 及正常时间提交 302 无回归。
# PR #81 A 侧评审整改后浏览器回归（2026-12-20，本轮）

本目录只保存本轮（评审整改后）实际浏览器证据；历史走查证据位于 `docs/verification/m4-b/merge-walkthrough.json` 及 `week-merge-mobile.png`、`week-prefill-merge-mobile.png`、`availability-conflict-merge-mobile.png`、`candidate-prefill-merge-mobile.png` 等文件，未作为本轮结果复用。

- 基线：`feature/reservation-week-view` `f91562f` + 本轮工作树缺陷修复（`availability.html` 空推荐提示及对应测试）。
- 环境：PR #81 worktree runserver + 一次性本地 MySQL 8.0/InnoDB；内置 Chromium，493×644；一次性库与 runserver 已停止清理。
- 定向测试：真实 MySQL 运行 `reservation.test_review_remediation_mysql`，5/5 通过（1.392 秒）。

## 验收项

| # | 重点 | 结果 | 说明 | 截图 |
| --- | --- | --- | --- | --- |
| 1 | 非法日期 / 格式正确但不存在日期不 500 | 通过 | 4 个 URL 均进入“访问提示 / 输入无效，请检查后重试。”，无 500 | `review-invalid-week-format.png`、`review-invalid-week-date.png`、`review-invalid-create-format.png`、`review-invalid-create-date.png` |
| 2 | 周视图选段提交失败进入普通预约页 | 通过 | 选 12-22 14:00/14:30 后注入其他成员 14:00-15:00 占用，提交落入普通预约页并保留时段，提示冲突，无 `slot_starts` | `review-week-slot-selected.png`、`review-week-conflict-landed-create.png` |
| 3 | 普通预约页手改时间后重新提交 | 通过 | 手改 16:00-17:00 → 查询无占用 → 确认页无 `slot_starts` → 提交成功，详情 `/labs/1/my-reservations/6/` | `review-week-manual-modified-availability.png`、`review-week-manual-confirm.png`、`review-week-manual-resubmitted.png` |
| 4 | 查询/确认/正式提交按钮文案 | 通过 | 查询页“下一步：确认预约”，确认页“正式提交预约”，周视图“正式提交预约” | `review-availability-next-step.png`、`review-confirm-page.png`、`review-week-view.png` |
| 5 | 同类设备推荐展示审批方式 | 通过 | 自动类别显示“审批方式：自动审批”；人工类别显示“审批方式：人工审批” | `review-recommendation-auto.png`、`review-recommendation-manual.png` |
| 6 | 无推荐结果与推荐查询不可用提示 | 通过 | 空结果显式提示；临时重命名 `leave_leaverequest` 模拟真实查询异常显示“推荐查询暂时不可用”，随后恢复 | `review-recommendation-empty.png`、`review-recommendation-unavailable.png` |
| 7 | 周视图正常选段、预填及提交无回归 | 通过 | 选 12-23 10:00/10:30 自动填入 10:00-11:00；预填链接仅含带时区 ISO 的 `start_at`/`end_at`；确认页预填并提交成功，详情 `/labs/1/my-reservations/7/` | `review-week-view.png`、`review-week-normal-selected.png`、`review-week-prefill-link.png`、`review-week-prefill-confirm.png`、`review-week-prefill-submitted.png` |

## 本轮发现并整改的缺陷

- `reservation/templates/reservation/availability.html`：时段查询冲突且无同类推荐时，冲突分支仅渲染推荐 partial，未显示空结果提示。已补充“当前没有符合条件的同类设备，可修改时段或返回设备列表查看其他设备。”，与“推荐查询暂时不可用”区分。
- `reservation/test_review_remediation_mysql.py`：扩展 availability 场景的空推荐与推荐查询不可用断言；真实 MySQL 定向 5/5 通过（1.392 秒）。

结构化记录见 `walkthrough.json`；C 侧开始受阻推荐联调需求见 `../c-blocked-start-integration.md`。
# 公墓迁葬施工地块封闭范围的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`route-cemetery-access` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-plot-survey` | `packet`、`accepted`、`rejected` |
| 2 | `show-source-rejections` | `next_position`、`rejected` |
| 3 | `publish-plot-map` | `version` |
| 4 | `route-cemetery-access` | `outcome`、`match_ids` |
| 5 | `capture-field-route` | `case`、`created` |
| 6 | `flag-evidence` | `incident_sequence` |
| 7 | `route-cemetery-access` | `outcome` |
| 8 | `replay-observation` | `result_changed`、`live_outcome` |
| 9 | `review-observation` | HTTP 409 |
| 10 | `clear-evidence` | `incident_sequence` |
| 11 | `stage-plot-survey` | `packet`、`accepted`、`rejected` |
| 12 | `publish-plot-map` | `version` |
| 13 | `route-cemetery-access` | `outcome`、`match_ids` |
| 14 | `restore-plot-map` | `version`、`restored_from` |
| 15 | `route-cemetery-access` | `outcome`、`match_ids` |
| 16 | `review-observation` | `verdict`、`ordinal` |

## 地块受限面积指数与交底单

`plot-restriction-index` 可在任意版次回读，缺省读取当前在场版次。

| 输入字段 | 说明 |
| --- | --- |
| `version` | 可选；钉住历史版次时不叠加当前撤回覆盖层，回读该版发布时的结果 |
| `plot` | 可选；仅回读一个地块，未知地块返回 404 `plot_unknown` |
| `limit` / `after` | 分页，`limit` 取 1–2500，`after` 为上一页末个地块标识 |

响应中 `site` 为全场汇总（按面积求和后再算占比），`plots[]` 逐项给出 `restricted_area_sqm`、`total_area_sqm`、`restricted_ratio`、`band`、`delta_sqm`、`changed` 与 `sub_square_metre`。`band` 取 `below_30`、`between_30_and_60`（含边界）或 `above_60`。相邻更正折叠为一片，净增减为 0 但证据替换时 `changed` 仍为真。

交底流程：

1. 当前版次调用 `record-plot-briefing`，提交 `plot` 与可选 `note`，服务冻结版次、撤回序列号、受限面积和档位。
2. 现场持该交底单期间，若该地块的记录收到晚到的硬性撤回（`flag-evidence`，`effect=block`），再次回读当前版次时该地块 `briefing.rebrief_required` 为真、`disposition` 为 `hold_briefed_value_pending_rebrief`，并在 `late_withdrawn_records` 列出撤回记录；交底值保留且不得据此放行。
3. 处置完成后重新调用 `record-plot-briefing` 即刷新交底值并清除待交底标记。对历史版次记录交底单返回 409 `version_not_live`。

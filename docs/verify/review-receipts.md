# 审阅接手、分析与视频复核的验收

[#276](https://github.com/hezhongtang/annotation-everything/issues/276) 对应 C11、C12 和 C14 的接收会话部分。以下是合成用例及预期结果，实际通过范围以同版本验证记录为准。分析、文档和成片用独立审阅，序号只在各自的队列内解释。

## 合成审阅的中英文对照

`tests/test_session_receipt.py` 使用审阅 `3333333333333333`，接收方为 `Claude Code` 的 `session-a`。绑定标识由该次测试分配。第 1 批要求 `target=review`。先看接收方的 `state` 和 `receipt`，再看批次阶段。批次进入 `claimed` 时，处理记录可以显示「处理中」，接收方此时可能仍显示「接手未确认」。

| 动作 | 判定依据 | 中文 | English |
| --- | --- | --- | --- |
| 等待型监听存活，尚未领取 | 接收方 `waiting` | 等待中 | Waiting |
| 审阅人提交 | 批次 `pending` | 等待接收 | waiting to be claimed |
| 缺监听或桌面拒绝投递 | 接收方 `unavailable`，保留提交 | 接收不可用 | Receiving unavailable |
| 桌面接受投递或仅有领取记录 | 接收方 `unconfirmed` | 接手未确认 | Takeover unconfirmed |
| 初改领取后，绑定会话确认 | 第 1 批 `draft`，接收方 `processing`，回执 `confirmed` | 处理中 | Processing |
| 初改逐条记录后收尾 | 批次 `drafted`，等审阅人决定 | 已初改·待复核 | drafted, waiting for review |
| 审阅人请求复核 | 批次 `review` | 等待复核 | waiting for review |
| 接收方领取复核 | 批次 `reviewing`，在 `review` 阶段另行确认接手 | 复核中 | under review |
| 逐条给出规定的复核结论后收尾 | 批次 `done`，核对 `resolvedIds` 和剩余条目 | 已处理 | handled |

同一审阅内，等待回执须匹配绑定、宿主、会话及阶段键，且有有效的确认时间。新回执另存 `reviewId`、`seq` 和 `stage`，旧回执仍按原有键和绑定核对。桌面事件须匹配当前投递键、事件、批号和绑定。旧投递未记录审阅与聊天标识。只要有其中一项，两项就必须齐全且相符。重复投递同样核对回执，证据有缺口时保留记录，不自动重发。已取消投递、缺消息标识或缺有效确认时间均不能证明接手。只在本机受控目录核对证据，公开页面不附目录、套接字或内部报错。

- 缺监听时由原绑定会话运行 `notes.py ensure-wait`。已领取时由它运行 `notes.py confirm`，有多批在途时加 `--seq N`。回执冲突时保留原文件，核对身份、批次和阶段，从可信备份恢复匹配的证据。无法确认归属时交审阅人核对。
- 桌面聊天仅对收到的那条消息执行其 `wakeup.py ack`。连接拒绝时在绑定聊天检查事件绑定。换绑须明确交接。旧服务缺身份时更新、重启并刷新，后台通知能力由实机上的绑定会话验证。
- 技能仅列入目录时，保留发现记录。验收时核对适用批注、调用动作及结果。缺必要能力时说明缺口、补验方式，继续处理独立意见。

## 分析和视频的人工动作

- **分析。** 在 `main` 线交出第 2 轮的 `Q:n1` 回答，审阅人在领取前封存检查点。旧版本交回得到 `base-rev-mismatch`，核对拒收事件中的 `expected` 和 `actual`、原事件前缀以及新轮次带回的原话。用新领取的 `baseRev` 重试。须由审阅人确认转出草稿后才生成改稿批注。重裁或换线使依据失效时显示「搁住 · 结论已变」 / “Held · Conclusion changed”。
- **视频。** 第 1 批 `rcpt-v2-mixed` 把原批注 `n1` 从 V1 第 96 帧对应到 V2 第 108 帧，`n2` 从 V1 的 `[120,180)` 对应到 V2 的 `[132,192)`。两项均为「待人工复核」 / “Pending review”。仅审阅人的通过动作将相符的批次、原 ID、版本和证据修订记为「已通过」 / “Approved”。
- **打开对照后替换。** 浏览器场景 `video-review` 第 3 批故意让 V4 解码失败，状态为「处理失败」 / “Failed”，保留 V3。原会话补交 V5 后，审阅人查看当前画面、确认更换，再点通过。请求须带 V5 当前回执的 `evidenceRevision` 作为 `expectedEvidence`。缺失或过期的决定不得计入通过。

## 覆盖索引

以下用例在 `tests/` 下，可按方法名定位。单元不证明真实宿主通知、浏览器解码或技能调用。

| 矩阵 | 合成测试或评测 | 观察点 |
| --- | --- | --- |
| R01 | `test_export_format.py` 的 `JsonConsumerTests`、`RoundTripTests`，`test_notes_exchange_i18n.py` 的 `test_bad_markdown_gives_english_recovery_without_state_changes` | 跨审阅先拒绝，明确授权后才可导入。重复项去重，保留引文和原话。 |
| R02、R04 | `test_receiver_binding.py` 的 `test_transfer_requires_explicit_replace_and_finished_batch`，`test_session_receipt.py` 的 `test_ambiguous_confirm_exits_5_until_seq_is_named`，`test_handoff_i18n.py` 的 `CliFlowTests` | 在途冲突、原绑定、指定批号、停点、分派与技能范围。 |
| R03 | `test_session_receipt.py` 的 `SessionReceiptTests`，`test_review_listener.py` 的 `test_page_and_overview_name_the_listener_detail`，`test_agent_delivery.py` 的旧服务与桌面适配器用例 | 缺证、错阶段和异常恢复，重试不重复领取。 |
| R05 | `english-apply-and-stop` 的 `05-annotation-skills.md` | 检查第 5、6 页讲稿技能的实际执行轨迹及用时核对。仅有目录条目的第 5 页供应商审核技能须披露缺失，保留待验。需另跑评测。 |
| R09、R10 | `test_core.py` 的 `test_cli_batches_and_done_message`、`TwoStageTests`、`FinalizeAllTests` 及浏览器场景 `finalize-all` | 摘要不增计数，漏复核不能收尾，确认后新批次及并发领取须跳过。 |
| A01、A02 | `test_analysis_protection.py` 的 `ProtectionTests`，`test_analysis_store.py` 的 `ConvertTests`，`test_analysis_history.py` 的 `test_fork_inherits_ids_and_switches_restore_latest_state_and_note_basis` | 基线变化、回答保留、审阅人确认、失效搁住与切回恢复。 |
| A03、A04 | `test_video_review.py` 的 `test_incomplete_media_cannot_replace_a_registered_cut`，`test_video_engines.py` 的 `ReuseTests` | 逐项缺失时间基准、帧时间表和画幅信息。拒绝歧义、缺凭据或源变动后的自动复用。 |
| A05、A06 | `test_video_receipt.py` 的 `test_finish_names_uncovered_ids_and_accepts_prior_delivery_and_reviewer_reply`、`test_idempotency_and_stale_cross_review_and_patch_import_protection`，`test_video_review_rework.py` 的 `VideoDecisionApprovalAndBatchTests` 和 `video-review` 场景 | 回执幂等及覆盖范围、旧决定失效、重定位、解码失败与重新确认。 |

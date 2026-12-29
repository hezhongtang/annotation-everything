# Office 授权写回的合成核对

[#277](https://github.com/hezhongtang/annotation-everything/issues/277) 覆盖 #265 的 C10、O08–O14。磁盘写回的拒绝发生在替换原件前。Word 桌面修订逐条发给当前文档，中断时须按每条的回读结果处理，已经写入的修订可能仍在文档中。

## 原件与备份

下列用例使用 [DOCX](../../fixtures/docx/make_sample.py) 和 [PPTX](../../fixtures/pptx/make_pptx.py) 合成包，比较原件字节、快照和重开的内容。测试临时目录随用例清理。需要保留文件时，在隔离目录复现并留存原件、写后件、`.snapshots`、源指纹、逐项结果和差异。禁止把真实文档或批注放进开发目录。

| 项目与证据 | 写回前后应能核对什么 |
| --- | --- |
| O08 · [PptxEditTests](../../tests/test_pptx_edit.py) | `test_batch_replacement_deletion_and_notes_update_preserve_untouched_bytes` 只改第 1 页。第一段删除“相同”后保留“😀&<”，第二段改为“第二段新文”。备注第二段改为“讲稿改后”，首段、其他包成员、批注与交接状态不变。预演后更换源文件，文本、备注、两者合选均拒写。第 2 页缺备注时，同组第 1 页文字也不写。 |
| O09 · [PptxOpsTests](../../tests/test_pptx_ops.py) | `test_style_and_geometry_recheck_the_source_after_preview` 拒绝给图片填色，同组移动、加粗均不落盘。剔除图片可预演，源指纹变化后每种操作仍拒绝。`test_multi_element_group_writes_each_target` 回读两处横坐标 2438400、7315200 EMU 和第三个元素的加粗。缩小和重叠只提示，第 1 页 `visual.status=notRun`，重建、重新渲染后逐页看图。 |
| O10 · [SampleFixtureTests](../../tests/test_docx_review.py)、[RemapTests](../../tests/test_docx_anchor.py) | 无渲染分页时按显式分页符、分节估算，不能作 Word 实测页码。渲染分页与记录页数不符时标 `unverified`。必要时用 Word 另存后重建。定位无法互证时保留原指纹并请用户确认段落。 |
| O11 · [WritebackTests](../../tests/test_docx_edit.py) | 同组只读修订、重叠选区、保护、占用和源变化分别拒绝。核对错误原因、可用的目标标识和原件字节。关闭占用，重新核对原件版本与授权，保留原修订策略。 |
| O12 · [WritebackTests](../../tests/test_docx_edit.py) | `test_postwrite_corruption_does_not_replace_original` 破坏临时包后原件和备份仍一致。`test_binary_snapshot_and_page_diff_work_after_writeback` 从两段“甲乙丙”中只选首段，重开为“甲新丙”“甲乙丙”。核对 base、draft、备份与 diff。重建后原选区标记变化，未选段更新指纹，两条批注保持打开。混入旧选区再次提交，整组拒绝，写后件不变。 |

磁盘写回失败先核对当前原件，保留外部改动。恢复时从 `.snapshots/batch-N/` 下的 `docx-writeback` 或 `pptx-writeback` 取对应备份，核对原指纹后另存副本并重建。是否覆盖当前版本由持有人决定。

## Word 逐项回读

[TaskpaneInteractionTests](../../tests/test_word_taskpane.py) 将实际窗格交给 Node 中的合成 Word 和审阅服务。[修订场景](../../tests/fixtures/word_revision_batch.cjs) 核对选项、文字、修订作者、保存调用和重开状态。[服务记录用例](../../tests/test_word_revisions.py) 独立核对许可和回执。

| 场景 | 能继续做什么 |
| --- | --- |
| O13 · 文件切换、选区改变、线程重叠或不可读 | 拒绝写入。重新核对文档、选区与所选线程，保留原批注和回复。线程之外的独立文字经重新预检可以修改。 |
| O14 · overlap | “五日”与“五日内”重叠，另有“附件”无法定位。整组均显示未执行，正文和表格不变。取消冲突项后可重新选择。 |
| O14 · manual | “五日”改为“十个工作日”曾回读成功，随后丙在同段补字。首项提示曾回读、当前需核对，余项未执行。保留手工文字，禁止自动重写首项。 |
| O14 · partial | 表格“纸本”改为“原件”，乙的增删已回读。正文“五日”发生替换，署名丙与预期乙不符，结果需核对。“甲方”未执行。重开窗格三种状态仍可区分。只可重新选择未执行项。 |

由审阅人在 Word 中核对原页、作者、保存状态并决定如何裁决。窗格不自动保存、接受或拒绝修订。开发快检用 `python3 verify.py run unit-related` 点名上述类或用例并附 `--phase development --timeout 60`。Node 缺失导致跳过时，恢复 Node 后补跑交互用例。

## 实机待验

合成包与模拟宿主只证明上述程序行为。当前版本仍需有桌面环境的审查者按[窗格准备步骤](../word-taskpane-prototype.md)和[收件人验收](../word-recipient-acceptance.md)，用新的合成副本在目标平台复测绑定、原生线程与修订、所有标记下的分页、手动保存、关闭重开及收件人裁决。另用目标演示软件复核 PPTX 画面。记录系统、Office 版本、提交、样本指纹、各项结果及截图。[既往 Mac 记录](../word-taskpane-macos.md)仅供对照。任一平台、许可或信任配置缺失时单列待验能力，恢复对应环境后重新核对。

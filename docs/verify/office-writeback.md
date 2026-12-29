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

## 2026-12-29 桌面复核

macOS 26.7.3，Word 16.118.1，自动保存关闭。用 [合成样本](../../fixtures/docx/make_word_native.py) A 的独立副本和同名 B，按[窗格准备步骤](../word-taskpane-prototype.md)加载。A 的 SHA-256 为 `1f50f9c3bda3e7616428270018b7f2d06c7c41ad3b2d6799a54a625f492b46bf`。两轮操作使用 #281 提交 `16a9e18` 的产品窗格，页面 SHA-256 为 `a65b05aebd22264203f5547d2af877ba990ebd34070afc3f1776b14ca3686077`。另开的只读诊断页不计入验收。

- 身份与选区。给 B 输入 A 的绑定码返回 409，正确文档返回 200。焦点在原生批注卡片时，Mac Word 可能对 `Range.getOoxml` 或 `Range.getComments` 返回 `GeneralException`。回到文档，用 Word 查找并选中表格第二格「应于五日内回复」，状态栏确认 7 字。预览显示第 9 段原文与改后文字相同，未解决的「五日」线程显示乙的批注和甲的回复，默认未勾选。未投递给 Agent。
- 整组预检。选择「五日→七日」和第一格「验收→交付」，因前者覆盖原生讨论而两项均未执行。仅选第一格后写入并回读，窗格提示在 Word 确认保存。所有标记下打印布局共 2 页，表格在第 1 页。手动保存前 A、B 磁盘字节均未变，保存后刷新提示需核对。按[收件人验收](../word-recipient-acceptance.md)在两份独立副本分别接受、拒绝本条修订，保存后重开，分别读到「交付异议」「验收异议」。保留修订、接受、拒绝三份的包检查各 6/6，原五项修订与第二格线程均保留。
- 执行中变化。另一份 A 依次选择「验收→交付」「场地→地点」「示例→样例」。测试服务在首项真实写入回执已落盘后延迟 19.5 秒返回响应，期间从 Word 把第二个目标手动改为「现场」。首项显示已写入和保存提示，第二项提示原词无法定位，第三项未执行。整次只有一次开始写入。撤销手工改动和第一项后刷新，首项转为需核对并暂停重试，其余两项仍未执行。不保存关闭，磁盘摘要仍为 A。
- PowerPoint 16.118.1。用合成图表将 B3 从 112 改为 48，保存后图表与嵌入表均回读到 100、48、121。另在 #283 用合成两页演示文稿复测初次导出、改图后重建与未改时复用。画面来源和缓存命中不能代替逐页视觉验收。

实测只覆盖上述 Mac 版本和合成文档。其他宿主、Windows 或其他版式按实际目标另验，可对照[既往 Mac 记录](../word-taskpane-macos.md)。只使用本轮临时信任和清单，结束后已停止服务，移除测试信任、证书、私钥和侧载清单。

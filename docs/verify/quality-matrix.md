# 质量门禁验收索引

按 [#265 的检查矩阵和合成场景](https://github.com/hezhongtang/annotation-everything/issues/265) 查找入口。下表按 15 个子任务归属列出 118 项检查，区间含首尾。C01–C17 可跨任务，按编号查同一场景的各个变体。链接指向可复查的入口与代表性用例，运行结果按[交接标准](onboarding.md#质量门禁子任务的实施标准)记录在对应 PR。

## 仓库与合并

| 任务 | 检查 | 场景 | 入口与验证 | 还需核对 |
| --- | --- | --- | --- | --- |
| [#266](https://github.com/hezhongtang/annotation-everything/issues/266) | D01–D02、D14、V02–V03、V12、W01、W03–W04 | C01 C02 C04 C05 C14 C15 C16 C17 | [lint 计划和分步报告](onboarding.md) · [LintGroupTests](../../tests/test_verify_entry.py) · [效率报告](efficiency.md) | [PR 交接](../../.github/pull_request_template.md)与最新提交的两步实际结果 |
| [#267](https://github.com/hezhongtang/annotation-everything/issues/267) | V01、V04–V06、V08、V10–V11 | C04 C05 C17 | [选测与豁免](selection-strategy.md) · [允许列表契约](../../tests/test_verify_doc_allowlist.py) · [SelectionBuiltinMapTests、EvidenceReuseTests、ReportTests](../../tests/test_verify_entry.py) | 对照计划、实际范围和 `report --gate pr` 的指纹与时效 |
| [#268](https://github.com/hezhongtang/annotation-everything/issues/268) | D05、D12–D13 | C02 C03 C13 C15 C16 C17 | [text-trial 与首次基线](text-trial.md) · [分类、字节保护与运行时导入](../../tests/test_verify_text.py) | 同一提交的 16 类文本覆盖、例外及工具受阻项。类型检查仅评估 |
| [#269](https://github.com/hezhongtang/annotation-everything/issues/269) | D06–D08、W08 | C03 C05 C14 C15 C16 | [Web、窗格和双语文档](text-web.md) · [插值、引用及排版](../../tests/test_verify_text_web.py) | 语义、视觉、Word 加载，版本变更时查里程碑与关联关闭 |
| [#270](https://github.com/hezhongtang/annotation-everything/issues/270) | D09–D11、W02 | C03 C05 C15 C16 C17 | [配置、工作流、Shell 与 Git](text-config.md) · [专项用例](../../tests/test_verify_text_config.py) · [忽略规则](../../tests/test_gitignore.py) | 试行明细中工具版本、实际执行和例外，动态行为另验 |
| [#271](https://github.com/hezhongtang/annotation-everything/issues/271) | D03–D04 | C01 C02 C15 C16 C17 | [fix 与 text-gate](text-policy.md) · [写入范围](../../tests/test_verify_fix.py) · [存量与复发](../../tests/test_verify_text_policy.py) | 复核独占声明、前后字节及二次差异。真实清理和规则升级单独审查 |
| [#272](https://github.com/hezhongtang/annotation-everything/issues/272) | W05–W07、W09 | C01 C05 C15 C17 | [生效规则和同版本 CI](github-checks.md) · [合并与发版条件](../../tests/test_release.py) | 回读当前 PR 必需项。缺失、失败、取消和旧提交的独立阻断情形按线上证据核实 |

## 产物、审阅与维护

| 任务 | 检查 | 场景 | 入口与验证 | 还需核对 |
| --- | --- | --- | --- | --- |
| [#262](https://github.com/hezhongtang/annotation-everything/issues/262) | B04 | C06 | [已合入 #264](https://github.com/hezhongtang/annotation-everything/pull/264) · [手工板块与严格重建](../../tests/test_section_requirements.py) | 增删页或换序后核对 `--sections`，严格失败时确认旧页面和清单未变 |
| [#273](https://github.com/hezhongtang/annotation-everything/issues/273) | G02–G04、G07、G18、G21、B01–B03、B05–B07、O07 | C02 C06 C07 C08 C09 C11 C16 | [build_viewer.py](../../skill/annotation-everything/scripts/build_viewer.py) · [发布与定位](../../tests/test_build_integrity.py) · [讲稿](../../tests/test_script_formats.py) · [外部 PDF](../../tests/test_pptx_report.py) | 复制、搬迁与重建后的实际画面，逐条确认孤立批注 |
| [#274](https://github.com/hezhongtang/annotation-everything/issues/274) | G05–G06、G12、G16、B08、R06–R08 | C02 C06 C07 C08 C11 | [改稿与批次证据](../../skill/annotation-everything/references/protocol.md) · [核验失效与恢复](../../tests/test_report_freshness.py) | 实际授权、双侧原文、受影响页及未复验范围，浏览器 `revision-update-loop` |
| [#275](https://github.com/hezhongtang/annotation-everything/issues/275) | G01、G08–G11、G13–G15、G17、G19–G20、Q01–Q14、O01–O06 | C07 C08 C09 C14 | [生成核验](../../skill/annotation-everything/references/generation.zh-CN.md) · [核验清单](../../tests/test_report_check.py) · [两种显示环境](../../tests/test_report_structure_visual.py) · [分件判定](../../tests/test_report_check_deliverables.py) | 独立查证结论，逐页查看 HTML、对照页及所需 PPTX。按要求补 PowerPoint 实机记录 |
| [#276](https://github.com/hezhongtang/annotation-everything/issues/276) | R01–R05、R09–R10、A01–A06 | C11 C12 C14 | [接手、分析和视频状态](review-receipts.md) · [回执](../../tests/test_session_receipt.py) · [分析](../../tests/test_analysis_protection.py) · [视频](../../tests/test_video_review.py) | 实际技能调用轨迹、绑定会话接手及当前版本的审阅人动作 |
| [#277](https://github.com/hezhongtang/annotation-everything/issues/277) | O08–O14 | C10 | [Office 写回验收](office-writeback.md) · [PPTX](../../tests/test_pptx_ops.py) · [DOCX](../../tests/test_docx_edit.py) · [窗格](../../tests/test_word_taskpane.py) | 真实宿主中的修订、线程、逐项回读、保存重开和版式 |
| [#278](https://github.com/hezhongtang/annotation-everything/issues/278) | V07、V09、R11、S01–S04 | C11 C13 | [互斥与恢复](isolation.md) · [OtherGroupTests、IsolationLockTests](../../tests/test_verify_entry.py) · [停止](../../tests/test_review_stop.py) · [隐私](../../tests/test_vault_protection.py) | 真实服务自检、跨审阅队列、未确认保存与停止，按需补 macOS 卷验证 |
| [#279](https://github.com/hezhongtang/annotation-everything/issues/279) | V13–V14、S05–S07 | C08 C10 C14 | [副本、体检和评测](skill-evidence.md) · [来源](../../tests/test_ae_checks.py) · [更新](../../tests/test_skill_updates.py) · [判分](../../tests/test_grade_iteration.py) | 核对目标副本和实际来源，分列执行、判分、缺失能力及实机操作 |

[浏览器场景](browser-scenarios.md)和服务安全自检按 [PR review 流程](onboarding.md#如何核对待合并的版本)执行。合成断言、历史运行、实机操作和人工判断分别留证。旧审阅可直接打开。旧记录缺版本依据，或仅登记 `checked` 时，按[生成指引](../../skill/annotation-everything/references/generation.zh-CN.md)补齐适用输入和逐页证据后再判断交付。

# 阶段选测与影子对照策略（issue #55）

`verify.py` 的选测策略层回答一个问题：**当前改动应该跑哪些验证、为什么、什么时候必须回退完整检查**。策略本体在仓库根 `verify_selection.py`（纯标准库，与 `host_isolation.py` 同级），选测默认工作在**影子模式**：建议范围只记录，不直接裁剪请求组。G 项的证据复用独立判断同一逻辑工作会话内的有效结果，只有复用条件全部成立才引用已有验证；纯文档 `pr` 门禁是唯一例外：全部有效差异位于内置文档允许列表时，本地产品测试不适用，由 CI 兜底；其余 PR 和全部 CI 门禁实际执行，不因选测或复用减少检查。

工作流以 [AGENTS.md「开发与 PR review」](../../AGENTS.md#开发与-pr-review) 为准：issue 实现只做快速相关单元与已配置的 Lint、格式检查，全量留到用户手动发起的 PR review。下文描述现有 CLI 的建议范围，不要求开发 Agent 在开 PR 前执行全部建议；完整回退要求写入 PR 的待验证范围。若效率守卫会强制扩大实际范围，快速阶段只读计划，不绕过守卫。

## 用法

```bash
# 看当前改动建议跑什么、为什么（不启动任何测试）
python3 verify.py plan --phase development
python3 verify.py plan --phase development --baseline <SHA> --json   # 结构化计划带 selection 字段

# PR review 全量 run：记录建议范围与实际完整验收的对照
python3 verify.py run --group all --phase pr --pr 50

# 读对照结果（record.json 的 shadow 字段，或独立文件）
python3 verify.py report --latest
cat .verify/runs/<run ID>/shadow.json
```

`--phase` 接受 `issue`、`development`、`review`、`pr`、`ci`、`manual`（与 run 的既有语义一致）；`--baseline` 显式指定基线提交，缺省用 merge-base(origin/main)。

## 阶段策略

| 阶段 | 建议范围 | 说明 |
| --- | --- | --- |
| `issue` | 不自动启动测试（`runs_tests=false`） | CLI 的需求 / 分诊标签；issue 实现阶段的快速测试记录为 `development`。 |
| `development` | 映射建议仍可能含相关单元、安全自检、浏览器场景或全量回退 | 只从中选择直接相关的快速单元执行；其余要求移交 PR review，不自动扩大开发阶段范围。 |
| `review` / `manual` | 命中映射规则的 `unit-related`（自动附带全局词典契约）+ 命中服务边界时加 `serve-check` + 浏览器场景（计划层） | PR review 中按疑点补测的建议；不能替代 `pr` 全量门禁。 |
| `pr` | 纯文档允许列表内：产品测试不适用；其余：`all`（unit → serve-check → browser） | 用户手动发起 PR review 后执行门禁；合格文档 PR 留下不适用证据、由 CI 兜底，其余 PR 实际执行全量。 |
| `ci` | `unit` + `serve-check` | Linux Python 3.12 运行这两组。完整浏览器验收在本地执行。 |

任何阶段下，映射给不出可信建议时都回退完整检查（见下）。回退是「建议=完整检查」，不是「不测」；回退同时保留已命中规则的信息——命中服务边界时建议仍带 `serve-check`，场景计划（计划层）也一并保留，回退解释的是「为什么要完整检查」，不是「已命中的信息可以丢弃」。

## 映射表（版本化显式声明）

映射是 `verify_selection.py` 里的受版本控制声明，不用 CodeGraph / AST 索引做判定依据。每条规则带 `why`，计划里逐条展示命中：

- `SELECTION_RULES`：路径前缀 → 建议选择器 / 浏览器场景 / 是否带 `serve-check` / 命中即回退的类别。一个路径可命中多条规则，选测取并集：选择器、场景与 `serve-check` 都合并，不会因为多命中而丢掉任何一组的范围。初始覆盖：`ae.py`（CLI）、`notes.py` / `notes_store.py` / `ledger.py`（审阅协议与存储）、`serve.py` / `viewer_template.html` / `build_viewer.py`（服务与页面）、`match.py` / `skill_sources.py`（页面匹配与技能发现）、`i18n.py` 与两处 `locales/`（词典，显式含全局契约模块）、`export_format.py` / `check_pptx_fonts.py`（导出与字体）、`docx_review.py` / `docx_edit.py` / `fixtures/docx/`（DOCX 渲染与回写）、`pptx_reader.py` / `pptx_report.py` / `pptx_edit.py` / `fixtures/pptx/`（PPTX 读取、构建与白名单回写）、`fsutil.py`（共享叶子模块，被台账与批注存储、生成器、更新器共同依赖，同时并入审阅协议与存储、服务与页面、更新器三组）；`skill/annotation-everything/SKILL.md`、`references/`、`evals/`（技能资源，回退）、`fixtures/`（回退）、`verify.py`、`pyproject.toml` 等执行配置（回退）、`docs/` 等说明文档与 `.git-blame-ignore-revs` 等仓库辅助文件（回退）。
- `DOC_ALLOWLIST`（狭窄允许列表）：`README.md`、`README.zh-CN.md`、`docs/assets/`。其中 SVG 由正式末尾换行检查读取，排除在文档豁免与跨输入复用之外，扩展名不区分大小写。`GLOSSARY.md` 与 `docs/adr/` 曾在策略 v11–v15 豁免，自 #162 起被测试消费，按防漂移契约撤销（见「文档允许列表核实」）。只有全部有效差异都命中允许列表，且策略、基线、清单与效率守卫均可信时，`pr` 阶段才不执行产品测试；其余阶段继续采用影子模式。`--no-reuse` 可强制实际执行，覆盖映射不获本地门禁豁免。
- 浏览器场景 `*` 仅在该规则命中时展开为注册场景清单，未命中的规则不会扩大浏览器建议。
- `STRATEGY_VERSION`：映射或判定逻辑变化时递增；记录里的 `context.selection.strategy_version` 标明计划用的版本。修改映射走普通 PR（受审查的策略变更）。
- `AE_SELECTION_MAP` 环境变量可指向同结构的 JSON 覆盖映射（测试与实验用）；覆盖映射损坏按 `broken_rules` 回退。路径不进记录。

`tests/` 的处理内建，不进映射表：修改已有 `tests/test_*.py` 建议运行它自身；新增 / 删除 / 重命名测试触发清单覆盖检查并回退（见下）。

## 保守回退（全部显式解释原因）

| kind | 触发 |
| --- | --- |
| `input_unavailable` | git 快照或有效输入读不出来 |
| `bad_baseline` | 基线缺失或解析不了（含显式 `--baseline` 写错） |
| `broken_rules` | 映射结构损坏、场景 ID 不在注册表、覆盖映射解析失败 |
| `incomplete_manifest` | 映射选择器指向不存在的测试文件、场景注册表缺失、全局契约模块缺失、测试新增（含已纳入映射）、删除或重命名 |
| `unknown_path` | 路径不在任何规则或允许列表（含改名伪装进允许列表、未提交的新文件） |
| `strategy_change` | `verify.py` / `verify_selection.py` / `verify_evidence.py` / `verify_report.py` / `verify_parallel.py` / `verify_fix.py` / `verify_text.py` 及其配置、策略、Web 模块 / `host_isolation.py` / `.github/` / `tools/` / `pyproject.toml` 自身变化：映射边界不可信 |
| `infrastructure_change` | `tests/` 下非测试文件的新增、删除、重命名或修改 |
| `shared_resource` | fixture、技能指引、Word 窗格与评估资源：影响面不可静态判定，不能按扩展名放行 |
| `guarded_doc` | 不在允许列表内的说明文档 |
| `no_changes` | 相对基线没有差异：不解释成「不用测」，保守按完整检查 |

空差异、解析失败、未知路径一律不产生「零用例成功」。

## 影子对照

每次 `run` 开始时计算建议（`context.selection`），结束时把建议与实际执行对照（`record.json` 的 `shadow` 字段 + 运行目录的 `shadow.json`，schema `ae-verify-shadow/1`）：

- **可比条件**：输入快照可用、运行期间输入指纹未变、运行正常结束且整次结论不是超时 / 入口错误 / 依赖缺失、实际执行含完整单元且有可对应的真实单元执行用例（允许断言失败；超时 / 空集合 / 全跳过 / 加载错误不可比较）。不满足时 `comparable=false` 并写明「不可比较」原因——输入不匹配、未运行完整单元或执行证据损坏时，不会错误产生选择遗漏；整次结论与证据可用性同时记录在 `shadow.run_outcome` / `shadow.usable_as_evidence`。
- **遗漏判断**：可比且未回退时，实际失败（用例失败 / 意外成功 / 服务自检失败 / 浏览器场景失败）落在建议范围外才成为候选遗漏（`candidate_omissions`），每条带归因：`selector-gap`（建议范围没覆盖）或 `infrastructure`（加载 / fixture 错误）。`all`、`unit` 和 `browser` 按完整组覆盖判断，不能把这些组已覆盖的失败误报为遗漏。回退完整检查或不可比较时不产出遗漏判断，实际失败清单仍保留。
- **候选遗漏不会被丢弃**：完整检查的失败原样保留在组结果与 `shadow.failures` 里；`rule_candidates` 给出修正映射规则的候选。确认遗漏后扩大相关范围，缩小门禁必须走受审查的策略变更。
- **浏览器范围**：浏览器组未执行时（例如并行工单占用浏览器资源，run 只跑 `unit + serve-check`），`coverage.browser=false` 明示，建议的场景清单仅在计划层对照（`browser_planned_scenarios`），不构成遗漏证据，也不构成通过。

## 对照样本

`docs/verify/shadow-samples.json` 记录已完成的对照样本（真实与合成分别标注，schema `ae-verify-shadow-samples/1`），供后续 G / H 读取。真实样本在真实改动上运行完整门禁；合成样本在合成仓库生成，补齐类别覆盖——合成样本不冒充生产漏测率，漏测率统计属 H 项。

## 效率守卫（策略 v11）

已确认遗漏或无法界定影响的确认事件会保守扩大到 `all` 并实际执行，停用复用；损坏或缺失的守卫保持全量回退。事件格式、版本替代与维护步骤见 [efficiency.md](efficiency.md)。普通影子候选只作为调查线索。v3 同时把证据复用与效率报告模块纳入执行配置变更的完整回退范围。

策略 v9 将 `verify_parallel.py` 纳入执行配置的完整回退范围；入口版本 2 与环境中的执行方式共同阻止沿用旧执行策略的验证证据。选测边界与完整 CI 要求保持不变。

策略 v10 把 `fsutil.py` 按依赖方同时并入存储协议、对照页与技能更新三组规则：只改它时按三组的并集给建议，不再因 `unknown_path` 回退完整检查。策略版本已递增，版本不一致的旧记录不参与复用。改动 `verify_selection.py` 自身仍命中执行配置规则并回退完整检查，这是预期行为。

策略 v12 增加分析规则，覆盖分析存储、批注/台账、CLI、服务、页面、投递与技能词表边界，显式纳入全部分析单元模块、接收方兼容性及 `analysis-smoke` / `analysis-ui` 场景。与既有规则取并集，保留服务安全自检建议；不缩小完整 PR 门禁，也不因策略回退自动扩大开发快速检查。策略自身变更仍建议全量，完整执行移交 PR review。新分析测试未登记时，内置映射契约会失败。

策略 v13 将 README 允许项同步为默认英文的 `README.md` 和中文的 `README.zh-CN.md`，旧英文文件名不再豁免。两份现有 README 各自的纯文档 PR 继续免本地产品测试；旧文件名按未知路径回退完整检查。旧验证记录仍可读取和报告，策略版本不同的证据不参与复用；不能因为旧允许列表下的文档无关等价而沿用它们。本次迁移修改了策略、测试和 fixture，自身仍需实际执行完整 PR 门禁。

策略 v14 将 `docx_edit.py` 和 `tests/test_docx_edit.py` 并入 `docx-review` 映射，覆盖回写的字节保留、写前闸门与失败恢复；浏览器场景仍为 `docx-review`。修改策略自身继续回退完整 PR 门禁，开发阶段只执行相关快速检查并移交全量要求。

策略 v17（issue #180）新增 `pptx-generation` 规则，覆盖内置 PPTX 制作链路：`pptx_build.py` / `pptx_check.py` / `pptx_render.py` 映射到制作器、文件检查器、渲染辅助与 `tests/test_report_check_deliverables.py` 的额外交付判定用例；`protocol-notes` 规则的 `report_check.py` 选择器同步纳入该测试文件。逐页视觉检查与 PowerPoint 实机兼容属 PR review 门禁，不在快速检查映射内。

策略 v18（issue #183）随 lint 组接入更新两条既有规则：`exec-config` 增加 `pyproject.toml`——它锁定 lint 组实际执行的 ruff 版本与规则（`required-version`、`select`），属于执行配置，差异按 `strategy_change` 回退完整检查；`guarded-docs` 增加 `.git-blame-ignore-revs`——它不是允许列表内的说明文档，差异按 `guarded_doc` 回退。版本不一致的旧验证记录不参与复用。

策略 v19–v20（issue #191）新增 `video-review` 规则并覆盖视频共享边界：`video_review.py` / `video_source.py` / `video_engines.py` / `fixtures/video/` 以及承载视频状态机、接口、投递、对照页与词典的 `notes.py` / `notes_store.py` / `serve.py` / `viewer_template.html` / `build_viewer.py` / `wakeup.py` / `i18n.py` / `locales/` 共同映射到全部 `tests/test_video_*.py`、`video-review` 浏览器场景与 `serve-check`。与既有规则取并集，不缩小完整 PR 门禁。

策略 v25（#265）把文本试行和修复模块列为执行配置，Word 窗格按共享资源处理。构建、核验及引文定位的建议增加对应的构建完整性、板块与核验记录测试。新增测试按是否已纳入映射分列，均回退完整检查。`tests/report_inputs.py` 等测试辅助文件仍按基础设施回退。文档豁免范围不变。

策略 v26 同步撤销 SVG 资源的文档豁免（#265）。完整单元中的 `EnabledTextRulesTests` 读取受控 SVG 并核实末尾 LF。截图等非 SVG 资源仍沿用原策略。#260 把本机 PowerPoint 导出加入 PPTX 审阅选测，用合成替身覆盖导出与清理。共用的写入回滚用例也随协议和服务页面运行。真实 PowerPoint 另作实机验收。

策略 v27（#299）把画面文字定位模块 `pptx_text.py` 加入 `pptx-review`，沿用 PPTX 的构建、定位、回写与浏览器场景。

## 文档允许列表核实

自选测策略 v24（#267）起，选测与复用策略 v4 共用同一匹配逻辑。只接受规范的仓库相对路径，目录名中的空段、`.` 或 `..` 会取消豁免。当前允许列表只含双语 README 和 `docs/assets/` 下的非 SVG 资源。核实覆盖根目录的 `ae.py`、`verify*.py`、`host_isolation.py`，以及 `tests/`、`tools/`、`.github/` 和 `skill/annotation-everything/scripts/` 下的程序。技能指引、运行协议、安装资源、词典、fixture 和其他 `docs/` 文档继续按原规则处理。

策略 v11（#117）曾豁免 `GLOSSARY.md` 与 `docs/adr/`。策略 v16（#162）起，`tests/test_overview_docs.py` 读取 `GLOSSARY.md` 并遍历 `docs/adr/`（总览首页文档契约），按「开始消费文档内容时应先撤销豁免，不能用契约例外掩盖新依赖」的规则，这两条从允许列表撤销：它们的差异不再豁免产品测试，其契约测试由常规选测覆盖。

`AGENTS.md` 和 `docs/agents/domain.md` 指引 Agent 阅读这两处说明；这种人工或 Agent 阅读不属于程序依赖。统一入口仍对所有有效改动计算完整内容指纹，通用文件哈希仅用来确认门禁覆盖最终输入，不把文档内容作为产品行为输入。

防漂移契约在 `tests/test_verify_doc_allowlist.py`，合成输入在 `fixtures/verify-doc-allowlist.json`。契约扫描上述程序中的可执行字符串，忽略注释、说明字符串及内置允许列表声明自身；直接路径、分段路径、`docs/` 通配遍历，以及仓库根的 Markdown / 全文件递归遍历，以及直接或别名导入的 `glob` / `walk` 均有合成消费者反例。可能覆盖允许路径的 Python 通配遍历、未知模式与文件遍历默认要求复核；16 个受限扫描函数在 fixture 中逐项附有范围依据，并绑定不含行号和格式的函数 AST 摘要，函数变化即要求重新核实，不能沿用旧例外。停止审阅只在当前审阅目录枚举等待标记 JSON，并逐项核对文件名和进程号。契约还核对本页和接入说明中的 `DOC_ALLOWLIST` 声明、内置列表及复用判断。产品测试只在临时合成仓库中演示豁免。新增允许项必须同时补充核实记录与契约清单。动态计算且不含路径线索的依赖仍需代码审查确认；开始消费文档内容时应先撤销豁免，不能用契约例外掩盖新依赖。

`python3 verify.py run --group all --phase pr` 对合格的文档 PR 保留三个组，但将 `outcome` 记为 `not_applicable`，`started_at` 和 `counts` 留空，不写执行日志、不计入通过数或效率执行样本。原因明确写为「差异仅在文档允许列表内，由 CI 兜底」。记录仍检查起止输入指纹，可以作为本地 PR 门禁证据；它不证明任何产品测试已经通过，也不能被复用为产品测试结果。`report` 读取时重新校验文档判定。纯文档 PR 也会在 Linux Python 3.12 CI 上执行完整单元与服务安全自检。

策略版本从 v10 递增到 v11；旧记录继续按原 schema 读取和报告，版本不同的证据不参与复用。未知路径、重命名两端、未跟踪文件、暂存及未暂存路径均在判定范围内；工作树恢复原文不能隐藏暂存源码。空差异、不可用输入与损坏规则继续保守回退，效率守卫优先。改动验证入口或策略自身仍需实际执行全量门禁。

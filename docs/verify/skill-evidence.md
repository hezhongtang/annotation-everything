# 技能副本与专项验收的交接

对应 [#279](https://github.com/hezhongtang/annotation-everything/issues/279) 的 C08、C10、C14。下列示例均为合成场景。内部可在受控位置核对原始输出，对外只给出目标别名、版本或提交、适用范围、状态、恢复措施与证据编号。体检、安装记录和修复命令可能含本机路径，勿整段粘贴到 PR。

## S05–S06 · 先定位副本，再看逐项结果

从拟交接的检出执行 `python3 ae.py doctor --json`。自定义安装根在所有命令中沿用相同的 `--target`。默认根可受 `CLAUDE_SKILLS_DIR` 影响。核对实际宿主加载的路径与 `skill-copy-present` 给出的路径，使用链接时还要看 `skill-links` 和其他独立副本的警告。

| 检查项 | 可以确认的范围 |
| --- | --- |
| `skill-copy-present` | 目标有技能入口。缺失为失败。 |
| `skill-copy-source` | 安装记录指向本次运行 `ae.py` 的检出。缺记录、登记来源不可用、另一份检出均警告。自动更新可能登记独立的正式版来源，应先确认预期版本。 |
| `skill-copy-sync` | 副本文件与可用来源一致。优先比对登记来源，找不到时可能回退到当前仓库。内容不同为失败，未比对为警告。 |
| `skill-copy-version` | 安装记录版本与比对来源的 `serve.py` 一致。不同为失败，未比对为警告。 |

确认本次检出已同步须四项均通过。还要在本机核对副本内 `.install-record.json` 的 `commit` 与拟交接提交，版本号相同不能排除同版本改动。若来源与提交不明，先保留副本和本地改动，查明实际安装根及所需版本。确认同步后再运行 `python3 ae.py install` 并复查。旧会话需重新加载技能，已运行的服务和旧对照页需按升级指引重启、重建及刷新。

| 脱敏体检示例 | 处置与交接 |
| --- | --- |
| A · 退出 0，安装四项均 `pass`，提交一致，`pdffonts=warn` | 已确认 A 的磁盘副本。缺工具，PDF 嵌入字体未核对。如需该项，安装可选工具后重查。 |
| B · 退出 0，`skill-copy-sync=pass`，`skill-copy-source=warn`，`vault=warn` | 副本与另一正式版来源一致，本次检出同步待核。平台不支持保险箱，需受支持的 macOS 环境另验。 |
| C · 退出 1，`skill-copy-sync=fail` | 先运行 `python3 ae.py repair --dry-run` 查看计划。保留并核对本地修改，确认允许重新同步后才执行。可继续诊断，暂不报同步完成。 |
| D · 退出 2，JSON 含 `error` | 命令出错，例如安装记录损坏。保留原记录和自定义链接清单，核实来源、目标后恢复记录或重装并重跑体检。 |

`--dry-run` 发现失败项也可退出 1。删除失效登记、停止进程、替换实目录或清除台账均须明确授权，不能机械执行 `fix_command`。隔离回归见 [CheckFunctionTests](../../tests/test_ae_checks.py)、[RepairCliTests](../../tests/test_ae_repair.py) 和 [VaultDoctorTests](../../tests/test_vault_daemon_doctor.py)。

## S07 · 升级失败的恢复

手动升级前记录旧版、来源版本、目标和服务状态。合成例中 A 从 0.12.1 升至 99.1.2，候选缺少 `scripts/review_stop.py`，`upgrade` 退出 1，旧安装记录和脚本原样保留。恢复完整来源后重试并回读新版。自动更新与手动升级共用必备文件清单，切换前分别检查来源和暂存副本。缺少共用协议、任一语言的工作流、报告基础样式、`notes.py`、`report_freshness.py`、`listener.py`、对照页模板 `viewer_template.html`、默认技能扫描模块 `skill_sources.py`、Word 窗格资源或 Office 与保险箱脚本（包括 `pptx_check.py` 直接导入的 `pptx_build.py` 和 `pptx_report.py` 依赖的 `pptx_powerpoint.py`）等运行依赖时保留原安装和记录，恢复完整来源后再试。离线或服务占用时先恢复环境，核实用户允许的停止范围，不自动强制替换。切换失败后核对回滚提示与目标记录。若需手工恢复，保护提示中的备份目录，确认目标无人使用后恢复并重新体检。禁止据此改动来源检出或审阅材料。

[手动升级回归](../../tests/test_ae_cli.py)覆盖锁定、回滚与审阅数据保留，[自动更新回归](../../tests/test_skill_updates.py)覆盖离线、本地修改、切换失败及来源检出不变。自动检查退出 0 仍可能只表示可以继续审阅。

## V13 · 技能评测的执行和判分

专项验收时为每轮新建隔离目录，只使用 [evals](../../skill/annotation-everything/evals/) 中的合成用例。按用例列出 `eval_metadata.json` 的 `assertions`，逐次保留运行目录、`outputs/` 和执行方写的 `execution.json`。例如 `{"status":"executed","evidence":"合成轮 A，按本轮提交执行，记录 A-1"}`。未执行用 `not_run`，缺能力用 `unavailable`，说明原因和补验办法。

执行 `python3 tools/grade_iteration.py skill/annotation-everything-workspace/iteration-1` 只判分，不启动评测。核对每次 `grading.json` 的 `execution` 与 `expectations`。旧目录仅有产物时记 `outputs_only`，可核对产物，不能据此宣称本轮已执行。旧分数不能抵销未执行或能力不足。缺输出、判分依据损坏需补交或重跑。

- 自动断言按用例标准原文匹配，`method=auto` 仅覆盖所列规则。其余由判分人按标准核对，写 `manual.json`，例如 `{"断言原文":{"passed":false,"evidence":"第 2 页标题不符"}}`。不可用时填 `{"status":"unavailable","evidence":"无法渲染第 3 页"}`。
- `summary.failed` 只统计确判失败。待判 `pending`、不可用 `unavailable`、未执行 `not_run` 分列，均不计通过。即使命令退出 0 也要核对执行证据、逐项依据和待判范围。
- 合成例 A 的改稿 KPI 断言自动通过，讲稿对应关系待判。合成例 B 的 [结构与画面核验](../../skill/annotation-everything/evals/verify-structure-and-visual/case.yaml) 已执行，缺渲染能力，逐页视觉待验。恢复后分别检查独立报告和对照页，保留逐页结果。见[判分回归](../../tests/test_grade_iteration.py)。

## V14 · 桌面宿主实测

按 [Word 收件人矩阵](../word-recipient-acceptance.md)、[回写场景](office-writeback.md) 和 [PowerPoint 验收流程](../../skill/annotation-everything/references/generation-pptx.zh-CN.md) 留存实测记录。每行填写执行人、日期、提交、样本指纹、系统和宿主版本及构建号、操作范围、实际结果、证据位置和未测项。

| 合成交接示例 | 记录要求与结论 |
| --- | --- |
| Word 桌面不可用，版本未知，未执行原页写入 | 待实机。恢复目标宿主与信任配置后用合成副本验证绑定、选区、原生线程、写入中途变化时停止余项、逐条回读和手动保存后重开。区分已写、未写和待核对项。 |
| PowerPoint 仅有文件检查，桌面版本未知，未打开及编辑 | 待实机。用目标版本打开合成文稿，检查修复提示、正文、图表，修改原生图表数据并记录更新结果。 |

模拟、文件检查与[既往 Mac Word 记录](../word-taskpane-macos.md)只能说明各自范围。要求实机验证时缺证阻止对应验收，其余未实测的系统、版本或能力另列披露。上述示例不构成实际运行或实机验收证据。

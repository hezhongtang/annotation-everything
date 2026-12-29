# 开发交接的安全修复与文本规则升级

## 交接前怎样修复

开发 Agent 开始编辑时保存 Git 起点、会独占的文件原始 SHA-256，以及工作树是否干净。编辑完成时，从自己产生的预期字节取结束摘要。不要把事后读到的混合内容当作自己的版本。无法证明独占时只看清单，按诊断人工核实。

在工作树根目录运行。下面的 `BASE` 是开始改动时的祖先提交，`START` 与 `END` 为十六进制摘要。新文件的 `START` 用 `new`。每个独占文件传一个 `--owned`。

```sh
python3 verify.py fix --baseline "$BASE"
python3 verify.py fix --baseline "$BASE" --owned "example.py=$START:$END"
python3 verify.py fix --baseline "$BASE" --owned "example.py=$START:$END" --apply
git diff -- example.py
git diff --cached --check
git diff --check
git diff --check "$BASE"
python3 verify.py plan --group lint --phase development
```

- 前两步只读。逐个检查 `targets` 的 `areas` 和 `reason`。只允许本次独占的普通 Python 文件，起始内容须与 HEAD 相符，或确为新文件。已提交、暂存、混合、删除、链接、非受控目录、模板标记、CR 行尾及[保护用途](text-trial.md)均不写。隔离项省略路径。无基线或起点不是祖先时停止。CI 环境拒绝写入，提交钩子不调用此命令。
- 仅 `--apply` 会尝试修复。通过标准输入将快照交给锁定的 Ruff 0.17.5，核对 Python AST、有效词法单元、字符串和注释。删除未使用导入等可能影响语义的操作留给人工。对候选字节重新执行静态检查、格式检查和第二次格式化。任一项未通过或输出不一致时保留原件。写前再查 HEAD、分区、权限和字节，原子替换工作树文件并回读，不操作索引。请勿在并发编辑中声明独占。
- 输出包含 `before`、`after`、逐步退出码、耗时和 `changes`。每组四个数按零基、左闭右开记录原文件与结果的变化行范围。逐个复核差异，包括未跟踪文件。对新内容再跑一次时用更新后的结束摘要。`unchanged` 的 `changes` 应为空。`skipped` 仍要核实，`blocked` 或范围无法确认返回 1。输出不保存源码或工具原文。
- `whitespace` 分列暂存区、未暂存区、相对基线的 Git 空白检查退出码。没有对应跟踪路径时为 null，未跟踪文件单列未覆盖。候选 `eol` 显示原始 CR、LF 和末尾换行。检查不自动修正示例、硬换行和其他有意空白。
- 交接前重跑相关快速单元。计划只列出 `lint` 时运行 `python3 verify.py run --group lint --phase development`。扩项按[接入说明](onboarding.md)移交。局部修复、Git 空白检查和试行均不能替代这两步正式检查。

## 规则何时阻断

[试行报告](text-trial.md)的 `policy.decisions` 逐条列出已登记规则的结论。其余新诊断留在 `issues` 观察。完整单元中的 `EnabledTextRulesTests` 只调度正式启用的规则，开发者可用 `python3 verify.py text-gate` 单独复现。无晋级规则时明确提示，无需启动试行工具。现有全仓 Ruff、运行时标准库约束和产品门禁继续执行。

在 [verify_text_policy.py](../../verify_text_policy.py) 的 `RULES` 里逐条审查 `Rule`。记录规则名、执行工具及其锁定规则版本、[基线文件](text-baseline.json) SHA-256，按需指定单一 `kind`。专项可通过 `inventory` 指向同目录独立的 `text-baseline-名称.json`，名称限英文小写、数字和短横线。工具升级单列前后差异，不覆盖原基线，不把本次新增问题加入豁免。

| 阶段 | 判定与行动 |
| --- | --- |
| `trial` | 只观察。记录真实缺陷类型、位置、合成反例与正常输入、合法边界、误报复核和修复办法。用诊断的 `elapsed_seconds` 和扫描总耗时记录首反馈及耗时。 |
| `new` | 通过审查后阻断 `new` 和 `recurring`。按问题指纹和出现次数比较，移动行号不改变身份，同文件重复仍分别计入。`historical` 是未动存量。 |
| 清理批次 | 另开按类型或目录拆分的 PR。保存 `resolved`、前后字节差异、受保护文件摘要、解析与二次格式化结果。已清项待注销时返回 `retire`，审查后按次数把对应指纹移入 `retired`，复跑确认。原始清单只读。 |
| `full` | 存量全部注销后启用。未清零不能提前启用。全部可靠违规均阻断，旧项重现能定位到原来的指纹。 |

晋级依据写在 `evidence` 的 `defect`、`bad`、`good`、`boundary`、`review`、`fix`、`first_seconds` 和 `seconds`。引用可复核的记录。没有固定天数或 PR 数。依据不足保留试行，强行配置晋级会阻断。误报时保留原记录，修正规则并补验，或在独立审查后将该条新增规则退回试行。不得撤销其他强制项。

缺少基线、摘要不符、相关工具版本不符、未执行或覆盖不全时标 `unknown`，晋级规则返回 1。核实来源后恢复清单和锁定工具，在同一提交重跑试行及门禁。无关专项的版本变化不使原有基础规则失效。试行报告中的提示和工具故障不改变正式结果。

## 合成复核与实际存量

- `tests.test_verify_fix.SafeFixTests` 覆盖混合编辑、初始脏文件、CI、改义、链接、保护文件和索引。真实 Ruff 0.17.5 在合成仓库将 `x= 1+2` 规范为 `x = 1 + 2`，两次命令耗时 0.342 秒、0.203 秒，第二次无变化。两次静态、格式和幂等核对均退出 0，合成反例字节不变。
- `tests.test_verify_text_policy.TextPolicyTests` 覆盖总数相同的替换、移行、同文件重复、清零、复发、工具隔离、损坏及重建基线。先在合成 Git 副本验证清理流程，再用下述独立 PR 复核真实存量。
- `text.final-newline` 版本 1 继续全仓试行，单独对全部受控 `svg` 文件启用 `full`。全仓诊断和专项结论按 `kind` 区分。原始基线不变。[#289](https://github.com/hezhongtang/annotation-everything/issues/289) 的两条历史指纹在 [#292](https://github.com/hezhongtang/annotation-everything/pull/292) 清零后均已注销。原始试行记录 `20261229T061444Z-4eb3f3` 的首条诊断为 0.100016 秒，整轮 2.860301 秒。仅补两个 LF 的对照记录 `20261229T061807Z-a546ae` 显示两项消除，其他 11 项不变。
- 运行 `python3 verify.py text-gate` 或 `python3 verify.py run unit-related tests.test_verify_text_policy --phase development`。完整单元通过 `EnabledTextRulesTests` 执行同一门禁。SVG 变更不再享受本地产品测试豁免或跨输入的文档复用。非空 SVG 缺少结尾 LF 时按路径和行定位，返回 1。只补缺失的 LF，复核 XML、渲染与二次处理，禁止批量改写。空文件和已有 LF 满足本规则，XML 结构、CR 与其他类型继续独立试行。
- `SvgNewlineTests` 覆盖两项复发、大写扩展名新增、正确修复、空文件和缺证。无法读到受控 SVG、覆盖为空或基线缺失时，正式门禁返回 `unknown` 并阻断。其他未知扩展名或不可读文本仍会让全仓试行未完成，按其结果无法判断。独立正式检查仅读取受控 SVG，不会借此声称全仓通过。确认误报后可经独立审查撤回 SVG 晋级，保留全仓试行、历史清单和其他强制项。

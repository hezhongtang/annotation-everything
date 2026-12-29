# 验证记录字段契约

`verify.py` 是仓库的统一验证入口：`plan` 解释将执行什么，`run` 执行并留下结构化记录，`report` 只读已有结果。这份文档固定记录的结构、字段语义和必填 / 可空规则。后续子项（B–H）在同一个 schema 上追加字段，不重新定义已有字段的含义。

当前记录 schema：`ae-verify-run/1`；`verify.py` 入口版本为 3。入口版本随执行策略演进，schema 仅在删字段或改变已有字段含义时升级；兼容的追加字段沿用当前 schema。schema 字符串进入记录，`report` 对不支持的 schema 明确报错，不静默按新结构读取。

## 落点与文件

记录写在仓库根目录的 `.verify/`（已被 `.gitignore` 忽略）。每次运行一个目录：

```
.verify/
  latest.json                  最近一次运行的 run ID 与开始时间
  index.jsonl                  每次运行一行的摘要索引（追加写）
  runs/<run ID>/
    record.json                结构化记录；先写 state=running，结束时改成 complete 或 aborted
    children.json              本次入口自己拉起的子进程登记簿
    <组名>.log                  子进程原始输出（stdout + stderr 合并）
    <组名>.cases.json           用例级计时明细（仅 unittest 计数的组）
```

`AE_VERIFY_DIR` 或 `--out-dir` 可以改根目录；CI 用默认值，再把 `.verify/` 作为构件上传。记录里不放本机绝对路径：解释器写成 `python3`，入口写成 `verify.py`，仓库内选择器写成相对路径，仓库外产物位置用占位符表示。日志与明细只记运行目录内的相对名；脱敏只影响记录，不改变实际执行路径。

## 字段分组

落盘记录的顶层字段按下列语义分组。组内字段只增不改；删字段或改含义要升 schema 版本。`report` 输出另附本次校验信息，见「证据可用性」。

### 标识

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `schema` | 字符串 | 是 | 固定 `ae-verify-run/1` |
| `wrapper_version` | 整数 | 是 | 入口执行版本；可独立于兼容的记录 schema 升级 |
| `state` | 字符串 | 是 | `running` / `complete` / `aborted`，见「状态机」 |
| `run_id` | 字符串 | 是 | UTC 时间戳加随机后缀，同一秒内也不重复 |
| `started_at` / `ended_at` | ISO 8601 字符串 | `started_at` 必填，`ended_at` 未结束时为 `null` | 带本地时区偏移 |
| `wrapper` | 对象 | 是 | 入口名、版本、schema、实际 argv（已脱敏）、`cwd_mode` 固定 `repo-root`、Python 版本 |
| `context` | 对象 | 是 | `phase`、`issue`、`pr`、`reason`、`groups_requested`、`groups_selected`、`selectors`、`selectors_effective`、`selection`（F 项起：选测建议，见「影子对照」） |
| `groups` | 数组 | 是 | 计划组，包含实际执行、引用与不适用的判断；按执行顺序；每项含命令、结论、计数、计时与用例清单 |
| `shadow` | 对象或 `null` | F 项起必填 | 影子对照结果，见「影子对照」；收尾被信号打断等极端情况下可能保持 `null` |
| `reuse` | 对象或 `null` | G 项起必填 | 证据复用规划：每个请求组「引用已有验证」还是「实际执行」，见「证据复用（G 项）」；先保存「规划尚未完成」状态，完整规划在执行前保存；规划期间取消也会留下 `aborted` 记录 |

`context.issue` 与 `context.pr` 可空：没关联就写 `null`，不写 0。`context.phase` 只接受 `issue`、`development`、`review`、`pr`、`ci`、`manual`，其余值入口直接报错。`context.reason` 可空，但建议写，它是后续判断「这次为什么跑」的唯一来源。`context.selectors` 只记调用方给出的选择器；`context.selectors_effective` 记实际生效的选择器——`unit-related` 会固定附带全局词典一致性契约模块（issue #51），附带与去重都在这里可见。

`context.session` 自复用策略 v2 起记录逻辑工作会话：`id` 为 SHA-256 摘要或 `null`，`source` 为 `AE_VERIFY_SESSION`、`CODEX_THREAD_ID`、`CLAUDE_SESSION_ID` 或 `null`。只保存摘要和变量名，不保存环境变量原值。没有可用会话身份、来源记录缺少身份或身份不一致时不复用；普通终端的设置方式见 [onboarding.md](onboarding.md)。

### 输入

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `input.available` | 布尔 | 是 | 能否取到 git 输入快照并读取全部有效输入的内容 |
| `input.reason` | 字符串 | 可取时为 `null` | 取不到快照的原因 |
| `input.fingerprint` | 字符串 | 快照可用时必填 | 运行开始时被测输入的内容指纹 |
| `input.final_fingerprint` | 字符串或 `null` | 是 | 运行结束时的指纹；未结束或结束快照不可用时为 `null` |
| `input.fingerprint_scope` | 字符串 | 是 | 指纹覆盖范围的固定说明 |
| `input.baseline` | 对象 | 是 | `commit`、`source`（`explicit` / `merge-base(<ref>)` / `head`）；解析不了时 `commit` 为 `null` |
| `input.changed_since_baseline` | 数组 | 可空 | 相对基线的变更路径，未跟踪文件并入；取不到为 `null` |
| `input.at_start` / `input.at_end` | 对象 | 各必填 | 完整快照，见下 |
| `input.changed_during_run` | 布尔或 `null` | 是 | 开始与结束的指纹是否不同；未结束或任一快照不可用时为 `null` |
| `input.covers_final_input` | 布尔或 `null` | 是 | 本次记录能否覆盖最终输入；未结束或任一快照不可用时为 `null` |
| `input.stale_reason` | 字符串 | 未失效为 `null` | 失效原因 |

快照对象里 `staged`、`unstaged`、`untracked` 是三个路径数组，`counts` 是各自的条数。G 项起快照另有三份「非文档有效输入摘要」：`core_digests` 是被 git 认为有改动、且不在选测策略文档允许列表内的路径到内容摘要的映射（缺失文件记 `absent`），`core_fingerprint` 是这些摘要与 HEAD 的聚合指纹，`core_scope` 是固定口径说明——它们只服务于证据复用的文档无关等价判断（见「证据复用（G 项）」），不改变 `fingerprint` 本身。`unreadable` 列出无法读取内容的有效输入；只要该列表非空，快照的 `available` 就为 `false`，不能作为通过证据。`skipped_large` 保留以兼容已有 v1 读取者；新记录固定为空数组，不再因文件大小跳过内容哈希。数组里只有仓库相对路径，没有文件内容。

指纹的算法：`sha256(HEAD + 每个非忽略变更路径的内容摘要)`。每个文件都以流式 SHA-256 读取完整内容，包括大文件和未跟踪文件；同样大小的内容改动也会改变指纹。范围覆盖源码、测试、fixture、模板、词典和执行配置——只要有改动就进指纹；被 git 忽略的路径不是仓库输入，不参与；`.verify/` 永远排除，避免记录自身污染指纹。重命名时旧路径记 `absent`。

### 环境

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `environment.os` | 对象 | 是 | `system`、`release`、`machine` |
| `environment.python` | 对象 | 是 | `version`、`implementation`、`matches_wrapper`（子进程与入口同一解释器时为 `true`） |
| `environment.host` | 对象 | 是 | `cpu_count`、`timezone` |
| `environment.ci` | 对象 | 是 | `is_ci`、`provider`、`runner_os`；非 CI 时后两个为 `null` |
| `environment.config_summary` | 对象 | 是 | 只记 `ae_home_set`、`ae_locale`、`ae_verify_dir_set` 与 `verification_execution`；后者区分 `serial`（Windows 首期或 `AE_VERIFY_SERIAL=1`）和 `isolated-processes/1`（POSIX 并行策略） |
| `environment.isolation` | 对象 | 是 | 环境隔离方式（C 项起有值）：`mechanism`（POSIX 为 `flock`，Windows 为 `win32-share-lock`）、`lock_dir_source`（`AE_LOCK_DIR` / `XDG_RUNTIME_DIR` / `tmpdir`，只记来源类别不记路径）、`resources`、`note`。协议详情见 [isolation.md](isolation.md) |

环境里不记任意环境变量原值、本机路径或凭据。浏览器组由专用测试入口输出实际 `browser_environment`，包含 `schema=ae-browser-environment/1`、`browser`、`channel`、浏览器 `version` 与 `playwright` 版本；统一入口只解析日志，不导入 Playwright。旧记录或无法确认版本时保持缺失，不能把两个未知版本当作相同环境。

### 时间

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `timing.queued_at` | ISO 8601 | 是 | 入口被调用的时刻 |
| `timing.started_at` / `timing.ended_at` | ISO 8601 | `started_at` 必填 | 第一个组开始前 / 最后一个组结束后 |
| `timing.first_feedback_seconds` | 数字或 `null` | H 起追加 | 从运行器入队单调时钟起点到首个实际组完成；仅引用证据时为 `null`。旧记录在效率投影中按时长估算并标记精度，不能用秒级戳推导假精确值 |
| `timing.queue_seconds` | 浮点秒 | 是 | 排队与准备开销 |
| `timing.wall_seconds` | 浮点秒 | 是 | 从开始到结束的墙钟，用户等待的下界 |
| `timing.lock_wait_seconds` | 浮点秒 | 是 | 各组等待共享资源锁的时间之和（C 项起有值）；单列为排队时长，不计入 `wrapper_seconds`，也不摊进执行耗时 |
| `timing.wrapper_seconds` | 浮点秒 | 是 | 入口自身开销，等于墙钟减去各组子进程耗时与锁等待 |
| `timing.cleanup_seconds` | 浮点秒 | 是 | 中断或入口异常后回收登记子进程的累计耗时；正常完成为 0 |
| `timing.case_seconds_total` | 浮点秒 | 是 | 各用例耗时之和，不等于墙钟 |
| `timing.fixture_seconds_total` | 浮点秒 | 是 | 类 / 模块级准备与清理之和 |
| `timing.unattributed_seconds` | 浮点秒 | 是 | 同类相邻用例之间的空隙，明确标成未归属 |
| `timing.attribution_note` | 字符串 | 是 | 固定说明，提醒合计不是等待时间 |

计时归属规则：

- `cleanup_seconds` 是回收阶段的单独观测值，已经包含在对应组的 `child_seconds`
  或组外收尾的 `wrapper_seconds` 中，不与它们相加；重复进入收尾时累计实际回收耗时。
- 单个用例的耗时从 `startTest` 到 `stopTest`，含该用例自己的 `setUp` / `tearDown`。
- 类 / 模块级 `setUpClass`、`setUpModule`、`tearDownClass`、`tearDownModule` 发生在两个用例之间，计入两者之间的空隙，按 `run-start`、`class-boundary`、`run-end`、`same-class` 四类归入 `fixture_seconds_total`；不摊到任何单个用例，也不重复累计。
- `same-class` 空隙是同类相邻用例之间的时间，本应是零；非零时单独计入 `unattributed_seconds`，不冒充 fixture。
- 各组的空隙明细写在 `<组名>.cases.json` 的 `gaps` 数组里，每条带 `kind`、`from`、`to`、`seconds`；`seconds.gap_total` 与逐条之和一致。
- 不用并行累计值冒充用户等待：`case_seconds_total` 明确标为合计，`wall_seconds` 才是等待时间。

### 结果

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `result.outcome` | 字符串 | 是 | 结论，见「结论与优先级」 |
| `result.exit_status` | 整数 | 是 | 入口的退出码 |
| `result.counts` | 对象 | 是 | `groups`、`cases`、`checks` 与通过 / 失败 / 错误 / 跳过 / 中断 / 预期失败 / 意外成功；子测试和 fixture 计数单列，见下 |
| `result.summary` | 字符串 | 是 | 一行中文摘要 |
| `result.usable_as_evidence` | 布尔 | 是 | 能否作为通过证据，见「证据可用性」 |
| `result.notes` | 数组 | 是 | 需要人看的说明 |

#### Lint 分步证据（AE-LINT-EXEC-01）

`plan --json` 中的 `plan_seconds` 是计算计划的单调时钟耗时，独立于 `run`。计划只列出 lint 时才执行开发阶段的检查。效率守卫扩项时保留 `selected` 和 `selection.policy_guard.reason`，交审查者补验。

入口 v3 的 `lint` 组保留 `counter=log`、`granularity=group` 和组退出码。执行器先用 uv 解析锁定版本的环境，校验版本并直接启动其中的 Ruff。两个进程的退出码分别记录。日志末行 `AE-LINT: <JSON>` 提供下列增量字段，原始诊断按步骤保存在 `lint.log`。

| 字段 | 含义 |
| --- | --- |
| `groups[].lint_setup[]` | 每次工具准备的 `exit_status`、`seconds` 和失败时的 `reason`。仅首次 `cache_denied` 可在临时缓存重试一次，重试超时记为 `setup_timeout` |
| `groups[].lint_steps[]` | 顺序固定为 `check` 和 `format`。每步记录 `name`、`started`、`status`、原始 `exit_status`、`seconds` 和诊断定位 `diagnostic.log`、`diagnostic.section`。未启动时退出码为空，另记 `reason` |
| `groups[].counts` | `total` 只计 Ruff 实际启动数。退出 0 计 `passed`，退出 1 计 `failed`。其余退出码记步骤 `error`，未启动记 `blocked`。两者均不计为源码违规 |

要求两步均通过，且满足原有输入与证据资格要求。缺少 uv 时由 lint 执行器记录 `uv_missing`，两步均为受阻。工具受阻、异常或步骤证据缺失时组结论为 `error`，规则命中为 `failed`。两类均返回 1，混合情形逐步保留原因。中断和整组超时沿用原优先级。

`report` 对照已校验的日志和记录，缺步、退出码冲突或分组计数不一致会取消证据资格。入口 v1、v2 保留原组结论，分步未知，不跨版本复用。`report --efficiency --json` 的 `metrics.lint_steps` 分别统计实际执行、通过、违规、异常、受阻和未知。引用不计为执行，缺目录进入 `gaps`。若某步的样本全部未知，除未知数外的计数均为空，不能推断零失败。

#### 其他验证组

组记录里 `counter` 标明计数方式：`unittest` 表示按用例计数，`log` 表示从日志末尾的「N/M 通过」摘要行计数，`composite` 表示展开组。`granularity` 标明计时粒度：`case`、`group` 或 `scenario`。浏览器组（`counter=log`）的子进程在「N/M 通过」摘要后输出一行 `AE-SCENARIOS: <JSON>` 场景执行清单；入口解析该行并填进 `groups[].scenarios`，每项含 `id`（注册表稳定场景 ID）、`status`（`passed` / `failed` / `error` / `interrupted` / `not_run`）、`checks`（`total` / `passed` / `failed`）、`started_at`、`ended_at`、`seconds`，场景出错时另带 `message`；`granularity` 相应从 `group` 细化为 `scenario`。`not_run` 表示因提前停止（如中断）没有执行的场景，不算通过。日志里没有该行时保持空列表与整组粒度，兼容不带场景清单的旧输出。场景注册表与选择见 `docs/verify/browser-scenarios.md`。

服务安全自检的 `serve-check.log` 必须含有逐项 `PASS` 或 `FAIL`，与唯一的中文或英文摘要一致。缺行或矛盾时记为 `error`，空集合记为 `empty`，确有失败记为 `failed`。只有非空、全部通过且子进程正常退出才可用于验收。读取入口版本 3 的通过证据时，报告还会核对日志、计数和退出状态。缺证时保留原记录，在待验提交上补跑适用门禁。

分组的 `resources` 列出所需共享资源。按[同机资源隔离协议](isolation.md)，`lock.wait_seconds` 单列锁等待，`lock.held_seconds` 覆盖本组取得资源至释放期间的执行与收尾，不能重复加到墙钟上。`lock.borrowed_resources` 列出从上级借入的资源，持锁时间只计本组所用区间。旧记录缺少持锁字段时显示未知。等待超时写入 `lock.timeout=true`，组结论为 `timeout`，`started_at=null`，持锁为 0，`note` 保留资源名与持有者 pid。等待中断同样不启动本组。超时标记与执行结果矛盾时，报告拒绝采信。

纯文档 PR 自策略 v11 起可将产品组记为 `outcome=not_applicable`：保留请求组，`started_at=null`、`counts=null`、`cases=[]`，执行耗时为 0，不要求本地日志，不计入 `result.counts.groups`、通过数或效率执行样本。`note` 与 `result.notes` 写明「差异仅在文档允许列表内，由 CI 兜底」。整次门禁可为 `passed` 且 `usable_as_evidence=true`，条件仍包括正常结束、起止输入一致、证据完整及可信的内置文档判定；它不构成产品测试通过证据。报告读取时重新检查该判定，旧记录不要求这个新状态。

`groups[].started_at`（F 项起）来自本次子进程登记簿，是实际启动时间；未启动时为 `null`。等锁超时、缺依赖或因中断未启动的计划组不计入 `shadow.executed_groups` 和 `shadow.coverage`，即使它们仍保留在 `groups` 中说明未执行原因。被引用（`reused`）的组同样没有启动子进程，`started_at` 为 `null`，也不计入 `shadow.executed_groups`。

组记录另有一个引用字段（G 项起，仅 `outcome` 为 `reused` 的组）：`reuse` 含 `source_run_id`（被引用的 run）、`source_ended_at`（来源记录结束时间）、`source_fingerprint`（引用时的来源输入指纹，供报告重校验引用链）、`age_hours`（引用时来源记录的年龄）与 `reason`（复用理由）。

用例记录在 `groups[].cases`，每项含 `id`、`name`、`status`、`seconds`；非通过时加 `message`，发生子测试失败、错误或跳过时，分别带 `subtest_failures`、`subtest_errors`、`subtest_skips`。`status` 取 `passed`、`failed`、`error`、`skipped`、`interrupted`、`expected_failure`、`unexpected_success`。

单元组的 `counts.cases` 统计已执行的主用例，`passed`、`failed`、`errors`、`skipped` 等计数严格按主用例状态统计。同一主用例有多个子测试失败或错误时，不重复增加主用例数。子测试失败、错误和跳过分别计入 `subtest_failures`、`subtest_errors` 和 `subtest_skips`，不额外计成独立用例。全部子测试跳过的主用例记为 `skipped`；子测试有成功和跳过、没有失败或错误时，主用例记为 `passed`。

类 / 模块级 fixture 错误和跳过分别计入 `fixture_errors`、`fixture_skips`，不计入 `cases` 或主用例的 `errors`、`skipped`；`fixture_errors` 非零仍使组结论为 `error`。汇总计数分别累加各组的主用例、子测试和 fixture 计数。

unittest 执行期间捕获中断时，已完成用例保留原结果，中断中的用例标为 `interrupted`。组计数和汇总计数中的 `interrupted` 分别记录中断的主用例数。显式 `unit-related` 选择器的模块加载会传播 `KeyboardInterrupt`，入口将组结论记为 `interrupted`，退出码为 130；尚未执行的用例不计入 `cases`。

完整 `unit` 使用标准库的 `discover`：模块导入期间的 `KeyboardInterrupt` 会被包装成 `_FailedTest` 导入错误，记录为 `error`、退出码为 1。入口保留直接执行 `unittest discover` 的既有行为，不改写加载器。

### 证据

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `evidence.integrity` | 字符串 | 是 | `ok` 或 `degraded` |
| `evidence.record_path` | 字符串 | 是 | 固定 `record.json` |
| `evidence.logs` | 数组 | 是 | 每项含 `group`、`path`、`bytes`、`sha256`；文件缺失时为 `missing: true` |
| `evidence.cases` | 数组 | 是 | 用例明细的定位与条数，仅 unittest 计数的组 |
| `evidence.notes` | 数组 | 是 | 证据侧的说明 |

`evidence.logs` / `evidence.cases` 只描述本次运行自己的产物：被引用（`reused`）的组没有本地子进程产物，不产生条目，也不影响完整性判定——引用链的有效性由 `reuse` 决策时的来源校验和 `report` 的引用链重校验保证。

`children.json` 是子进程登记簿，每项含 `group`、`pid`、`pgid`、`started_at`、`reaped`、`exit_status`、`signal`。它只登记本次入口自己拉起的进程；入口不去盘点、不去结束任何未登记进程。登记或元数据写入失败时，入口退出前仍回收本次已登记且尚未结束的子进程。

Windows 上已关联 Job Object 的登记项，仅在直属进程退出且 Job 活动成员数确认为 0 后设置 `reaped=true`。根进程退出但后代仍存活、Job 查询失败或回收超时，都保持 `reaped=false` 并记录原因。

## 结论与优先级

组结论 `outcome` 的取值和触发条件：

| 取值 | 触发条件 |
| --- | --- |
| `passed` | 子进程退出码 0，且有用例或检查被执行，且没有全部跳过 |
| `failed` | 有用例失败或意外成功；`log` 计数组退出码非 0 |
| `error` | 有用例错误、fixture 错误、加载失败，或计时证据缺失 |
| `skipped` | 全部用例被跳过 |
| `empty` | 用例或检查数量为 0 |
| `timeout` | 超过 `--timeout` 被入口终止；或共享资源锁等待超过上限（C 项起，组没有启动子进程，note 写明等待的资源与持有者） |
| `interrupted` | 入口在等锁或组执行期间收到终止信号；子进程被信号终止；或 unittest / 浏览器入口捕获 `SIGINT` / `KeyboardInterrupt` 后以 130 退出。保留已执行用例与场景记录，尚未开始的场景记为 `not_run` |
| `unavailable` | 命令无法启动，例如找不到 `uv` |
| `wrapper_error` | 入口自身没能完成登记，例如记录写不进去 |
| `not_applicable` | 纯文档 PR 的产品测试不适用，由 CI 兜底；没有执行，不计入通过数，不作为产品测试复用来源 |
| `reused` | 组引用了一条当前仍有效的通过记录而没有重新执行（G 项起）。它不是跳过（空集合 / 全跳过是非成功），也不是新的执行：`counts` 为 `null`，引用链在 `groups[].reuse`；只有实际执行（`passed`）的组能再次被引用，复用不链式传递 |

整次运行的结论按下面的顺序取第一个出现的：`wrapper_error`、`unavailable`、`error`、`failed`、`timeout`、`interrupted`、`skipped`、`empty`、`passed`。计数分开表示，结论只是汇总；一次运行同时有失败和错误时结论是 `error`，两个数都在 `result.counts` 里。`reused` 不参与这条严重度链：它比 `passed` 更不严重，全部组都被引用时整次结论是 `passed`、退出码 0——报告与 `result.notes` 会明确列出哪些组是引用而非执行，`result.counts` 不把引用组的用例 / 检查计入通过数量。

入口 v2 可在组记录中追加 `execution`：`mode=isolated-processes/1`、实际并发上限 `jobs`，单元组另含各 worker 的退出码、独立耗时与 `inline` 标记。worker 的 `timing_precision=measured` 表示实际结束时刻；未能写出结束时刻时用 `reaped-upper-bound` 标记回收时刻的上界。敏感和未知模块留在原进程，组执行墙钟按父级区间记录；worker 与用例累计值可能重叠，不能相加为等待时间。执行边界见 [parallel-execution.md](parallel-execution.md)。

## 状态机

- `running`：入口已启动并写下记录，但还没有结束记录。父进程被 `SIGKILL` 或写记录中途被打断时，记录停在这个状态。
- `complete`：正常跑完，无论结论是通过还是失败。
- `aborted`：入口收到 `SIGINT` / `SIGTERM` / `SIGHUP` / `SIGBREAK`（Windows 控制台中断），已回收登记的子进程后写下记录。

只有 `complete` 且结论 `passed` 且覆盖最终输入且证据完整的记录才算可用的通过证据。`running` 与 `aborted` 都不是通过，也不会被后来的运行改写成通过。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 全部组完整成功 |
| 1 | 有失败、错误、空集合、全部跳过，或证据不可用 |
| 124 | 组超时（与 `timeout(1)` 一致） |
| 2 | 入口自身失败：参数用错、依赖缺失、记录写不进去 |
| 128 + 信号值 | 入口被信号中断 |

完整执行的成功 / 失败退出码语义与直接跑等价命令一致：`python3 -m unittest discover tests` 成功返回 0、有用例失败返回 1。例外是空集合与全跳过：直接跑 `unittest` 返回 0，入口返回 1，因为两者都不能显示为完整成功。

## 证据可用性

`report` 只读记录，不启动产品测试，也不改写落盘的 `record.json`。文本与 JSON 输出都反映本次读取时的证据校验结果，保留原运行的 `result.outcome` 和 `result.exit_status`。发现完整性问题时，输出中的 `result.usable_as_evidence` 为 `false`、`evidence.integrity` 为 `degraded`，并列出校验问题；不能仅凭原记录的通过标记判断证据可用。

JSON 报告在记录副本上追加 `report_validation.problems` 字符串数组，列出本次读取发现的问题；没有问题时为空数组。该字段只存在于报告输出，不写回原记录。

下面几种情况都判为证据不可用，`report` 退出码为 1，不静默成功：

- 运行目录或 `record.json` 不存在，说明这次运行没有留下结束记录；
- `record.json` 是半写或损坏的 JSON；
- `schema` 不是本入口认识的版本；
- `state` 不是 `complete`；
- `result`、`input`、`commit` 等必要对象损坏，按字段列出问题。读取引用来源时采用相同检查
- 实际执行的组缺失独立的 `<组名>.log` 普通文件、重复登记、借用其他组的日志，或内容校验和与记录不一致
- 必要的 `evidence` / 日志数组或实际执行组的日志定位、字节数、校验和缺失；实际执行组的启动时间或执行时长缺失 / 无效（非有限、负数、布尔或错误类型）；相同校验由单记录报告、证据复用和效率投影共用；
- 记录里有引用（`reused`）的组，而被引用的来源 run 当前校验失败、来源输入指纹与引用时不一致、来源组不再是实际通过的执行，或来源当前不能作为通过证据（G 项起，报告对引用链做与读取时同一套的重校验）。

元数据写失败的优先级：子进程的退出码优先。测试已经失败时，记录写不进去不会把退出码改成 0；测试通过但记录写不进去，入口返回 2 并明确报告。

## 当前提交与历史记录

`plan --json` 保留展开后的 `selected`，另列适用的 `applicable`、本次排除的 `not_applicable`、`no_reuse` 和显式选择器附带契约后的 `selectors_effective`。用 `input.head`、`input.fingerprint` 对照运行的 `commit.head`、`input.fingerprint`。用 `selection` 对照运行和报告里的 `context.selection`，其中 `suggested` 保留策略原建议。实际启动的组看 `shadow.executed_groups`，实际用例和场景看 `groups[].cases`、`groups[].scenarios`。

入口 v3 的通过证据回读时核对起止快照、指纹和提交。单元组即使用例全过，进程收尾非零退出也会记为错误，并保留组退出码。实际通过的单元组还须具有匹配的 `.cases.json`，校验运行编号、发现模式、选择器、逐用例记录与计数，空集合或全跳过无效。复用策略 v4 拒绝基线缺失或无法排除宿主资源依赖的来源，继续按相同版本核对来源与引用。

只有显式指定 `report --gate pr`、`--gate ci` 或 `--gate ci-lint` 才检查当前提交的门禁资格，具体流程见[接入说明](onboarding.md#如何核对待合并的版本)。`report_validation.gate` 标明所核对的范围，问题保存在 `report_validation.problems`。`report_validation.record_valid` 标明原记录是否通过完整性校验。门禁失败时仍展示已核实的 Ruff 两步结果，日志受损时标明未知。浏览器全量验收还核对日志中的完整模式、注册顺序、逐场景通过状态和检查数，每个场景必须实际执行且全部检查通过。旧版整组日志仍能按原语义回看。校验失败只影响本次读取，不修改原记录。

## 影子对照（F 项）

选测建议在 `run` 开始时计算（与 `input.at_start` 同一快照），写在 `context.selection`，schema 为 `ae-verify-selection/1`；建议不改变实际执行的组。主要字段：

| 字段 | 说明 |
| --- | --- |
| `context.selection.strategy_version` / `strategy_source` | 策略版本与来源（`builtin` / `override`） |
| `context.selection.changes` | 有效差异：`added`、`deleted`、`modified`、`renamed`（含 `from` / `to` 两端）、`untracked`、`staged`、`unstaged`、`counts` |
| `context.selection.matched_rules` | 命中的映射规则，每条含 `id`、`why`、`paths`、`selectors`、`scenarios`、`serve_check` |
| `context.selection.doc_exempt` / `unknown_paths` | 允许列表豁免的文档（带类别）与未分类路径 |
| `context.selection.manifest_check` | 测试清单覆盖检查：`new_tests`、`deleted_tests`、`renamed_tests`、`problems` |
| `context.selection.fallback` | `null` 或 `{kind, reason}`；kind 见 selection-strategy.md 的回退表 |
| `context.selection.suggested` | `runs_tests`、`groups`、`selectors`（附带契约前）、`selectors_effective`（附带后）、`contract_added`、`scenarios`、`serve_check`、`not_applicable`、`notes` |

对照结果在 `shadow`（同内容另存运行目录 `shadow.json`，schema `ae-verify-shadow/1`）：

| 字段 | 说明 |
| --- | --- |
| `shadow.comparable` / `incomparable_reason` | 输入快照可用、运行期间指纹未变、运行正常结束且整次结论不是超时 / 入口错误 / 依赖缺失、实际执行含完整单元且有可对应的真实执行用例，齐备才可比较；允许断言失败作为遗漏分析的证据，超时 / 空集合 / 全跳过 / 加载错误不可比较；否则写明原因 |
| `shadow.run_outcome` / `shadow.usable_as_evidence` | 整次运行的最终结论与证据可用性（与 `result` 同值），随影子记录一起落盘 `shadow.json`；读取报告发现证据损坏时，报告副本中的影子可用性同步降级，落盘原件保留 |
| `shadow.coverage` | `unit` / `serve-check` / `browser` 是否实际执行 |
| `shadow.suggested_groups` / `suggested_selectors` / `executed_groups` | 建议范围与实际执行并列 |
| `shadow.browser_planned_scenarios` | 建议的浏览器场景；浏览器未执行时仅在计划层对照，不构成遗漏证据 |
| `shadow.failures` | 本次实际失败的用例 / 检查 / 场景清单（保留，不因建议范围而丢弃） |
| `shadow.candidate_omissions` | 候选遗漏：可比且未回退时，落在建议范围外的失败；每条带 `attribution`（`selector-gap` / `infrastructure`）与 `paths_hint` |
| `shadow.rule_candidates` | 修正映射规则的候选（受审查的策略变更，不自动应用） |

影子对照不改变 `result.outcome`、退出码与 `usable_as_evidence` 的判定；影子计算自身失败时降级为 `comparable=false` 并写明原因，不吞掉门禁结果。

## 证据复用（G 项）

复用规划在执行前完成（规划耗时计入排队时间），写在顶层 `reuse` 字段（策略本体与判定逻辑在仓库根 `verify_evidence.py`，schema `ae-verify-reuse/1`）。主要字段：

| 字段 | 说明 |
| --- | --- |
| `reuse.policy_version` | 复用策略版本；判定逻辑变化时递增，来源记录的版本不一致即拒用（因此统一入口 G 之前的记录永远不参与复用） |
| `reuse.enabled` / `reason` | 是否启用与未启用原因：`--no-reuse` 显式绕过、`pr` / `ci` 门禁阶段、输入指纹不可用、会话身份无法确认、请求组全部依赖宿主机状态 |
| `reuse.freshness_hours` | 保鲜窗口（缺省 24 小时）：本地证据的新鲜度上限，不代表外部状态在窗口内稳定 |
| `reuse.session_scope` / `environment_scope` | 会话边界（同一产物根且 `context.session.id` 相同）与环境比对范围（`os`、`python`、`ci`、`config_summary`） |
| `reuse.decisions` | 与请求组一一对应。`decision` 为 `reuse` 时带 `source_run_id`、`source_ended_at`、`source_fingerprint`、`source_phase`、`source_scope`（来源组与已验证选择器）、`source_environment`（参与比对的来源环境摘要）、`age_hours`、`reason`；为 `run` 时带 `reason`（最近一条拒用原因）与 `attempts`（最多 5 条，整体拒因与组级拒因合并后按候选新到旧排序） |

一个组被引用必须同时满足：当前阶段与来源阶段都在复用白名单（`issue`、`development`、`review`、`manual`）；组不依赖同机宿主机状态（`groups[].resources` 为空）；来源输入指纹与当前一致（或差异被证明仅在文档允许列表内，见下），且来源确认覆盖最终输入、基线一致（基线提交差异同样只在文档允许列表内时不算不同）；环境比对范围内一致；请求范围被来源已验证范围覆盖（`serve-check` 按组名；`unit-related` 按归一化模块选择器，点名到类 / 用例的按疑点复测不复用）；来源证据在读取时通过 `report` 同一套校验且 `usable_as_evidence` 为真；来源结束时间在保鲜窗口内且不在未来；入口版本、选测策略版本与复用策略版本一致。任何一条不满足就实际执行。

**文档无关等价**仅适用于产品测试组。完整指纹不同时，两侧都使用内置选测映射、非文档输入摘要（`core_digests`）一致，且 HEAD 间的变更都在文档允许列表内，才可认定输入对产品测试等价。复用理由会记录这一判定。复用策略 v3 要求 `lint` 的完整输入指纹一致。修改 `docs/assets/` 中的 Python 文件后，再次请求 `lint` 会实际执行 Ruff。

引用只来自实际执行的组（`outcome` 为 `passed`），不能以同组的复用结果再次作为来源；来源记录的其他组若引用更早证据，仍递归校验完整引用链，循环引用拒用。`result.counts` 不计入引用组的组数、用例或检查；`index.jsonl` 行内新增 `reused_groups` 数组。`report` 读取时与规划共用会话、输入、环境、版本、阶段、覆盖及保鲜判断；来源被篡改、损坏、超期或失效时，证据完整性、可用性与影子结论同步降级，落盘原件不改写。

README 入口迁移后的选测策略版本为 v13。旧策略记录仍按原 schema 读取和报告；版本不同的记录不参与复用，也不因文档无关等价而放行。

## 扩展点

B–H 在同一个 schema 上追加，不改已有字段：

- 全局词典契约（B，已交付）：无参数全词典检查的唯一权威位置是 `tests/test_i18n_catalog_contract.py`；`unit-related` 组固定附带它（`verify.py` 的 `RELATED_CONTRACT_SELECTORS`），契约模块缺失时局部组加载失败报 `error`，不会静默失去保护。F 的组映射直接引用这一模块与常量。
- 组级隔离与锁（C，已交付）：`groups[].resources`、`groups[].lock`、`timing.lock_wait_seconds`、`timing.cleanup_seconds`、`environment.isolation`；`children.json` 的所有权登记保持不变。
- 浏览器场景拆分（D，已交付）：`groups[].scenarios` 由浏览器入口的场景执行清单（日志里的 `AE-SCENARIOS:` 行）填充，`granularity` 细化到 `scenario`；场景注册表、选择与旧参数别名见 `docs/verify/browser-scenarios.md`。
- 阶段选测与影子对照（F，已交付）：`context.selection` 与顶层 `shadow`（另存 `shadow.json`）；`input.fingerprint` 与 `changed_since_baseline` 沿用既有语义，不需要新字段。策略版本、回退情形与样本清单见 [selection-strategy.md](selection-strategy.md)。
- 证据复用（G，已交付）：顶层 `reuse` 与 `groups[].outcome = "reused"`（另见 `groups[].reuse`）；匹配按 `input.fingerprint`、`environment`、`groups[].name` 与 `context.phase`，通过判定使用当前校验后的 `usable_as_evidence`，不跳过证据完整性校验；`--no-reuse` 强制全部重跑。语义见「证据复用（G 项）」。
- 持续报告（H）：从索引和当前校验后的原始记录生成 `ae-verify-efficiency/1` 投影，详见 [efficiency.md](efficiency.md)。浏览器组追加可选 `browser_environment`（schema、browser、channel、version、playwright），由测试进程实测；旧记录缺失时标记不可比较。原始记录不改写。

## 已知限制

- 自检组按整组计时；浏览器组已细化到场景级（D），单个场景内部的检查仍按整场景合并计时。
- playwright 版本记为声明依赖，没有实测值。
- 指纹只覆盖 git 认识的路径与被跟踪内容；被忽略的目录（例如 `.venv/`）属于环境，不算输入。
- `wrapper_seconds` 是入口自身开销的实测值，不含子进程启动时操作系统层面的抖动。

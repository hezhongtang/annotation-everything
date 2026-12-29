# 核对 GitHub 上的合并与发布条件

[#272](https://github.com/hezhongtang/annotation-everything/issues/272) 覆盖 W05–W07、W09。审查者在待合并提交上核实全量审查、[本地 PR 门禁](onboarding.md#如何核对待合并的版本)与两项正式 CI。平台实际强制范围以 `main` 生效规则为准。即使可以点合并，以上任一项缺证仍不得合并。

## 哪些运行算数

[CI](../../.github/workflows/ci.yml) 对 `pull_request` 和 `main` 的每次 `push` 都运行两项正式作业。文档允许列表只影响本地产品测试。两项都由 GitHub Actions（应用 ID `15368`）报告，均须为 `completed / success`，每项按最新有效结果核对。

| 正式作业名 | 构件 | 在对应检出中回读 |
| --- | --- | --- |
| 单元测试与服务安全自检（Python 3.12） | `verify-python3.12` | `python3 verify.py report --latest --gate ci` |
| Lint 静态检查 | `verify-lint` | `python3 verify.py report --latest --gate ci-lint` |

1. 用户发起 PR review 后记录全量审查结论及提交，非小改动附独立审查。核对同一干净 PR 分支的 `python3 verify.py report --run <ID> --gate pr`。未审、缺适用组、过期或只有旧版通过均须补验。
2. 从下面的只读查询取得 PR 源提交和 CI 运行 ID。选择本 PR 的最新正式运行，检查事件、工作流、源 SHA、两项作业及尝试号。临时试合并检出与源 SHA 可以不同。两份摘要应对应同一源 SHA 和同一检出 SHA。确认该试合并仍针对当前基线，冲突或基线改变时重新核对。
3. 对照两份摘要和构件。需要复查时分别在对应的可信检出上指定 `--out-dir <构件中包含 runs 的目录>` 和 `--run <ID>`，不要在 PR 源提交上直接验证试合并构件。产品作业分别检查测试退出码与 `--gate ci` 退出码。即使测试组全通过，输入变动、证据不完整或门禁校验异常仍会使作业失败。失败后保留构件和门禁摘要，只有效率摘要允许失败。发现缺证时重跑相应作业。合并前重新读取 PR 头，变更后重新验收。

```sh
pr=281
repo='hezhongtang/annotation-everything'
sha=$(gh pr view "$pr" --repo "$repo" --json headRefOid --jq .headRefOid)
gh pr view "$pr" --repo "$repo" --json headRefOid,baseRefName,mergeStateStatus,isDraft
gh api "repos/$repo/actions/workflows/ci.yml/runs?event=pull_request&head_sha=$sha" \
  --jq '.workflow_runs[] | [.id,.run_attempt,.head_sha,.event,.conclusion,.pull_requests[].number]'
gh api "repos/$repo/commits/$sha/check-runs" \
  --jq '.check_runs[] | [.head_sha,.name,.app.id,.status,.conclusion,.details_url]'
gh pr checks "$pr" --repo "$repo" --required
```

`gh pr checks --required` 只显示当前规则覆盖的检查。用 `gh api "repos/$repo/actions/runs/$run/jobs?filter=all"` 区分重跑前后各项作业，`run` 取上面确认的运行 ID。只重跑失败项时，平台可沿用同一运行中另一项的原始成功结果。核实对应提交、尝试、时效与原构件。旧 SHA 成功、状态缺失、排队、跳过、中断或取消均不能替代成功。

## 实际触发与恢复证据

以下历史样本取自 GitHub Actions 的 `head_sha`、`started_at` 与 `completed_at`。耗时以秒计，不含排队。所有行都预期触发两项，实际名称同上。短 SHA 可在链接的运行详情核对。历史作业证实触发和耗时，不能用作本次合并证据。

| 变更 | 事件 | 源 SHA | CI 运行 | 产品 | Lint |
| --- | --- | --- | --- | --- | --- |
| #242 Python 测试代码 | pull_request | `0ad699f17` | [48998266983](https://github.com/hezhongtang/annotation-everything/actions/runs/48998266983) | success 431 | success 12 |
| #242 合并 | push · main | `b3001622d` | [49001391716](https://github.com/hezhongtang/annotation-everything/actions/runs/49001391716) | success 450 | success 7 |
| #223 仅两份 README | pull_request | `daafa7a9b` | [46375344277](https://github.com/hezhongtang/annotation-everything/actions/runs/46375344277) | success 434 | success 11 |
| #223 合并 | push · main | `f1596b05f` | [46376447172](https://github.com/hezhongtang/annotation-everything/actions/runs/46376447172) | success 499 | success 12 |
| #255 含 SKILL.md | pull_request | `8bd266054` | [49481803487](https://github.com/hezhongtang/annotation-everything/actions/runs/49481803487) | success 682 | success 9 |
| #255 合并 | push · main | `9ce2b157f` | [49485351471](https://github.com/hezhongtang/annotation-everything/actions/runs/49485351471) | success 750 | success 10 |
| #186 含 ci.yml | pull_request | `dc02fce87` | [44293899364](https://github.com/hezhongtang/annotation-everything/actions/runs/44293899364) | success 381 | success 8 |
| #186 合并 | push · main | `6f1f56fcf` | [44294982309](https://github.com/hezhongtang/annotation-everything/actions/runs/44294982309) | success 403 | success 12 |
| #281 后续提交打断旧运行 | pull_request | `83c951ee7` | [52436351150](https://github.com/hezhongtang/annotation-everything/actions/runs/52436351150) | cancelled 750 | success 22 |
| #281 下一提交 | pull_request | `9587055f6` | [52437993390](https://github.com/hezhongtang/annotation-everything/actions/runs/52437993390) | failure 567 | success 12 |
| #257 合并，重跑失败项 | push · main | `e0564a480` | [51498418363](https://github.com/hezhongtang/annotation-everything/actions/runs/51498418363) | failure 863 → success 571 | success 13，沿用 |

2026-12-29 取样时，从表中 #186 的 PR 运行至 #281 的 `52439787309` 共 101 次正式运行。67 次成功、10 次取消、1 次在跑。逐一回看其余 23 次失败运行的最新尝试，均为产品作业失败且 Lint 成功。样本未见 Lint 误拦。取消项不算通过，也不据此推断早期尝试或已过期构件的内容。

- `9587055f6` 的[试行 52437993461](https://github.com/hezhongtang/annotation-everything/actions/runs/52437993461) 用时 12 秒，发现两份 SVG 末尾换行偏差并保留一项合成例外。同期产品作业因输出覆盖保护的兼容用例失败，须在原分支修复。成功的试行不能抵销产品失败。
- `02dd834b3` 的[试行 52439787351](https://github.com/hezhongtang/annotation-everything/actions/runs/52439787351) 用时 44 秒，含两条告警及四个 `actions.tool` 受阻。步骤退出 1，作业 success，构件 `18111346131` 中这四项没有检查退出码，覆盖未完成。[正式运行 52439787309](https://github.com/hezhongtang/annotation-everything/actions/runs/52439787309) 的 Lint 独立成功，用时 11 秒。检出 `4003224e5`，构件 `18110926905`，记录 `20261229T031747Z-57f5ad`。工具准备 1.350 秒，静态和格式分别为 0.075、0.114 秒，三项均退出 0。用真实单提交浅检出回读 `--gate ci-lint` 成功，换成产品范围 `--gate ci` 被拒。
- [独立试行](../../.github/workflows/text-trial.yml) 用自己的并发组，正式 CI 和 [Release](../../.github/workflows/release.yml) 不依赖它。试行专用工具故障按[试行说明](text-trial.md)补验。正式 Lint 看 `verify-lint` 中的 `lint.log` 和[分步诊断](onboarding.md#lint-如何判定通过)。工具持续受阻时两步未启动，不能记规则失败。已启动的静态违规和格式偏差分别按规则号和文件定位，单步失败仍看另一项结果。环境问题恢复后重跑原提交，改代码则验新提交。

## 保护规则的启用与恢复

**历史快照（启用前）**。2026-12-29 只读回查时，[protect-main](https://github.com/hezhongtang/annotation-everything/rules/26678458) 为 active，匹配默认分支，要求 PR、仅 squash，禁止删除和非快进更新。状态检查只有表中产品项，`strict_required_status_checks_policy=false`。该时点的 Lint 要求由审查者落实。[protect-release-tags](https://github.com/hezhongtang/annotation-everything/rules/26678471) 为 active，禁止更新、删除和强推 `refs/tags/v*`。在 #281 的 `02dd834b3` 上，`gh pr checks --required` 只列出待完成的产品作业，直接查检查列表则还有已成功的 Lint 和试行。PR 同时为草稿，不能将 `BLOCKED` 单独归因于检查。

**启用后回读**。2026-12-29 11:43:38（UTC+8）仅追加 `Lint 静态检查`。11:44:09 核实规则集与 `rules/branches/main` 一致，两项正式作业均为必需项，都绑定 GitHub Actions（`15368`）。其余保护、严格模式、权限和 `v*` 标签规则不变。以下为当时的 PR 样本，验收最新提交仍须重新查询。

| PR 源 SHA | 正式 CI（第 1 次） | 启用后 `gh pr checks --required` | 当时状态 |
| --- | --- | --- | --- |
| #280 `ea2ae70e3` | [52435459797](https://github.com/hezhongtang/annotation-everything/actions/runs/52435459797) | 产品 success 674 秒、Lint success 13 秒 | CLEAN |
| #281 `573f31b83` | [52441805961](https://github.com/hezhongtang/annotation-everything/actions/runs/52441805961) | 产品 in_progress、Lint success 8 秒 | 草稿 BLOCKED |

启用前这两份 PR 只列产品项。[#281 试行](https://github.com/hezhongtang/annotation-everything/actions/runs/52441805929)独立成功，用时 32 秒，未列为必需项。#283 的 `15bdc2e3a` 无检查且有合并冲突。两份受阻 PR 都有其他阻断原因，当时无法单独归因。后续复核见下文。

以下命令只读。

```sh
gh api "repos/$repo/rulesets/26678458"
gh api "repos/$repo/rules/branches/main"
gh api "repos/$repo/rulesets/26678471"
```

1. 确认各类触发、分步失败归因、试行隔离、耗时和恢复记录齐全且无已知误拦。无需固定观察期。缺场景或权限时登记待验，维持人工核对两项。
2. 有权限的维护者保存上述三份快照，在当前 `protect-main` 必需状态列表中仅追加 `{"context":"Lint 静态检查","integration_id":15368}`，保留产品项、适用范围、严格模式、其他保护与既有权限。不添加试行、不使用管理员绕过。
3. 重复三次查询，核对规则集与实际作用于 `main` 的要求一致。交接记录附回读时间、前后差异、当前 PR 头、两项检查、运行 ID 和未满足项。用正常 PR 等待检查时的必需状态与合并阻断原因验证。草稿、冲突或其他保护也可阻挡合并，不能单凭不可合并就归因于 Lint。未观察到的缺失、失败、取消或仅旧提交成功情形分别保留待验，不能用模拟结果冒充线上强制证据。
4. 若出现误拦，先查名称、应用 ID、SHA、事件、并发取消、运行器与工具，再恢复同版本重跑。误配时由有权限的维护者核对当前差异，仅恢复此次新增项到变更前状态，保留并发变更、产品必需项和标签保护。回读确认后继续人工检查两项，记录原因与待补证据。

## 启用后的线上复核

2026-12-29，审查者回读 [protect-main](https://github.com/hezhongtang/annotation-everything/rules/26678458) 和实际必需项，产品测试与 Lint 都绑定 GitHub Actions（应用 ID `15368`）。以下 PR 均为非草稿，检查时都没有文本冲突，基线为 `aa4192e`。

| 同版本检查 | 观察结果 |
| --- | --- |
| [#281 · 0885f6b](https://github.com/hezhongtang/annotation-everything/actions/runs/52454759548) | 两项未报、仅 Lint 成功、产品测试失败时均为 `BLOCKED`。旧头的成功不能替代。 |
| [#288 · 78934f0](https://github.com/hezhongtang/annotation-everything/actions/runs/52462191815/attempts/1) | 专用合成反例只触发 F401。产品成功，Lint 失败，合并为 `BLOCKED`。 |
| [#288 · 仅重跑失败项](https://github.com/hezhongtang/annotation-everything/actions/runs/52462191815/attempts/2) | 产品成功记录沿用原时间，检查 ID 改变。Lint 排队和取消时分别回读，均为 `BLOCKED`。 |
| [#281 · 16a9e18](https://github.com/hezhongtang/annotation-everything/actions/runs/52457186796) | 正式两项成功，状态为 `CLEAN`。仍需独立审查及适用的本地验收。 |

[反例 PR](https://github.com/hezhongtang/annotation-everything/pull/288) 已关闭且未合并，临时分支已删除。核对前后规则不变。复验时保留源提交、基线、尝试号、检查 ID、实际起止时间、必需状态和合并状态，避免把重跑时重新分配的检查 ID 误计为一次新执行。

## 合成验收与发版边界

| 同一候选提交 B 的证据 | 允许的动作 |
| --- | --- |
| 两项正式 CI 均成功，本地验收通过，尚缺全量审查 | 等待审查完成 |
| 已审、两项 CI 成功，但本地仅有开发快检或旧提交 A 的记录 | 在 B 补验本地 PR 门禁 |
| 已审、本地验收通过，任一正式项缺失、失败、取消或仅 A 成功 | 在 B 修复或补跑所缺项 |
| 已审、本地验收及两项 CI 都通过，试行告警或受阻 | 确认其他保护都满足后，允许按约定 squash |
| 合并提交 C 仅有 B 的 PR 成功、其他分支的成功或试行成功 | 不得为 C 创建新标签 |

发版仅沿用既有工作流。自动触发要求本仓库 `main` 推送的正式 CI 成功，手动恢复也要由 [release.py](../../tools/release.py) 核对目标提交位于 `origin/main`，并按提交、分支、推送事件和正式工作流查成功记录。新增的 `branch=main` 查询在 `e0564a480` 上回读到表中同一成功运行的第 2 次尝试。只有版本前进才创建新标签。合成[发布测试](../../tests/test_release.py)核对缺少成功记录、分支错误、回退、重复版本与历史补全。未实际创建标签或 Release。

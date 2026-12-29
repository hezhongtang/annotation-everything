## 关联 issue

Closes #

<!-- 一个 PR 只关闭一个 issue。例外：父 issue 的最后一个子 issue，在这里同时写 Closes #父编号。没有 issue 的小改动删除上一行。 -->

## 改动

- 

## 验收标准核对

<!-- 逐条说明实现状态；依赖全量验证的标记「待 PR review 验证」，有证据支持后再在 issue 里勾选。未满足的列在这里并说明原因。 -->

<!-- #265 子任务按 docs/verify/onboarding.md 的「质量门禁子任务的实施标准」填写。其余 PR 删除此段。 -->
<!-- 矩阵行 / 场景、缺陷及检查位置、预期允许或阻断的动作。维持项可引用有效覆盖。 -->
<!-- 新增或改动规则逐项附改前复现、反例命中、正例或合法边界、还原复查，以及适用的缺证场景和副作用。列出命令、同版本证据、耗时、误报与例外、未测项和补验人。 -->

## 开发阶段快速检查

<!-- 完成适用的快速检查即可开 PR；纯协作文档、README 与本模板改动的单元测试标记「不适用」。类型检查仍未配置；超时、锁等待、环境阻塞与未执行项都如实填写，不能记作通过。 -->

- 快速相关单元测试：<!-- 命令、范围与结果；优先点名用例 / 类，单次反馈目标 60 秒。慢项与选测全量回退移交 PR review。 -->
- Lint 计划与证据（AE-LINT-EXEC-01）<!-- `python3 verify.py plan --group lint --phase development` 只列 lint 时运行 `python3 verify.py run --group lint --phase development`。扩项则移交完整计划、原因和补验责任。记录提交、输入指纹、run ID、计划 / 工具准备 / 等待耗时。 -->
- 全仓静态检查 <!-- Ruff 0.17.5，`ruff check .` 的状态、原始退出码和耗时。 -->
- 全仓格式检查 <!-- `ruff format --check .` 的状态、原始退出码和耗时。主动修复仅限本次独占、安全且能证明等价的内容，附写入范围与二次复查。 -->
- 恢复与待验 <!-- 记录首次原因、至多一次自动恢复及结果、待验范围和补验人。附 `report --run <ID>` 与 `lint.log`。未启动、证据未知或仅旧提交通过均保持待验。 -->
- 空白检查：<!-- `git diff --check`（单列为空白检查，不等同于 Lint 或格式化）。 -->
- [ ] 改了 skill：已运行 `python3 ae.py install`
- [ ] 按 AGENTS.md「README 维护」检查过中英两份 README

## PR review（用户手动调用 agents 后填写，合并前完成）

<!-- 以下项目不作为开 PR 的前置条件。开发 Agent 填写待验证范围后交接；审查 Agent 完成全量审查、测试和 CI 收敛。统一验证入口生成结构化证据，直接诊断命令的输出不能替代门禁记录。 -->
<!-- 交接条件与审查门禁的区分：仅下方前两项「交接前核对」是开发 Agent 开 PR 或推送后、结束交接前要核对的交接条件（核对无冲突与 CI 已触发即可，不要求 CI 全部通过）；「待验证范围」及其后各项仍不作为开 PR 的前置条件，留待审查阶段与合并前完成。 -->

PR 存在合并冲突时，GitHub 不运行 `pull_request` 事件触发的工作流（此时 `gh pr checks` 可能显示 `no checks reported`，不代表在排队）。开发 Agent 在开 PR 或推送后、结束交接前核对以下两项（「CI 已触发」指当前 head 已有运行记录，不等于「CI 全部通过」，排队中 `queued` 或运行中 `in_progress` 即算已触发）：

- [ ] 交接前核对·无合并冲突：`gh pr view --json mergeable,headRefOid` 的 `mergeable` 不是 `CONFLICTING`（`UNKNOWN` 时稍后重查）。若为 `CONFLICTING`，在本分支合并 `origin/main` 解决冲突后再推送、核对；已推送分支不 rebase、不 force push。核对结果：
- [ ] 交接前核对·当前 head 已触发 CI：当前 `headRefOid` 对应提交已有 CI 运行记录——`gh run list --branch <分支> --limit 5 --json databaseId,headSha,status` 中 `headSha` 与 `headRefOid` 一致的记录（或 `gh run list --branch <分支> --limit 5` / `gh pr checks <PR号>`），不能只有旧提交的运行记录。运行 ID 与状态：

<!-- 若因环境阻塞无法完成上述交接前核对，保持未勾选，并在下方「待验证范围 / 已知阻塞」写明未完成交接及阻塞原因；没有 CI 运行记录时如实写未触发，不能写成「CI 在跑」。以上核对不要求等待 CI 全部通过。 -->

- 待验证范围 / 已知阻塞：
- [ ] 全量代码审查（非小改动包含独立审查）
- [ ] PR 门禁：`python3 verify.py run --group all --phase pr --pr <编号>`（符合内置文档允许列表的纯文档 PR 记录产品测试 `not_applicable`、由 CI 兜底；其余 PR 实际执行完整单元 + 服务安全自检 + 完整浏览器，不能引用快速检查替代）
- 正式 CI 运行 ID / 尝试号、PR 源 SHA 与实际检出 SHA、`protect-main` 生效项 <!-- 按 docs/verify/github-checks.md 回读。缺失、失败、取消或仅旧提交通过均待补验，试行单列。 -->
- [ ] 最新提交的产品 CI `单元测试与服务安全自检（Python 3.12）` 通过
- [ ] 同一提交的独立 CI `Lint 静态检查` 两步通过，附 `verify-lint` 摘要
- [ ] 审查问题已在原分支修复并重新验证，`review` 补测单列
- [ ] 附 run ID、输入指纹 / 提交、环境、实际范围与 `report --run <ID>` 证据链；按需补充效率报告的缺口和未达标项

<!-- 未完成审查或验证时保持上述项未勾选，issue 随通过门禁后的合并自动关闭。 -->

## 兼容性

<!-- 对已有审阅目录、旧版服务和旧数据格式的影响；没有影响也写明。 -->

# 受控文本只读试行

开发者和审查者用同一入口盘点 Git 跟踪路径的工作树内容。先确认计划仅含 `text-trial`，再单独执行。

```sh
python3 verify.py plan --group text-trial --phase development
python3 verify.py run --group text-trial --phase development --no-reuse
python3 verify.py report --run <ID>
```

查看 `.verify/runs/<ID>/text-trial.json` 的逐项诊断和 `text-trial.log` 的分类汇总。回读报告会核对清单摘要。独立工作流 [text-trial.yml](../../.github/workflows/text-trial.yml) 在 PR 和 main 推送时运行，摘要显示试行步骤的实际结果，构件 `verify-text-trial` 仅含脱敏清单。试行的告警、工具故障和旧 PR 的取消不改变正式 CI 和发布条件。原有 `lint`、`all` 及运行时依赖限制继续生效。

## 怎样判断结果

- 退出 0 表示试行按适用范围完成。检查 `issues` 中的 `error`、`warning`、`format` 和有意保留的 `exception`。告警需按位置复核。未注册类型、读取失败、工具异常或无有效输入时覆盖未完成，查 `files[].reason`、`protection`、`steps` 和 `blocked`。恢复检出、编码、uv 缓存或锁定工具后按同一版本重跑。超时、中断和入口错误沿用 verify.py 的退出码。
- `coverage` 逐类列出总量、基础规则实际执行数 `basic_executed`、所选检查均已执行的文件数 `executed`、各级问题、保护数、未完成文件数与耗时。基础规则核对 UTF-8、控制字符、冲突标记、行尾及末尾 LF。编码出错和符号链接不读作正常文本。内嵌 HTML、CSS、JavaScript 和 Python 围栏在所属文件的 `fragments` 标注行号，不重复计文件。二进制、强制跟踪的忽略路径、生成目录和材料隔离项单列。隔离目录和敏感文件名忽略大小写，隔离项不留路径和内容。开发检出仍仅允许合成资料。
- Python 文件由 Ruff 0.17.5 依次执行静态和格式检查。带 Python 围栏的 Markdown 文件仅计入 Ruff 格式检查，支持反引号、波浪线和 `python`、`python3`、`py` 标记。共用锁定环境和项目配置，限定受控路径，批量耗时归入 Python。正式 Lint 的全仓命令与 E402 例外照旧。AE 入口和技能运行脚本另查静态导入及字面量动态导入，允许标准库和随技能交付的模块。完整单元中的 `RuntimeImportsTests` 守住既有约束。计算生成的导入名称须人工复核。未引入类型检查器或新运行依赖。
- JSON、JSONL、XML 和 SVG 另作结构解析。许可与副本、逐字输出、既有生成快照按 [受保护字节清单](../../fixtures/verify-text-bytes.json) 对照。工作树与已知 HEAD 原文不一致时标记首个差异行，缺少原文时定位文件。整库试行还按清单反查缺项。已移出索引、已隔离、不可读分别报 `protected.missing`、`protected.excluded`、`protected.unreadable`，覆盖保持未完成。隔离项只定位到清单，保留路径与内容隔离。变更应由对应生成或许可同步流程完成，核实差异后单独审查清单更新。复核既有契约用 `tests.test_license.LicenseFilesTests` 与 `tests.test_core.ShowBaselineTests`。
- 专项模块 `verify_text_web.py`、`verify_text_config.py` 在受控开发工具目录注册。模块给出 `VERSION`、`KINDS`，按文件调用 `check(path, text, files, root)` 返回诊断迭代器。每项包含 `rule`、`line`、`severity`、脱敏的 `message`，可附 `fragment`。缺模块、脱离跟踪、符号链接或工具未运行时，按应检查的范围报告 `blocked`。文件分类和 Web 专项分发都忽略扩展名的大小写。显式选测只核对选中的工具。只有 `tools` 和 `steps` 记载的专项才有执行证据。

## 首次实扫与存量

[首次基线](text-baseline.json) 保留干净提交 `d77135d` 的试行结果，省去逐文件成功清单。两次独立执行墙钟为 0.866 秒、0.710 秒，输入摘要、文件清单及问题指纹一致。530 个跟踪文件中，16 类文本共 497 份执行基础检查，另有 33 份二进制，未知和未完成均为 0。26 段内嵌内容按所属文件登记。逐类计数与时间见基线。上述数字仅为这个提交的观测值，后续新增的专项与文件须独立复测。

| 类别和规则 | 位置 | 数量 | 处理范围与风险 |
| --- | --- | ---: | --- |
| SVG · `text.final-newline` | `docs/assets/banner.en.svg`、`docs/assets/banner.zh.svg` 第 21 行 | 2 | 可单列双语头图清理，限补文件末尾 LF。比对 XML、坐标、文本与 ID，保留视觉复核 |
| HTML · `fixture.overflow` | `skill/annotation-everything/evals/verify-structure-and-visual/files/materials/report-draft.html` 第 25 行 | 1 | 有意例外。保留在 1280px 画布上溢出的 1600px 块。修掉会破坏判分用例 |

按 `schema`、`commit`、`input_sha256`、`tools` 先确认可比性。按 `issues[].fingerprint` 逐项保留出现次数，定位依据含相对路径、类别、用途、规则及版本、片段和行内容摘要。行号单独定位，移行仍能识别。工具版本、规则或范围变化要单列复核。缺基线、缺证或不可比时保留待验。不要用本轮清单自动覆盖基线，也不要将新增和消除按总数抵销。

## 基线后的复核

- [#292](https://github.com/hezhongtang/annotation-everything/pull/292) 只给两份 SVG 头图各补一个 LF。保留首次基线，注销两条旧指纹。受控非空 SVG 缺少末尾 LF 会阻断正式门禁。
- [#291](https://github.com/hezhongtang/annotation-everything/pull/291) 修复中英文审阅机制说明中的四处失效链接。链接检查仍在试行，需复核不同 Markdown 渲染器对标题的处理，不能从这四个修复推断所有标题均可自动判定。

规则比对、清理批次和开发交接见[安全修复与文本规则升级](text-policy.md)。

# 桌面应用真机验收做法

本文规定「让 AE 或验收脚本操作本机桌面应用（如 Microsoft PowerPoint、Word）」时怎么做真机验收，并说明仓库内 PowerPoint 验收脚本 `tools/verify_pptx_powerpoint.py` 的用法。起因是 #260 真机验收暴露了五类问题（#282 整理）：查询挂很久才发现、先删文件再关文稿留下幽灵副本、把单一状态下的观察写成通用规则、验收脚本自身判定出错、验收脚本放在仓库外不可重跑。

PowerPoint 导出的具体协议以 [ADR 0011](../adr/0011-pptx-images-from-powerpoint-only-after-explicit-opt-in.md) 和 [`pptx_powerpoint.py`](../../skill/annotation-everything/scripts/pptx_powerpoint.py) 为准，本文不重复抄写协议细节。真机验收脚本只用合成稿件，只作手动工具运行，不进入 `verify.py` 的自动验证组，也不进入 CI。

## 1. 超时与总期限

- **每次调用都在 Python 侧设超时。** 每次发给外部应用的调用（`osascript` 等子进程）都必须由 Python 侧限时（如 `subprocess` 的 `timeout` 或 `Popen.communicate(timeout=...)`）。不能只依赖 Apple event 的默认超时（#260 曾遇到默认 2 分钟超时未触发、挂约 10 分钟的情况），也不能只靠 AppleScript 的 `with timeout of ... seconds`：后者只管 Apple event 应答，管不住脚本里的 `delay` 等本地等待，也管不住 `osascript` 进程自身卡住。
- **子进程超时要可靠终止，不留挂死子进程。** 用 `Popen(..., start_new_session=True)` 启动子进程；`communicate(timeout=...)` 超时后，优先 `os.killpg(proc.pid, signal.SIGKILL)` 杀掉整个进程组（无 `killpg` 的平台回退 `proc.kill()`），再 `proc.communicate()` 回收并关闭管道，确保既不遗留孤儿进程也不留僵尸进程。AppleScript 的 `with timeout of ... seconds` 只作为双保险（秒数向上取整且至少为 1；Python 超时小于 1 秒时由 Python 侧精确判定，不必再套整数秒的 `with timeout`）。
- **整次验收设总期限。** 除单次调用上限外，再给整次验收设总期限 `deadline`：每次主流程调用取「单次调用上限」与「总期限剩余时间」的较小者，本地等待步骤也要切片检查 `deadline`。
- **超时后报告卡在哪一步并执行清理。** 超时或整次期限触发后，立即中止后续业务步骤，明确报告发生超时的步骤名与超时标记（以及是单次上限还是总期限触发），随后进入清理。清理使用自己独立的、有界的宽限预算（单次超时不被主流程故意调小的故障注入参数拖死，并限制最大尝试次数与总宽限），保证超时后既不无限挂住，也能完成关闭与核验。

## 2. 先关对象再删文件

- **顺序不能反。** 必须先关闭本脚本打开的外部文稿/对象并确认它已不在应用的文稿列表里，再删除它的临时目录与文件。反过来先删目录会让 PowerPoint 留下一份文件已不存在的临时副本（使用者在 PowerPoint 里看到一份空白文稿，即「幽灵副本」）。
- **只关闭本脚本自己打开的对象。** 用本脚本生成的唯一副本全路径做服务端精确匹配（`every presentation whose full name is ...`，同时比对 POSIX 路径与 HFS 路径两种形式），并在关闭后再次匹配确认。不用「当前活动文稿」或文稿序号定位，不用 `close every document`，绝不按名称前缀批量关闭或清空应用所有文稿——前缀只用于只读计数与辨认自己临时目录，关闭对象只认本次运行记录的那一个精确全路径。
- **中断或超时后确认关闭要考虑「晚一步打开完成」。** 如果 `osascript` 在打开或导出阶段被超时强杀或 Ctrl+C 打断，PowerPoint 可能仍在完成这次打开，第一次查不到不代表不会再出现。此时要连续两次（间隔约 0.5 秒）确认该副本不在文稿列表才算关闭；正常关闭流程确认一次已关闭即可。
- **关不掉时不删文件。** 若多次尝试后仍无法确认副本已关闭，保留其临时目录不删文件（宁可留下可重试关闭的目录，也不制造文件已消失的幽灵文稿），并把该项判定标为失败。
- **恢复应用的启动状态。** 如果应用在验收前未运行、由本脚本拉起，且关闭本脚本副本后已没有其他文稿，可尽力让它退出以恢复验收前状态（退出失败不改写已完成的关闭结论）；如果应用原本就在运行，绝不向它发 `quit`。

## 3. 最小化输出与隐私

- **输出白名单。** 默认 stdout/stderr 只包含：步骤名、`ok=True/False`、`timeout=True/False`、耗时秒数、整数计数、布尔值指标、判定名及其期望值/实际值（同样只有整数或布尔值）、固定错误类别码、最终总结布尔值。不读取也不写出使用者已打开文稿的名称或路径；连本脚本自己临时目录的绝对路径也不打印（出问题时用步骤名、计数与 `workdir_removed` 判定定位）。
- **统计只让服务端返回整数或布尔值。** 用只返回数字的表达式计数，不把文稿列表拉到 Python 再筛。真机 PowerPoint 16.118.1 上要注意一个实测细节：无匹配文稿时 `count (every presentation whose name begins with "ae-")` 返回的是 `missing value`（退出码仍为 0），不是 `0`；`count of presentations` 在空列表时返回 `0`。因此计数脚本要在 AppleScript 内处理 `missing value` 并保证返回纯整数，例如：

  ```applescript
  tell application id "com.microsoft.Powerpoint"
      set |aeDocs| to (every presentation whose name begins with "ae-")
      set |aeCount| to 0
      if |aeDocs| is not missing value then set |aeCount| to (count of |aeDocs|)
      return (|aeCount| as text)
  end tell
  ```

- **原始错误输出也可能泄密。** `osascript` 失败时的 stderr 常包含 PowerPoint 报错上下文里的文稿名或路径。脚本内部用它归类错误即可（如 `-1743` → `permission_denied`、`-9074` → `open_refused`、`-1712` → `apple_event_timeout`、其余非零退出 → `exit_<码>`），不要把原始 stderr、`CalledProcessError` 字符串或带路径的异常参数打到终端。

## 4. 状态相关的结论与边界状态验证

- **每条外部行为结论记录三要素。** 凡是要写进代码、测试或 ADR 的外部系统行为结论，必须连同「验证时的状态、原始写法、成立条件」一起记录，并标明系统版本与应用版本（例如用 `sw_vers -productVersion` 和 `Info.plist` 的 `CFBundleShortVersionString`）：

  | 要素 | 要写清什么 |
  | --- | --- |
  | 验证时的状态 | 系统与应用版本；应用原本是否在运行；文稿列表为空还是非空（只记计数）；目标文稿本身是否已打开；是否有对话框、授权弹窗或未保存修改 |
  | 原始写法 | 实际发给 `osascript` / 命令行的原样文本（含变量写法、`whose` 子句、块外/块内位置），不用凭记忆的改写转述代替 |
  | 成立条件 | 结论在什么状态与前提下成立、换到什么状态可能失效、未验证哪些边界 |

- **写入通用规则前先过边界状态。** 至少覆盖本操作适用的边界组合各验证一次，而不是只挑最容易的一种状态：

  | 边界维度 | 至少各验一次的状态 |
  | --- | --- |
  | 文稿列表 | 空（0 份文稿）与非空（已有其他文稿开着） |
  | 应用进程来源 | 由本脚本自己启动与原本就在运行 |
  | 目标文稿状态 | 目标未打开与目标（或其锁文件对应的原件）已打开 |
  | 会话干扰 | 无对话框与有授权提示/对话框（若业务允许触发） |

- **不把单一状态观察写成通用规则。** ADR 0011 已记录 #260 的真实教训，具体细节与已验证结论直接引用 ADR 0011 和 `pptx_powerpoint.py`：文稿列表非空时 `repeat with p in presentations` 一直等不到回复；`exists (first … whose …)` 只要已有文稿开着就恒为真；`tell` 块内裸变量名先按应用词典解析（`out`、`in` 是 PowerPoint 枚举会编译失败），变量名统一写 `|竖线|`；`full name` 在 PowerPoint 16 是 POSIX 路径，老版本可能是 HFS 路径；PowerPoint 导出 PDF 不含隐藏幻灯片。上述任何一条都不能靠「我在空列表时试过一次」外推到其他状态。

## 5. 验收脚本自身的反向校准

- **每条判定先校准再采信。** 正常路径全 `ok=True` 只说明没误报失败，不能排除「永远通过」的坏判定。采信前对每条判定分别做一次反向校准：故意破坏预期值或输入（例如篡改该条对应的实际指标、构造合成反例，或把该条期望值改成必不相等的值），要求：
  1. 对应的那一条判定报 `ok=False`；
  2. 其余判定不受影响，仍为 `ok=True`；
  3. 脚本整体返回非 0 退出码。
- **把采集与判定拆开。** 采集阶段只负责得到计数/布尔值指标 `metrics`；判定阶段用纯函数 `evaluate_checks(metrics, expectations)` 逐项比对 `actual` 与 `expected`（布尔与整数严格区分类型，避免 Python 里 `True == 1` 造成假相等），不掺杂清理或副作用。
- **故障注入只改期望、不动清理。** 内置 `--inject-fault <判定名>` 在全部步骤和清理完成之后，才把 `expectations` 中指定那一条的期望值改掉（布尔取反、整数 `+1`，保证在正常采集值下必失败），绝不影响关闭文稿、删除目录等清理动作。默认不带参数运行时绝不注入任何故障。

校准方法（在仓库根目录执行）：

```bash
# 查看全部判定名（不接触 PowerPoint）
python3 tools/verify_pptx_powerpoint.py --list-checks

# 单条校准：只有 pdf_valid 这一行 ok=False，退出码为 1，清理照常完成
python3 tools/verify_pptx_powerpoint.py --inject-fault pdf_valid

# 全量一键校准：每条判定各跑一次真实验收并单独注入一次；每次都应只有对应那行 ok=False、退出码非 0
for name in $(python3 tools/verify_pptx_powerpoint.py --list-checks); do
    echo "=== calibrate: $name ==="
    python3 tools/verify_pptx_powerpoint.py --inject-fault "$name"
    echo "rc=$?"
done

# 校准后跑一次无注入的正常验收，确认恢复全 ok=True、退出码 0
python3 tools/verify_pptx_powerpoint.py
```

`evaluate_checks` 的纯函数反例校准也由单元测试覆盖（见 `tests/test_pptx_powerpoint.py`），不依赖本机 PowerPoint。

## PowerPoint 验收脚本：运行方法与参数

脚本位置：`tools/verify_pptx_powerpoint.py`（纯 Python 标准库，兼容 Python 3.9）。脚本头部 docstring 与 `--help` 同样写有运行说明。

### 前置条件

- 运行平台为 macOS，且已安装 Microsoft PowerPoint（默认查找 `/Applications/Microsoft PowerPoint.app` 与 `$HOME/Applications/Microsoft PowerPoint.app`，也可用 `--app` 指定）。
- 运行命令的终端/应用已获得对 Microsoft PowerPoint 的「自动化」系统权限（首次运行 macOS 会弹授权请求；未授权时 AppleScript 返回 `-1743`，脚本归类为 `permission_denied` 并报失败）。
- PowerPoint 当前没有挡住文稿打开的模态对话框（有对话框时 PowerPoint 可能以 `-9074` 拒绝打开，脚本归类为 `open_refused`、清理并返回非 0）。
- 脚本只用仓库自带 `skill/annotation-everything/scripts/pptx_build.py` 现场生成两页合成 PPTX（纯文本标题与要点，无真实材料、无媒体外链），写到 PowerPoint 沙箱容器 `tmp` 下新建的 `ae-accept-<pid>-<随机>` 目录中（`$HOME/Library/Containers/com.microsoft.Powerpoint/Data/tmp`，以 `$HOME` 表示使用者主目录），文件名 `ae-<随机>.pptx`。原稿就是本次生成的合成稿，不读取、复制或改动使用者的任何文件。

### 执行流程与参数

主流程步骤依次为 `precheck`（本地环境/容器/`ae-` 目录基线计数）→ `state_before`（运行状态与整数计数）→ `prepare_copy`（生成合成稿）→ `open_copy`（按全路径打开并确认出现）→ `export_pdf`（另存 PDF，不在本步关闭）→ `verify_pdf`（校验存在、非空且以 `%PDF-` 开头）；随后无论成功、超时还是异常都执行清理步骤 `close_copy` → `remove_workdir` → `quit_idle` → `state_after`。每一步单独计时并输出一行 `step <步骤名> ok=<bool> timeout=<bool> seconds=<秒>`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--osascript <path>` | `osascript` | 外部 `osascript` 命令路径；单元测试传入假工具，真机用系统默认 |
| `--app <path>` | 自动查找 | 指定 `Microsoft PowerPoint.app` 路径（测试指向合成 app 包） |
| `--max-call-seconds <float>` | `60` | 主流程单次外部调用 Python 侧超时上限（秒） |
| `--timeout-scale <float>` | `1.0` | 主流程单次调用超时缩放系数；只作用于主流程，不缩小清理超时 |
| `--total-seconds <float>` | `180` | 主流程总期限（秒）；主流程剩余预算小于单次上限时按剩余预算限时 |
| `--cleanup-call-seconds <float>` | `max(5, min(20, 主流程单次超时))` | 清理阶段单次关闭/查询超时（秒）；显式调小也不建议低于 5，保证 PowerPoint 来得及关副本 |
| `--hang-step <step>` | 无 | 让指定主流程步骤额外等待 `--hang-seconds`（在 AppleScript 里插入 `delay` 或本地切片等待），仅限主流程步骤，不能指向清理步骤 |
| `--hang-seconds <float>` | `60` | `--hang-step` 的挂住时长（秒） |
| `--step-delay <step>=<seconds>` | 无，可重复 | 给指定主流程步骤追加等待秒数，例如 `--step-delay export_pdf=5` |
| `--inject-fault <name>` | 无，可重复 | 只改变原本通过的判定的期望值。重复指定同一项仅注入一次，不影响清理 |
| `--list-checks` | 关 | 只打印全部判定名并返回 0，不检查平台、不接触 PowerPoint |

超时与清理耗时上限：

- 正常步骤超时在设定的 `--max-call-seconds`（或总期限剩余预算）处由 Python 强杀整个 `osascript` 进程组。
- 超时后跳过剩余主流程步骤直接进入清理。清理单次超时默认为 `max(5, min(20, 主流程单次超时))`，最多尝试关闭 `4` 次、每次间隔最多 `0.5` 秒，另有查询运行状态、退出空闲应用与末尾计数的有限超时，因此清理宽限是有界的。主流程的总期限也约束第一次文稿计数。超时或 Ctrl+C 时先终止并回收子进程，再执行关闭。若关闭查询失败或返回未知状态，脚本会重试，仍无法确认时保留副本。清理期间屏蔽 SIGINT，避免第二次 Ctrl+C 打断「先关后删」。

### 非 macOS 跳过行为与退出码

- 非 macOS（`sys.platform != "darwin"`）在解析命令行后、建目录或 PowerPoint 调用之前，输出一行 `skip platform=<平台> ok=True reason=non_macos` 并返回退出码 `0`（`--list-checks` 同样可在任意平台只读执行）。
- 退出码 `0`：全部判定 `ok=True` 且主流程无超时/中断；非 macOS 跳过同样返回 `0`。
- 退出码 `1`：前置条件不满足、业务步骤非超时失败、任一判定 `ok=False`（含故障注入）、或 Ctrl+C 中断（完成清理后）。
- 退出码 `2`：主流程或清理调用超时（含 Apple event 超时 `-1712`）或总期限超时，summary 行带 `timeout=True` 与 `timeout_step=<步骤名>`。

### 输出、清理与隐私保证

- 默认输出只有 `step ...`、`metric ...`（整数或布尔值）、`check ... expected=<整数或布尔> actual=<整数或布尔> ok=<bool>` 和 `summary ok=...` 行。未能取得的结束状态以 `-1` 表示，对应检查失败。不打印任何文稿名称或文件路径，也不打印 `osascript` 原始 stderr。
- 只按本脚本生成的副本全路径（POSIX/HFS）匹配并关闭该副本，绝不用 `close every document`、活动文稿、序号或按 `ae-` 前缀批量关闭；绝不动使用者原本打开的文稿或原本就运行的 PowerPoint。
- 先确认副本关闭（超时/中断后需连续两次确认不在文稿列表），再 `shutil.rmtree` 本脚本创建的临时目录；确认不了关闭就保留目录并报失败，绝不制造幽灵副本。若 PowerPoint 由本脚本启动且副本已关、无其他文稿，则让它退出并核对运行状态回到基线。

## 结果如何记入 PR

PowerPoint 升级或导出协议改动后应重跑本脚本。真机验收结果写进对应 PR 正文（脱敏后只含计数、布尔值与版本号）：

1. **环境与基线**：macOS 版本（`sw_vers -productVersion`）、PowerPoint 版本；运行前 PowerPoint 是否在运行、总文稿计数、`ae-` 文稿计数、沙箱 `tmp` 下 `ae-` 目录计数（基线应为 0；若因历史残留非 0，先核实并只清理确认的 `ae-` 残留后再测）。若运行前已有使用者文稿打开（总文稿计数 > 0），同时说明本次覆盖了「非空文稿列表」边界；若总文稿计数为 0，则说明覆盖了「空文稿列表、非空应用进程」边界（文档列表为空的边界）。
2. **正常完整运行**：完整命令（`python3 tools/verify_pptx_powerpoint.py`）、stdout 全文（确认只有步骤名、计数、布尔值与耗时）、退出码（应为 0）、实际耗时，以及运行后独立只读命令的输出（见下）。
3. **人为挂住自终止**：命令（例如 `python3 tools/verify_pptx_powerpoint.py --hang-step export_pdf --max-call-seconds 2.0 --hang-seconds 30`，先确认 `open_copy` 已成功。若打开步骤先超时，按实测应答时间调高单次上限，保持上限短于挂起时间）、stdout（应看到 `step export_pdf ... timeout=True` 与 `timeout_step=export_pdf`）、非 0 退出码、预期耗时上限与实际耗时、清理项判定（`own_copy_closed`、`workdir_removed`、`ae_open_docs_restored` 等应为 `ok=True`），以及独立计数命令确认 `ae-` 文稿数与 `ae-` 目录数回到基线、总文稿计数不变。
4. **反向校准实测**：对 `--list-checks` 的每条判定用 `--inject-fault <name>` 在真机上各跑一次（或贴出循环汇总与代表性完整输出），证明每次只有对应那条 `check ... ok=False`、其余 `ok=True`、退出码非 0；随后再跑一次无注入正常验收确认恢复全 `ok=True`、退出码 0、无残留。
5. **不进入自动验证的证据**：`python3 verify.py plan --group all --phase pr --json` 的实际验证组、`fallback` 回退类型，以及验证组与浏览器场景列表均不含 `tools/verify_pptx_powerpoint.py` 的核对结果。

运行前后分别执行下列独立只读核验。四列依次表示 PowerPoint 运行状态（1 或 0）、文稿总数、`ae-` 文稿数、`ae-` 临时目录数。超时、权限受阻或无法读取时只报告核验失败，不能记为零。

```bash
python3 - <<'PY'
import pathlib, subprocess
script = '''
if not (running of application id "com.microsoft.Powerpoint") then return "0 0 0"
tell application id "com.microsoft.Powerpoint"
    set |aeDocs| to (every presentation whose name begins with "ae-")
    set |aeCount| to 0
    if |aeDocs| is not missing value then set |aeCount| to (count of |aeDocs|)
    return "1 " & ((count of presentations) as text) & " " & (|aeCount| as text)
end tell
'''
try:
    result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, timeout=8, check=True)
    running, total, samples = map(int, result.stdout.split())
    tmp = pathlib.Path.home() / "Library/Containers/com.microsoft.Powerpoint/Data/tmp"
    dirs = sum(1 for p in tmp.iterdir() if p.name.startswith("ae-") and p.is_dir())
except (OSError, ValueError, subprocess.SubprocessError):
    raise SystemExit("check_failed=True") from None
print(running, total, samples, dirs)
PY
```

文档与 PR 示例里统一用 `$HOME`、`<临时目录>`、`<副本路径>` 等占位写法，不写真实使用者主目录路径（如 `$HOME` 展开后的绝对路径）或真实文稿名。

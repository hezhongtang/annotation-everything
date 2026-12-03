# 接收方绑定与交接

[English](receiver-binding.en.md)

首次配置接收批注、换 harness 或换会话时读取本页。「已连接本地服务」只表示批注可以保存；页面另列接收方的 harness、会话短标识与状态。悬停可核对完整会话标识，提交窗口会再次列出接收方。`--by` 只是处理署名，不能证明会话身份。

## 配置接收会话

先执行 `wakeup.py status 审阅目录`（POSIX 用 `python3 "$S/wakeup.py"`，Windows PowerShell 用 `python "$S\wakeup.py"`）。已有绑定时核对它是否属于当前会话；不得把另一会话的标识读出来当成自己的身份。

- **已验证平台的桌面事件接收**：仅在宿主支持且已验证本机事件 IPC 时（macOS Codex 桌面；Windows 首期未提供/未验证，会报 `desktop-ipc-unavailable`），按[Agent 机制](agent-mechanisms.zh-CN.md#事件接入流程仅在已验证平台可用)执行 `wakeup.py bind`，使用当前 `CODEX_THREAD_ID` 或已确认的当前聊天标识。沿用事件投递和实际接手确认，不另开认领型 `wait`。
- **等待或主动领取**：使用当前 harness 的稳定会话标识（如环境变量提供，否则生成一次随机标识并在本会话后续操作中保持一致；新会话使用新标识）。不要用服务 PID、`--by` 或临时等待进程冒充会话。

```bash
# POSIX (bash / zsh)
python3 "$S/wakeup.py" bind 审阅目录 --adapter wait --harness "<HARNESS>" --session CURRENT_SESSION_ID
python3 "$S/serve.py" 审阅目录
python3 "$S/notes.py" ensure-wait 审阅目录 --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

```powershell
# Windows PowerShell
python "$S\wakeup.py" bind 审阅目录 --adapter wait --harness "<HARNESS>" --session CURRENT_SESSION_ID
python "$S\serve.py" 审阅目录
python "$S\notes.py" ensure-wait 审阅目录 --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

每次开始或继续审阅服务（运行 `serve.py`，包括续接已在运行的服务）后，Agent 在绑定会话里立即运行 `ensure-wait`，不等用户提醒；每处理完一批或一轮并收尾后再运行一次。宿主支持后台完成通知时把它作为后台任务运行。它会在已有存活等待进程时立即返回，否则自己成为认领型 `wait`（带 `--events analysis`），规则见下文[监听恢复](#监听恢复)。

若当前宿主无法在回合外保持后台进程或没有后台完成通知，改由用户在持久终端启动 `serve.py` 并说明保持会话/返回聊天触发 `notes.py claim` 或限时 `ensure-wait --timeout 30`；不承诺任意空闲或已关闭聊天的自动唤醒。

`claim`、`resolve`、`reopen`、`review` 和 `done` 也接受 `--harness` / `--session`，可以用当前进程环境的 `AE_HARNESS` / `AE_SESSION_ID` 代替。显式参数优先；两者均未提供时只使用已知的 `CODEX_THREAD_ID` 识别 Codex 会话。身份缺失或与绑定不符时退出码为 2，不领取或写回批次。子代理的处理按原协议由接收会话协调；单独会话接手复核时须先完成初改，再显式交接。

配置完或更改绑定后，重启这份审阅的服务并刷新页面，核对 harness 和会话。旧服务未重启、提交窗口显示的绑定过期时，提交会被拒绝；批注保留，核对后重新提交，不自动交给新会话。已有未绑定审阅继续保留保存、导出和旧版命令的兼容行为，页面明确显示「未绑定接收方」；配置绑定后才有会话领取保护。

## 状态与交接

- **等待中**：绑定会话有仍在运行的认领型等待者；只读 `--no-claim` 不表示能接收。停止等待后显示「未等待」，绑定保留。
- **处理中**：本审阅有已领取的初改或复核批次。这是批次状态，不能单独证明聊天仍在线。
- **事件接收已绑定**：已配置 Codex 桌面事件接收；另行显示连接、投递、桌面接受与聊天实际接手，不把无等待进程当成离线。
- **接收方未知／绑定异常／服务断开**：不能确认当前接收方；按提示升级、核对绑定或恢复本服务，不猜测另一个 harness。

用户明确决定换接收方后，用同一 `bind` 命令加 `--replace`；切到 Codex 桌面时仍按事件接收流程绑定目标聊天。解绑用 `wakeup.py unbind 审阅目录`。初改中或复核中的批次先完成并 `done`，否则交接和解绑都会被拒绝。尚未领取的批次保留；旧等待者发现绑定变化后退出，不自动抢回。最后重启这份审阅的服务并刷新页面。

## 监听恢复

监听由绑定会话的 Agent 自己恢复：每次开始或继续审阅服务后，在绑定会话里运行下面的命令（上文「配置接收会话」的固定步骤）。服务端不拉起 `wait`：服务进程拉起的等待唤不醒会话，还会把之后的提交认领进无人读取的输出。`serve.py` 同时在 stderr 报告绑定会话有没有存活的等待进程（按绑定自身分类，不看服务进程环境），报告里的命令带上绑定身份，照原样即可运行：

```bash
python3 "$S/notes.py" ensure-wait 审阅目录 --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

`ensure-wait` 已有存活的等待进程时立即返回；否则由本进程接替，成为带 `--events analysis` 的认领型 `wait`，领取到的批次或分析轮次输出给调用它的会话。`--timeout`、`--interval`、`--by`、`--stage` 与 `wait` 相同。在支持后台通知的宿主里把它作为后台任务运行即可获得唤醒；宿主不支持时按上文改用持久终端、`claim` 或限时 `ensure-wait --timeout 30`。

绑定会话已经结束、换成新会话时，新会话的标识与绑定不同，`ensure-wait` 返回 2（`binding-mismatch`），不会接管。由用户明确决定换接收方后，按上文用 `bind --replace` 改绑并重启服务，再运行 `ensure-wait`。

存活的证据：绑定会话的认领型 `wait` 在整个运行期间持有这份绑定的监听锁（审阅目录里的 `.annotation-listener.<绑定>.lock`），进程退出（包括被强杀）时由系统释放，被复用的 pid 拿不到它；另外，bindingId、harness 与会话标识都与绑定一致、`expiresAt` 未过期且进程仍在的等待标记也算。pid 文件、启动命令成功或服务在线都不算。

- **存活**：有新鲜标记，或监听锁被持有且没有过期标记（正在启动）。不重复拉起。
- **无响应**：监听锁仍被持有，但标记已过期（进程可能被挂起）。为免重复监听不接替，报告 pid；确认并结束该进程后再运行 `ensure-wait`。
- **过期**：标记已过期、pid 仍被占用，但没有进程持有监听锁（例如 pid 已被复用）。接替。
- **已退出**：只剩已退出进程的标记，`ensure-wait` 会清理这些标记。接替。
- **缺失**：没有标记。接替。
- 审阅已停止时不接替，只有显式启动或继续服务才恢复接收。
- 未绑定、绑定无效、调用方身份与绑定不一致时不接管，只报告原因。Codex 桌面事件接收不需要等待进程。
- 批次或分析轮次已领取、处理中时不抢占，也不接替。
- 同时运行多个 `ensure-wait` 时只有一个成为等待进程，其余报告存活并返回。
- 不接替时输出一行 JSON 结果，退出码：10 已有存活的等待进程，11 使用事件接收，2 未绑定、绑定无效或不匹配，4 已停止，5 处理中，6 无响应。接替后退出码与 `wait` 相同（0 已接收，3 超时）。0 只表示真的接收到了工作，后台任务立即返回 10 时不需要处理。
- 启动或续接时有待接收的批次或分析轮次，报告会一并说明；运行 `ensure-wait` 后先接收它们。有批次处理中时，报告提示处理完并收尾后再运行 `ensure-wait`。
- `serve.py status` 的 `listener` 字段给出 `state`、`listener`（存活判断）和 `batch`（`none` / `pending` / `in-progress`），与 `ensure-wait` 的判断顺序一致。
- 从总览首页启动的审阅服务不显示这条 stderr 报告。对照页和总览的接收方状态会在「未等待」后标出「等待进程已退出」「等待标记已过期」「等待进程无响应」；回到绑定会话继续审阅时，由 Agent 运行 `ensure-wait`。
- 真实宿主的后台通知接手依赖宿主，未在沙箱里验证。

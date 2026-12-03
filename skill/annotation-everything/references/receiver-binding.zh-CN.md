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
python3 "$S/notes.py" wait 审阅目录 --events analysis --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

```powershell
# Windows PowerShell
python "$S\wakeup.py" bind 审阅目录 --adapter wait --harness "<HARNESS>" --session CURRENT_SESSION_ID
python "$S\serve.py" 审阅目录
python "$S\notes.py" wait 审阅目录 --events analysis --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

若当前宿主无法在回合外保持后台进程或没有后台完成通知，改由用户在持久终端启动 `serve.py` 并说明保持会话/返回聊天触发 `notes.py claim` 或限时 `wait --timeout 30`；不承诺任意空闲或已关闭聊天的自动唤醒。

`claim`、`resolve`、`reopen`、`review` 和 `done` 也接受 `--harness` / `--session`，可以用当前进程环境的 `AE_HARNESS` / `AE_SESSION_ID` 代替。显式参数优先；两者均未提供时只使用已知的 `CODEX_THREAD_ID` 识别 Codex 会话。身份缺失或与绑定不符时退出码为 2，不领取或写回批次。子代理的处理按原协议由接收会话协调；单独会话接手复核时须先完成初改，再显式交接。

配置完或更改绑定后，重启这份审阅的服务并刷新页面，核对 harness 和会话。旧服务未重启、提交窗口显示的绑定过期时，提交会被拒绝；批注保留，核对后重新提交，不自动交给新会话。已有未绑定审阅继续保留保存、导出和旧版命令的兼容行为，页面明确显示「未绑定接收方」；配置绑定后才有会话领取保护。

## 状态与交接

- **等待中**：绑定会话有仍在运行的认领型等待者；只读 `--no-claim` 不表示能接收。停止等待后显示「未等待」，绑定保留。
- **处理中**：本审阅有已领取的初改或复核批次。这是批次状态，不能单独证明聊天仍在线。
- **事件接收已绑定**：已配置 Codex 桌面事件接收；另行显示连接、投递、桌面接受与聊天实际接手，不把无等待进程当成离线。
- **接收方未知／绑定异常／服务断开**：不能确认当前接收方；按提示升级、核对绑定或恢复本服务，不猜测另一个 harness。

用户明确决定换接收方后，用同一 `bind` 命令加 `--replace`；切到 Codex 桌面时仍按事件接收流程绑定目标聊天。解绑用 `wakeup.py unbind 审阅目录`。初改中或复核中的批次先完成并 `done`，否则交接和解绑都会被拒绝。尚未领取的批次保留；旧等待者发现绑定变化后退出，不自动抢回。最后重启这份审阅的服务并刷新页面。

## 监听恢复

开始或继续审阅服务时，`serve.py` 只报告绑定会话是否有存活的 `notes.py wait`（用绑定自身的身份，不看服务进程环境），不在后台拉起监听，因为后台监听会把之后的提交认领进无人读取的日志。恢复请在绑定会话里运行 `notes.py ensure-wait 审阅目录`。存活的证据只有一条：等待标记的 bindingId、harness 与会话标识都与绑定一致，`expiresAt` 未过期，且进程仍在。pid 文件、启动命令成功或服务在线都不算。状态分为存活、过期（标记过期但进程还在）、已退出（进程已不在，标记会被清理）和缺失。

- 缺失、过期或已退出时恢复监听；已存活不重复拉起。
- 审阅已停止时不恢复，只有显式启动或继续服务才恢复。
- 未绑定、绑定无效、调用方身份与绑定不一致时不接管，只报告原因。Codex 桌面事件接收不需要等待进程。
- 批次或分析轮次已领取、处理中时不抢占，也不恢复。
- `ensure-wait` 默认由本进程成为监听者（前台运行 `wait`，领取到的内容输出给调用它的会话；在支持后台通知的宿主里把它作为后台任务运行即可获得唤醒）。`--detach` 以分离进程恢复，输出写入审阅目录里的私有日志，宿主收不到通知，且有积压批次时返回 `backlog-pending` 而不吞掉批次。启动后一定要看到新的有效标记才报告 `restored`，否则报告 `launch-unverified`。
- 退出码：0 存活或已恢复，2 未绑定或不匹配，4 已停止，5 处理中，6 启动未确认或不受支持，7 有积压批次。
- 真实宿主的后台通知接手依赖宿主，未在沙箱里验证。

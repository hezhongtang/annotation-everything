# 浏览器场景注册与局部执行

浏览器端到端入口 `tests/e2e_browser.py` 按场景组织（issue #53）。场景的稳定 ID、
行为说明、fixture、隔离边界与旧参数别名登记在 `tests/e2e_scenarios.py` 的注册表里；
该模块只用标准库，`python3 -m unittest discover tests` 可以导入，playwright 仍只在
`tests/e2e_browser.py` 导入。清单、执行计划和结构化摘要都从这一份注册表生成，
不另维护副本。场景内的等待基于可观察状态（#54）：等待机制分类、固定等待保留
清单与前后性能样本见 `docs/verify/browser-waits.md`。

## 用法

```bash
uv run --no-project --with playwright python tests/e2e_browser.py --list              # 场景清单：ID、行为、fixture、隔离、是否全量必选
uv run --no-project --with playwright python tests/e2e_browser.py                     # 全量：全部注册场景按注册顺序执行
uv run --no-project --with playwright python tests/e2e_browser.py --only skill-i18n   # 只跑目标场景（可逗号分隔多个，去重）
uv run --no-project --with playwright python tests/e2e_browser.py --skills-only       # 旧参数保留为别名
```

- 无参数 = 现有完整验收，场景集合与顺序见 `--list`。
- `--only` 在启动浏览器之前完成解析；多选去重并按注册顺序执行。
- 未知、空和互相冲突的选择（`--only` 与旧参数混用、多个旧参数并用、`--list` 带选择）
  在执行任何产品操作前报错，退出码 2，并给出恢复指引。
- 运行输出先打印执行计划，再逐场景打印横幅与检查；结尾保留「N/M 通过」人类摘要，
  其后追加一行 `AE-SCENARIOS: <JSON>` 场景执行清单（稳定场景 ID、起止时间、实际检查
  数量、结果），`verify.py run --group browser` 把它写进记录的 `groups[].scenarios`
  （见 `docs/verify/record-contract.md`）。
- 中断（Ctrl-C）时正在执行的场景记为 `interrupted`，其后场景记为 `not_run`，退出码 130。
  通过 `verify.py` 取消时也保留已完成检查、场景明细与原始日志；清理期间的再次中断不打断回收。
  没有收到中断信号的浏览器异常按错误记录；空检查与未完整执行的计划都不能作为通过结果。

## 旧行为到新场景的对照

改造前 `main()` 无参数时的执行顺序与新场景一一对应（顺序不变）：

| 改造前的段落（tests/e2e_browser.py） | 新场景 ID | 旧局部参数 |
| --- | --- | --- |
| `console_layout_checks`（#118 抽屉开合与刷新记忆、双语标题栏、窄屏） | `console-layout` | — |
| `focus_mode_checks`（#118 全屏批注、#246 演示指针、快捷键、分层 Esc 与 CSS 退路） | `focus-mode` | — |
| `inline_handoff_checks`（#244 批注栏「添加并交给 Agent 改稿」：单条直交、跨页合并、只添加、全屏内反馈与失败重试） | `inline-handoff` | — |
| `installed_delivery_checks`（#36 三种语言组合的安装副本流程） | `installed-delivery` | `--delivery-only` |
| `locale_live_controls_checks`（同页切语言只改系统标签） | `locale-live-controls` | — |
| `skill_search_checks`（技能输入栏搜索与选择） | `skill-search` | `--skills-only` |
| `skill_recommendation_checks`（技能推荐） | `skill-recommendations` | `--skills-only` |
| `skill_i18n_checks`（技能与常驻技能的中英界面） | `skill-i18n` | `--skills-only` |
| `full_check_checks`（#32/#36 全量勾稽提交） | `full-check` | `--full-check-only` |
| `locale_checks`（语言最小闭环 + 编辑操作双语） | `locale-loop` | — |
| `english_script_checks`（#34 英文讲稿） | `english-script` | — |
| `handoff_i18n_checks`（#32 提交 / 复核 / 处理记录双语） | `handoff-i18n` | `--handoff-only` |
| `current_task_controls_checks`（#81 新增：详情开关、保存失败拦截、停止服务与重启恢复） | `current-task-controls` | — |
| `receiver_binding_checks`（#84 接收方身份、状态、旧服务与断线） | `receiver-binding` | — |
| `export_import_checks`（#35 双语导出与跨语言导入） | `export-import` | — |
| main() 内联段 1（file:// 退回模式） | `file-mode` | — |
| main() 内联段 2（报告样式保真） | `css-fidelity` | — |
| `review_overview_checks`（#100 审阅总览：分组、详情、返回与双语） | `review-overview` | — |
| `review_overview_stop_checks`（#144 总览单项停止、保存保护和实际退出确认） | `review-overview-stop` | — |
| `review_overview_stop_scope_checks`（#145 总览按范围批量停止、固定目标、部分完成和失败重试） | `review-overview-stop-scope` | — |
| `review_stop_after_restart_checks`（#252 换浏览器停止：A 正常停止并退出后同一地址重启，独立浏览器存储 B 停止；重启后未打开页面时命令行停止；回执之后排进的改动仍受保护；失联登记的提示说明数量与原因） | `review-stop-after-restart` | — |
| `overview_home_checks`（#160 总览首页：零运行审阅直接打开、默认与 `--under` 范围、按组排序、无返回与顶栏停止、视图内双语、失效清理命令、新标签页打开对照页、接收提示与可复制等待命令、桌面事件绑定展示、过滤后的批量停止与全部回收） | `overview-home` | — |
| `vault_overview_checks`（#236 总览保险箱：上锁与解锁、错误口令冷却、隐私徽章与工作区筛选、未能上锁的逐份原因、对照页不提供控件） | `vault-overview` | — |
| `vault_private_review_checks`（#235 隐私审阅对照页：浏览器存储为空、固定标题、关页提醒、断线批注只在内存排队、`file://` 只显示提示） | `vault-private-review` | — |
| `vault_move_checks`（#238 总览首页移进、移出保险箱：卷外原件与站点数据提示、目标目录核对、两次确认与取消、上锁后清空对话框） | `vault-move` | — |
| `docx_review_checks`（#135：DOCX 原分页、限制清单、点 / 框与只读提示；#136：段落定位、文本反查、保存重试、同文异段导入、旧服务阻断；#137：可回写提示及选区不可读时的只读结构提示） | `docx-review` | — |
| `pptx_review_checks`（PPT 画面来源和幻灯片定位、元素与区域标注、画面拖选与取消、同文单元格定位、双击、全屏与「元素文本」回退） | `pptx-review` | — |
| `video_review_checks`（#198：从工程或 MP4 进入，逐帧框选、音段对照、选择性领取、删镜剪口、人工重定位与同一批注三版返工） | `video-review` | — |
| main() 内联段 3–8（服务模式全流程、断线补传、写入失败、服务卡死、同一端口换审阅、恶意网页与导入） | `server-mode` | — |
| `poll_repaint_checks`（#93 新增：轮询数据不变时不重画，其他触发点照旧立即更新） | `poll-repaint` | — |

对照说明：

- 段 3–8 在改造前就是同一次服务会话上的连续阶段（共享页面、审阅目录与批次状态），
  按用户行为拆成一个 `server-mode` 场景；拆成多个场景需要复刻会话状态而不增加行为
  覆盖，属于按函数长度机械切分。
- `server-mode` 原来消费段 1 写下的 `export.md`；现在改为场景自己的准备步骤——
  用真实 CLI（`notes.py resolve` 标已处理后 `notes.py export --all`）从独立合成审阅
  导出同一格式的 Markdown，不再依赖其他场景留下的数据。
- 旧局部参数的行为修正：改造前所有旧参数都会先执行 `installed-delivery` 与
  `locale-live-controls` 再判断参数；现在别名只执行原定目标场景，目标行为本身不变。
- #53 改造保留原有检查；后续新增的 `current-task-controls` 在全量模式中执行，也可通过 `--only current-task-controls` 单独运行。不能用通过数下降证明性能。
- `overview-home`（#160）随总览首页功能加入：临时台账（入口的临时 `AE_HOME`）加七份合成审阅（运行中、两份已停、归档、失效、桌面事件绑定与 `--under` 范围外），首页由 `serve.py overview` 真实子进程提供，默认与 `--under` 各启一次；场景结束回收首页与全部审阅服务（含代启动的）。该场景可在总览首页工单的验证交付里单独运行（`--only overview-home`），等待全部基于可观察状态。
- `vault-overview`（#236）、`vault-private-review`（#235）和 `vault-move`（#238）共用 `VaultSandbox`：独立临时 `AE_HOME` 加 `AE_VAULT_BACKEND=fake`，不挂载真实加密卷，也不改全局 `AE_HOME`。场景结束时回收全部服务并上锁。真实 `hdiutil` 后端由 `tests/test_vault_cli.py` 和 `tests/test_vault_move.py` 在 macOS 本机覆盖（`AE_TEST_REAL_VAULT=1`，CI 跳过）。`vault-overview` 设置 `AE_VAULT_ARTIFACTS` 时另存 README 用的 `vault.zh.png` 与 `vault.en.png`。

## 视频场景的媒体与证据

区间停帧超时时，先看 `browser.log` 的 `media` 快照。按 `videoPlayer`、`videoCompareBefore` 和 `videoCompareAfter` 核对播放位置、时长、暂停和定位状态、是否播完、就绪状态、错误码及页面帧号。快照不记录媒体地址。帧号取自界面，实际解码画面仍以绿色角标的像素断言为准。

可用 `python3 verify.py run unit-related tests.test_video_page.VideoPagePureTests.test_interval_survives_queued_start_event tests.test_video_page.VideoPlaybackTests.test_late_start_seek_does_not_drop_interval_or_relocate_past_179 --phase development` 回放起点事件延迟和上一次定位通知晚到的顺序。用例直接执行页面的播放器逻辑，媒体时钟和事件由合成数据控制。真实解码和带声播放由 PR review 的浏览器场景验证。

`video-review` 需要本机 Chrome 和带 H.264、AAC 编码器的 FFmpeg。它从 `fixtures/video/make_demos.py` 生成的原图与 PCM 现场编码 V1（180 帧）、V2 与 V3（各 192 帧）。项目直入的一份审阅演示歧义、确认复用、剪口和人工重定位。另一份从 MP4 开始，先写五条批注再关联工程，实际提交三条，收回 V2、通过字幕、退回音量，随后只将音量重交至 V3。场景还用能登记但浏览器无法解码的合成 V4 验证失败回报，确认上一有效版可播放，再由同一接收会话在原批次补交 V5。

只有 V1 时，场景先让媒体请求暂时返回 503，恢复请求后点击「重新加载成片」。对照已关闭时，即使两侧的媒体元数据到达也应保持暂停。主播放器与对照两侧分别播放区间并测试暂停后拖过终点。V1 和 V2 的第 179 帧各有一块独有的绿色角标。播放 `[120,179)` 后，浏览器同时核对实际像素、页面帧号、主播放器中新建的帧批注和对照页的重定位读数。其他断言覆盖字幕区域的解码像素、AAC 解码、原批注上的回执及人工决定。设置 `AE_DELIVERY_ARTIFACTS` 后，`video-review/video-mp4-review/` 下会保留字幕和音频对照截图、领取数据与最终批注历史。双引擎实际改源、使用各自引擎渲染及接收会话的交付记录见 [视频验收说明](../video-acceptance.zh-CN.md)。

## 新增场景的接入规则

1. 在 `tests/e2e_scenarios.py` 的 `SCENARIOS` 登记：稳定 ID（小写加连字符）、行为说明、
   fixture（声明的准备步骤，只承担本场景需要的状态）、隔离边界、是否全量必选、
   旧参数别名（如有）。场景准备必须走真实产品路径，不能用测试捷径代替被测行为。
2. 在 `tests/e2e_browser.py` 的 `SCENARIO_RUNNERS` 挂执行函数；入口启动时做两侧一致性
   检查（`--list` 也先过这道检查），缺任何一边都以退出码 2 失败并说明缺口，不会静默少跑。
3. 场景必须能单独运行：独立浏览器上下文、临时审阅目录或明确声明的隔离边界；
   可以共享浏览器进程等启动成本，不能共享会改变结果的批注、提交或断言状态。
   场景以 error 结束时，入口会立即停掉该场景遗留的服务器进程（`TestCleanup.stop_procs`），
   临时目录仍在进程退出时统一清理；服务器「用后即停」不因错误路径失效。
4. 更新 `tests/test_e2e_scenarios.py` 的 `FULL_ORDER`（全量顺序契约）与本文件的对照表。

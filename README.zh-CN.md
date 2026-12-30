<p align="center"><b>简体中文</b> · <a href="README.md">English</a></p>

# annotation-everything

## 安装：把这段交给 Agent

复制下面这段给 Agent，即可安装并体检。本工具正式支持 macOS 和 Linux，要求 Python 3.9 及以上。Windows 11 x64 原生运行时和 PowerShell 命令行已可用。正式支持 Windows 前，还需在真实桌面上完成 Edge/Chrome 浏览器端到端测试及宿主 Agent 接手验收。

```text
请从 https://github.com/hezhongtang/annotation-everything 安装 annotation-everything 技能。
在仓库运行 python3 ae.py install（Windows PowerShell 用 python ae.py install；无软链接权限时改用 --target <目标技能目录>），按当前 Agent 配置 --link；Claude Code 无需链接。
再运行 python3 ae.py doctor --json（Windows 用 python ae.py doctor --json），确认安装项通过，报告仍需处理的问题。
```

默认技能副本位于 `~/.claude/skills/annotation-everything`，链接让其他 Agent 使用同一副本。自定义目录与更新、修复、卸载见[安装与维护](#安装与维护)。

<p align="center"><img src="docs/assets/banner.zh.svg" alt="annotation-everything：批注改稿，分析问题，确认后交给 Agent" width="100%"></p>

<p align="center">
  <img alt="版本 0.12.1" src="https://img.shields.io/badge/%E7%89%88%E6%9C%AC-0.12.1-1f3a5f?style=flat-square">
  <img alt="Agent Skills 技能" src="https://img.shields.io/badge/Agent_Skills-%E6%8A%80%E8%83%BD-d97757?style=flat-square">
  <img alt="Python 仅标准库" src="https://img.shields.io/badge/Python-%E4%BB%85%E6%A0%87%E5%87%86%E5%BA%93-3776ab?style=flat-square&logo=python&logoColor=white">
  <img alt="只监听 127.0.0.1" src="https://img.shields.io/badge/%E5%8F%AA%E7%9B%91%E5%90%AC-127.0.0.1-2fa36b?style=flat-square">
  <img alt="不上报使用数据" src="https://img.shields.io/badge/%E4%BD%BF%E7%94%A8%E6%95%B0%E6%8D%AE-%E4%B8%8D%E4%B8%8A%E6%8A%A5-555?style=flat-square">
  <img alt="许可证 Apache-2.0" src="https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF%E8%AF%81-Apache--2.0-a0522d?style=flat-square">
</p>

README 随 `main` 分支更新；自动更新只安装正式版本标签。升级已有审阅时，应停止旧服务、重建对照页、重启服务并刷新浏览器。

<p align="center"><a href="#功能">批注与分析</a> · <a href="#快速开始">快速开始</a> · <a href="#使用参考">使用参考</a> · <a href="#安装与维护">安装与维护</a> · <a href="#工作原理">工作原理</a> · <a href="#开发">开发</a></p>

## 功能

**批注，把修改意见落到原文；分析，把疑问推进为有依据的结论。** 两种模式围绕同一份报告和讲稿工作，由 Agent 接收改稿批次或分析轮次。

### 批注：指出哪里改，报告与讲稿一起改

- **对着材料写意见**：报告与讲稿按页对照；选中文字即可引用、删除或改写，也能在报告上放点、框选区域。对应句子可提示两侧一起改。
- **交付前核对板块导航**。多事项审阅可以要求必须有板块，还可核对数量和名称。分组不符合要求时停止构建，保留上次的审阅页面。
- **Word 文档直接审阅**：`.docx` 不用先转 HTML，按 Word 保存的原分页和页面方向生成对照页；分页可信度与只能近似显示的结构在页面和命令行都标明；批注记录所在段落和文字位置，Word 重排后重建对照页，批注仍跟着原段落。支持的纯文字删除／替换可按批次或批注回写 `.docx`，先校验和备份，再原子替换；只读结构会说明限制。
- **桌面 Word 原页审阅**。在支持 WordApi 1.6 的 macOS Word 中连接新建或已有的 DOCX 审阅，Mac 16.115.2 已实测开发侧载，Windows 入口待真机验收。在原页选中文字交给 Agent，可填写附言。窗格只附上勾选的 Word 批注。发表和回复批注在 Word 的「审阅 → 批注」中操作。窗格按批次显示 Agent 说明与建议。勾选建议并预检全部所选项，再在原页写为修订。预检冲突时整组不写。写入中途发生冲突时停止余项，重连后逐项核对原生修订与保存状态。[Office 写回与恢复](docs/verify/office-writeback.md)。建议若与原有 Word 批注交叠，侧栏保留建议，Mac 实测原 Word 批注和回复都在。[从 skill 打开与重连](skill/annotation-everything/references/word-native.zh-CN.md) · [原型实测步骤](docs/word-taskpane-prototype.md) · [收件人验收矩阵](docs/word-recipient-acceptance.md)
- **PPT 演示文稿直接审阅**。每张幻灯片对应一页，保留原始尺寸、方向与顺序，页名优先取幻灯片标题。默认用 LibreOffice 与 Poppler 以 150 DPI 渲染。要按 PowerPoint 或 WPS 的排版审阅，可用 `--pptx-pdf` 指定导出的 PDF，此时只需 Poppler。只改 PPTX 后重建，横幅会提醒画面可能过期。macOS 上装有 Microsoft PowerPoint 时，还可在征得审阅人同意后用 `--pptx-renderer powerpoint` 由 AE 打开 PowerPoint 导出，重建时 PPTX 有变就自动重新导出，没变则复用。元素、定位与回写仍使用 PPTX。演讲者备注进入讲稿侧。在 macOS 或 Linux 上，构建时如果能用 Poppler GLib 和 `pdfinfo` 核对文字位置，可直接在幻灯片上拖选文字，全屏也能用。表格批注会记录行列，单元格仍只读。无法定位时会退出全屏并展开「元素文本」。幻灯片下方的「元素文本」默认折叠，全屏时隐藏。浏览器按审阅记住手动选择，隐私审阅仅保留到刷新前。点击标题展开，或点选带文字的元素直达对应文字。拖选文字后，批注保留元素身份、段落和字符偏移。点和区域使用归一化坐标，重建和重排后批注按幻灯片键跟随。图表、SmartArt、图片、组合内部和媒体等只读元素可选可批注。支持的修改经过整组预检，先存 0600 快照再原子替换。交付前仍需检查字体证据并逐页核对画面。[查看文本选择示例](docs/assets/pptx-text.zh.png)。
- **按帧和片段审阅视频**。可以直接批注本地 MP4，也可以从 Remotion 或 HyperFrames 工程开始。把选中的意见交给接收会话，改稿后从原批注对照前后画面、分别试听片段，再逐条通过或写明理由退回。也可勾选已核对的条目批量通过，通过后不可撤销。加载失败时，点击「重新加载成片」或从批注再次跳转即可重试。[视频操作与验收记录](docs/video-acceptance.zh-CN.md)。
- **按批次交给 Agent 改稿**。批注自动保存。绑定接收会话并提交后，凭当前审阅、绑定、批次和阶段的[接手回执](docs/verify/review-receipts.md)确认接手。Agent 按授权改稿并逐条记录处理结果。
- **按需要检查和复核**：可选择全量勾稽，检查数字、口径和前后表述；也可先初改再复核，或停在待复核，由审阅人决定是否定稿。
- **核对改稿与交付**。重建会检查页面键、讲稿、导航和资源，列出需要重新定位的批注和待核验范围。HTML 达标后可以先交，尚未逐页查看的 PPTX 标为待验草稿。

<p align="center"><img src="docs/assets/receiver.zh.png" alt="合成对照页，显示报告、讲稿、批注、接收会话和顶部停止审阅按钮" width="92%"><br><sub>在原文和位置上写清意见，按批次交给 Agent。图中材料均为合成样例。</sub></p>

### 分析：逐轮问清楚，再决定怎么改

- **从一条批注、一页材料或一个问题开始**：Agent 把焦点问题拆成可回答的条目，给出推荐答案；可选答案、写自由文本、先搁置，或要求查证。只回答一部分也能交出本轮。
- **看清结论从哪里来**：问题树、假设、查证事实与完整时间线一起保留。可改选答案、从检查点分出分析线、推翻假设或确认死局，保留原来的推理记录。
- **确认后才转成修改意见**：结论先形成批注草稿，经审阅人确认后进入批注列表，再显式提交给 Agent 改稿。分析本身不修改报告，外部查证须逐题允许。

<p align="center"><img src="docs/assets/analysis.zh.png" alt="合成分析页：焦点问题、问题树、待确认假设、本轮作答与检查点时间线" width="92%"><br><sub>分析与批注共用控制台布局；图中材料、批注和问答均为合成样例。</sub></p>

<details>
<summary><b>分析的详细规则、状态保护与兼容性</b></summary>

服务模式下，可从未处理批注、某一页或直接输入焦点问题发起分析。从批注发起时，源批注进入「搁住 · 分析中」，不随改稿提交；已交出但未领取时会从批次中移出，正在被 Agent 处理的批注不能发起分析。分析保存源批注原文，之后编辑或删除源批注不影响回看；从页或焦点问题发起时不创建占位批注。Agent 可以建议展开某条批注，由审阅人决定是否发起。

标题栏可切换「批注 / 分析」，分析地址为 `/#analysis`，刷新后保持。侧栏显示分析、问题树和搁置问题，主区域显示焦点问题和本轮条目，底部可查看时间线、假设、查证事实和搁置区。每题可用推荐答案、选项、自由文本、先搁置或需要查证作答，只答一部分也可「交给 Agent 分析」。外部查证须逐题明确允许，默认只查原始材料。Agent 提议新增、拆分、合并或作废问题，确认后才改变问题树；候选假设也由审阅人确认或不认同。

一份审阅可有多个分析，同一时刻只有一个进行中，切换时其余暂停。暂停分析中已交出的轮次照常排队，切回后可查看结果。改稿与分析分开排队、共用接收方，按交出先后一次处理一项。

决策由系统根据回答产生。将结论转成批注时，先查看草稿，确认后才进入批注列表，源批注标为已处理并指向分析；新批注仍需显式交给 Agent 改稿。源批注的「分析中」搁住也可手动解除。分析本身不改报告。

改选答案会保留原来的决策和断枝，改回时可恢复。转出的未处理批注若依据不再生效，会进入「搁住 · 结论已变」并移出未领取的改稿批次；依据恢复后回到未处理。也可请求 Agent 按新结论起草更新，确认后替换文本和依据并保留旧文；选择保留原文会停止跟踪，或直接删除该批注。已被领取的改稿批次不会中途抽走批注，已处理状态不会自动回退。

Agent 领取期间，这项分析可继续作答，重裁、更新批注和结论转出等状态操作会被保护。基线不符的写回会被拒收，系统作废旧轮并重新请求出题，带入仍有效的回答。改稿勾选全量勾稽时，Agent 另列分析相关的四类待确认：结论已变的批注、依据失效的已处理批注、报告与当前结论的矛盾、不同分析结论间的矛盾。

每轮写回自动记录检查点，也可封存当前状态或已有检查点；封存后快照不能修改。从任一检查点分出新线时，继承原问题、决策和假设的身份并切换过去，原线保留，切回可继续其最新状态。批注依据只按当前线判断。时间线可查看每轮完整原话与 Agent 写回、检查点内容和分叉；历史只读，不会重新提交。没有已交出或处理中的轮次时可以结案，结案会封存最后状态；重新打开后自动请求出题。

推翻假设时，若当前选择枝有决策直接依赖它，会先记录检查点、分出新线并撤下这些问题重问，保留原答案和原因；旧线标为建立在已推翻假设上。重选原答案时，未受影响的下游结论可恢复，受影响的旧决策需重新形成。假设不成立和查证事实跨线共享，假设确认按线保存。

Agent 可提议选项或整条线是死局，由审阅人在下一轮确认。确认后，各线都不能再选该选项、切入死局线或从其检查点分线；推翻其依赖假设后自动解除并标为待复核。页面会解释阻断理由和所依赖的假设。点击引用页卡片可在浮层里预览已内嵌的报告，每步操作也会说明带来的变化。



等待型绑定的 Agent 每次开始或继续审阅时运行 `notes.py ensure-wait`，同时接收改稿和分析轮次。手动运行 `notes.py wait` 时，需加 `--events analysis` 才接收分析轮次。Agent 用 `notes.py analysis --round N --json` 读上下文，用带基线版本的 `analysis-writeback` 写回。服务不支持分析时隐藏入口并提示升级；直接打开 HTML 的文件模式不提供分析。

JSON 与 Markdown 导出都不包含分析问答、事件和问题树，JSON 不是整份审阅的完整备份。旧版工具导入「搁住」或旧页面显示该状态时，会把它当作未处理；旧服务的快照仍只收 `open`。升级后应重启服务，重新生成并刷新对照页。详见[格式说明](skill/annotation-everything/references/formats.md#分析数据)。

</details>

### 隐私审阅：把敏感审阅锁进保险箱

<p align="center"><img src="docs/assets/vault.zh.png" alt="总览首页显示已解锁的保险箱，一份合成的隐私审阅带「隐私」标记，详情里可移出保险箱" width="92%"></p>

- **一处存放，整体上锁**。保险箱是 macOS 上的 AES-256 加密卷。上锁后，隐私审阅的材料、批注、审阅名和路径只以密文保存，审阅总览只显示「保险箱 · 已上锁」，不显示份数。
- **解锁后照常审阅**。审阅人在总览首页或终端输入口令，口令不经过 Agent。HTML、DOCX、PPTX 和本地 MP4 审阅可以照常批注、交给 Agent 改稿和做分析，改稿只改保险箱内的原件。
- **自动上锁**。没有批注写入、也没有 Agent 工作的状态持续 30 分钟后自动上锁，时长可调。上锁前先停止运行中的隐私审阅，未能完全停止时逐份说明原因。
- **移进与移出**。已停止的普通审阅可以移进保险箱，隐私审阅确认两次后可以移出。审阅标识、批注、批次和分析记录保持不变，移动失败时恢复原状。
- **明确的限制**。隐私审阅不支持 Word 原生审阅，也不支持关联源工程和引擎渲染。首版只支持 macOS。

解锁期间，接收会话可以读取明文，内容会发往模型服务商。忘记口令后，保险箱中的内容无法恢复。创建前请阅读[保险箱与隐私审阅说明](docs/vault-privacy.zh-CN.md)。

## 快速开始

**1. 用合成样例试用**

```bash
S=skill/annotation-everything/scripts
export AE_HOME=$(mktemp -d)   # 试用时把审阅台账放到临时目录，不影响本机真实的台账
python3 $S/build_viewer.py --report fixtures/sample/report.html --script fixtures/sample/script.md --out /tmp/ae-demo
python3 $S/serve.py /tmp/ae-demo
```

浏览器会自动打开对照页。写几条批注，点「交给 Agent 改稿」，然后在另一个终端运行：

```bash
python3 $S/notes.py wait /tmp/ae-demo
```

命令会输出刚才提交的批注，这就是 Agent 收到的内容。

想试英文材料，把 `--report` 换成 `fixtures/sample/report.en.html`，`--script` 换成 `fixtures/sample/script.en.md`，加 `--locale en` 即可体验英文界面；只换材料时界面语言不变，也可用英文界面审阅原来的中文材料。

<details>
<summary><b>Windows PowerShell 快速上手与本机工作目录边界（首期，待 Win11 桌面实测验收）</b></summary>

基础安装与 HTML/DOCX/PPTX 审阅使用普通用户权限即可，不要求管理员、开发者模式、符号链接或 WSL。在 PowerShell 中用双引号包裹带空格或中文的路径：

```powershell
$env:PYTHONUTF8 = "1"
$env:AE_HOME = "$env:TEMP\ae-demo-ledger"   # 试用时把审阅台账放到临时目录，不影响真实台账
$S = "skill\annotation-everything\scripts"
python "$S\build_viewer.py" --report "fixtures\sample\report.html" --script "fixtures\sample\script.md" --out "$env:TEMP\ae-demo"
python "$S\serve.py" "$env:TEMP\ae-demo"
```

- **同步盘与共享位置边界**：活动审阅目录必须位于本机固定磁盘（支持材料与审阅目录分处 `C:\`、`D:\` 等不同盘符）。不要直接在 OneDrive、SharePoint、iCloud、Dropbox、映射盘或 `\\server\share` UNC 路径内审阅；本工具不承诺自动识别所有第三方同步服务。请先复制到本机工作目录（例如 `Copy-Item "C:\Users\<用户>\OneDrive\材料\*" -Destination "D:\work\材料\" -Recurse`），完成审阅后再手工放回。
- **可选 PPTX 工具与字体检查**：自动探测 `PATH` 与 Windows 标准安装路径（`Program Files`、`LocalAppData\Programs`）下的 LibreOffice（`soffice`）和 Poppler（`pdftoppm` / `pdffonts`）；缺可选工具不阻断 HTML 或 DOCX 审阅。Windows 缺少 `fc-list` 时，`check_pptx_fonts.py` 回退读取 Windows 字体注册表枚举已装字体，PDF 字体嵌入核对仍依赖 `pdffonts`。
- **首期手动维护**：Windows 首期不自动原地更新（`update.py auto` 不阻断审阅）；升级前先停止运行中的审阅服务、等待者和总览首页，再从来源仓库手动运行 `python ae.py upgrade`（自定义目录加 `--target <目录>`）。
- **Windows CI** 已暂停。Windows 11 x64 桌面验收（`e2e_browser.py` 的 Edge/Chrome 流程与真实宿主 Agent 接手）需在真实 Win11 桌面完成。Windows 10、ARM64、Windows Server、WSL 安装路径、自动原地更新及任意空闲/已关闭聊天的自动唤醒均在首期支持范围外。

</details>

**2. 准备自己的材料**

- **报告**：一份 HTML 文件，每一页是一个 `<section class="page" data-page="N" data-key="唯一键">` 元素。
- **讲稿（可选）**：一份 Markdown 文件，中文用 `### 第 N 页｜标题` 分页，每页写明时长、讲法、过渡和可能被问到的问题；英文讲稿写 `### Page N｜Title` 加 `**Duration**` / `**Talking points**` / `**Transition**` / `**Likely questions**`。两种写法可以在同一份讲稿里混用，认哪种写法与界面语言无关：中文界面能审阅英文讲稿，英文界面能审阅中文讲稿，标题和正文按原文保留、不翻译。页头认不出来、页码重复或字段重复时，生成器按当前语言给出行号与期望写法，不把错输入当成空讲稿。

- **视频**。把本地 MP4 交给 Agent，指出要审阅的画面或声音。需要改源时，在对照页比较原片与工程成片，核对候选入口后确认关联。`notes.py show` 和 `wait` 会指明改稿的源工程和入口。已有源工程时，把工程目录传给 `--report`，用 `--out` 指定独立的审阅目录。[试用两个合成工程](fixtures/video/README.md)。

视频审阅写入中断后，在对照页底部状态栏选择**恢复视频审阅**。已停止的审阅需先重新启动。恢复操作会发布已提交的改动，并将解码失败同步到批注与批次。成对提交记录损坏或来自其他审阅时，页面会说明原因，供审阅人确认保留原始记录并以已保存的批注继续。原件留在审阅目录中。恢复操作也会处理旧版留在 Agent 复核阶段的视频批次。需重新勾选的未处理批注列在处理记录里。复制带待恢复记录的目录前，请先恢复原审阅。旧版对照页可用 `build_viewer.py --rebuild REVIEW --no-scan-skills` 重建后刷新。

完整格式见 [references/formats.md](skill/annotation-everything/references/formats.md)。

<details>
<summary><b>常用命令一览</b></summary>

| 命令 | 作用 |
|---|---|
| `ae.py install` / `upgrade` / `doctor` / `repair` / `uninstall` | 仓库根目录的管理命令：安装技能副本到 `~/.claude/skills/`（`--target <目录>` 装到其他技能目录的根；`--link codex,agents,zcode` 或 `名称=路径` 为其他 Agent 建指向副本的软链接）；`upgrade` 先检查并拒绝/停止运行中的服务后从仓库可靠手动升级（Windows 首期专用升级入口）；`doctor` 体检安装状态、运行状态、可选工具、开发环境（`--json` 输出结构化结果，含语言无关的 `status` / `category_id` 判定字段）；`repair` 先列计划，安全项自动修，`--forget-stale`/`--stop-orphans`/`--replace-with-links` 显式执行破坏性操作，`--dry-run` 只看计划；`uninstall` 删除技能副本和指向它的链接，默认保留审阅台账（`--purge` 一并删除，审阅目录任何情况下都不动；有 `serve.py` 在运行时拒绝，`--stop-servers` 先停止）。各子命令都接受 `--target <目录>` 定位自定义位置的副本；都可加 `--locale auto\|zh-CN\|en` 或设 `AE_LOCALE` 选界面语言 |
| `ae.py vault create` / `unlock` / `lock` / `status [--json]` / `passwd` / `destroy` | 创建、解锁、上锁、查看、改口令和永久删除 macOS 保险箱。改口令或删除前先上锁。口令由审阅人在可交互终端输入 |
| `ae.py vault config [--idle-timeout 分钟] [--json]` | 查看或设置保险箱的闲置自动上锁时长，默认 30 分钟 |
| `ae.py vault move-in <审阅>` / `move-out <审阅> --to <目录>` | 把已停止的审阅移进或移出保险箱。移出须由审阅人在可交互终端确认两次，目标须为新目录或空目录 |
| `update.py auto` / `check` / `now` | 在 macOS/Linux 技能副本中检查正式版本并自动更新 / 只检查 / 立即检查并安装（Windows 首期跳过自动原地更新并引导改用 `ae.py upgrade`）；`auto` 由技能入口触发，最多每天一次 |
| `verify.py plan` / `run` / `report` | 从仓库根目录查看计划、执行并记录到 `.verify/`、只读回查。`unit-related` 附带全局词典契约。`all` 依次执行 `unit`、`serve-check`、`browser`。独立 `lint` 执行全仓 Ruff 静态与格式检查。见[记录契约](docs/verify/record-contract.md)与[选测策略](docs/verify/selection-strategy.md) |
| `verify.py report --run <ID> --gate pr` | 核对当前干净检出、24 小时时效与验收范围。在对应 CI 检出中分别用 `--gate ci`、`--gate ci-lint` 核对产品与 Lint 构件。可用 `--out-dir` 指定记录根目录 |
| `verify.py run --group text-trial --phase development --no-reuse` | [16 类受控文本的只读试行](docs/verify/text-trial.md)。先查看同组计划。告警、例外、工具受阻与正式检查分列 |
| `verify.py fix --baseline HEAD` / `verify.py text-gate` | 前者默认只读，按[独占声明与核对步骤](docs/verify/text-policy.md)使用 `--owned` 和 `--apply` 修复安全范围内的 Python 改动。后者要求受控范围内的非空 SVG 以 LF 结尾，其他文本规则继续试行 |
| `python3 tools/grade_iteration.py <迭代目录>` | 仅判分。按[技能评测说明](docs/verify/skill-evidence.md)分别查看执行、自动断言与待判分范围 |
| `python3 tools/verify_pptx_powerpoint.py` | macOS + 本机 Microsoft PowerPoint 手动真机验收，只用合成稿件；非 macOS 跳过并返回 0，不进 `verify.py` 自动验证组与 CI。见[真机验收做法](docs/verify/real-machine-acceptance.md) |
| `build_viewer.py --report … [--script …] --out 审阅目录` | 从 HTML、DOCX、PPTX、本地 MP4 或单引擎视频工程生成对照页，文档可附讲稿。`--rebuild 审阅目录` 按上次记录的参数重新生成；`--locale auto`、`zh-CN` 或 `en` 设定界面语言，省略时新审阅保持中文，重建沿用已保存的选择 |
| `build_viewer.py --report 演示.pptx --pptx-pdf 画面.pdf --out 演示审阅` | 用导出的 PDF 提供画面。`--rebuild 演示审阅` 沿用原 PDF，可加 `--pptx-pdf 新画面.pdf` 更换文件。页数或宽高比不符时停止构建。 |
| `build_viewer.py --report 演示.pptx --pptx-renderer powerpoint --out 演示审阅` | macOS 上由本机 PowerPoint 导出画面（需先征得审阅人同意，会打开 PowerPoint）。`--rebuild` 沿用该来源：PPTX 变了自动重新导出，没变则复用；改回默认画面用 `--pptx-renderer libreoffice`。 |
| `build_viewer.py --rebuild 审阅目录 --sections "开篇:1-2,正文:3-5"` | 手工范围按页码保存。增删页或调整页序后，请核对 `--sections`。直接沿用旧范围时，重建会提示可能过期的范围。若本次或此前已启用板块检查，遇到这种情况会报错并保留原文件。 |
| `build_viewer.py … --require-sections` | 新建和重建时核对推断或指定的板块。用 `--expect-section-count N` 指定数量，或重复使用 `--expect-section 名称` 按导航顺序列出全部名称。`--no-sections` 清除已存检查。 |
| `video_engines.py inspect PROJECT` / `build_viewer.py --report PROJECT --video-composition ENTRY --out REVIEW` | 列出可用合成，从选定入口开始审阅。`--reuse-movie PATH` 确认已有成片，`--no-reuse` 要求重新渲染 |
| `notes.py video-receipt REVIEW --seq N --review-id ID --receipt-id KEY --receipt FILE --movie CUT.mp4` | 登记新成片，按原批注交回处理结果。未收到回执响应时，用原标识重试。补交修好的成片时换用新标识。渲染失败时用 `--render-error REASON` 记录原因 |
| `docx_edit.py apply 审阅目录 --batch N` / `replace 审阅目录 --paragraph N --from 原文 --to 新文` | 回写 DOCX 快捷修改／自由批注的单条替换；`--id ID` 可重复选择批注，`--dry-run` 预演，`--output 新路径` 另存；默认备份后原地写入，不自动处理批注状态 |
| `word_taskpane.py REVIEW --document DOCX --cert CERT.pem --key KEY.pem [--open-word]` | 为正在运行的审阅启动受信任的环回 HTTPS 服务，可同时用 Word 打开已核对的 DOCX。从“开始”展开侧栏，输入终端给出的绑定码 |
| `word_context.py return REVIEW --batch N --input receipt.json` | 绑定的接收会话领取 Word 批次后，可交回说明、建议或两者。[提交与交回流程](skill/annotation-everything/references/word-native.zh-CN.md#提交选区与-agent-说明) |
| `pptx_edit.py apply 审阅目录 --batch N` / `ops 审阅目录 --ops 操作文件` | 按幻灯片定位回写 PPTX 文本与备注快捷修改，或用 JSON 操作文件下发白名单内的元素几何与样式修改；`--id ID` 选择批注，`--dry-run` 预演，`--output 新路径` 另存；整组预检、0600 快照、原子替换，只读结构明确拒绝 |
| `report_check.py 报告.html [--script 讲稿.md] [--record report-record.json]` | 公开报告核验入口：输出可读摘要，`--json` 输出结构化结果，`--locale zh-CN` 或 `en` 选择语言。退出码 0 表示程序检查通过，不等于报告可交付；1 表示检查未通过；2 表示输入或用法错误。内容、结构与视觉覆盖及交付阻塞项分别列出 |
| `serve.py 审阅目录或审阅标识` | 启动本机服务；每份审阅都有固定的专属端口。`--locale auto\|zh-CN\|en` 或 `AE_LOCALE` 选诊断说明的语言 |
| `serve.py overview [--under 目录]` | 打开独立总览首页，不用先运行任何审阅。默认列出本机全部审阅，`--under` 限定目录范围（列表、启动、归档、逐份或批量停止、失效清理与打开目录都按该范围核对）。同一台账只运行一个首页，相同启动配置复用当前实例与保留地址，端口冲突时本次临时顺延。`Ctrl+C` 退出 |
| `/annotation-everything`（调用技能） | 在支持技能斜杠命令的 Agent 中单独输入，打开独立总览首页。需使用包含此路由规则的技能副本。[安装与维护](#安装与维护) |
| `http://127.0.0.1:<端口>/#overview`（浏览器地址） | 打开审阅总览，切换范围、查看详情、打开、启动或归档审阅，并可逐份或按范围停止审阅。先启动一份本机服务，或用 `serve.py overview` 打开总览首页 |
| `serve.py list [--json]` | 列出本机全部审阅，包含归档项；人读输出和 JSON 都带归档标记 |
| `serve.py status 审阅目录或审阅标识` | 查看一份审阅的运行状态 |
| `serve.py stop 审阅目录或审阅标识 [--timeout 秒] [--accept-unconfirmed-saves / --clear-unseen-saves N / --force-silent-saves N]` / `stop 审阅目录或审阅标识 --status` | 按审阅标识协调保存保护、等待者、Agent 轮次与 HTTP 服务停止，或查询持久状态。JSON 状态为 `stopping` / `stopped` / `incomplete`；退出码 0 表示全部停止；1 表示未完全停止，停止过程中数量变化因而没有接受时也是 1；2 表示目标无效、有歧义，或在发出停止前拒绝接受（本轮已有浏览器存储重新连接）。`--accept-unconfirmed-saves` 只接受上一次停止已经数出、且本轮都没有重新连接的尚未确认浏览器存储；已有页面重新连接，或数量变化，则不接受。`stop-status` 是 `--status` 的别名 |
| `serve.py forget <短标识>` | 移除确认不再需要的单条台账记录并释放专属端口；保留审阅目录与元数据。总览对失效项提供这条命令 |
| `serve.py prune --stale [--list] [--under 目录 \| --all]` | 批量预览或清理失效台账条目并释放专属端口。默认只清 `/tmp/`、`/private/tmp/`、`/var/folders/`（或 Windows `%TEMP%` / `%TMP%` / `tempfile.gettempdir()`）下目录不在的条目；`--under` 清范围内全部失效项，`--all` 清全部失效项。`--delete-metadata` 显式删除可安全处理目录的归档、绑定、投递、等待和停止状态元数据，其他有效审阅的元数据保留；不删批注、材料或审阅目录 |
| `serve.py check` | 运行服务安全自检 |
| `wakeup.py bind` / `status` / `check` / `ack` / `unbind` | 绑定接收 harness 与会话、查看身份与状态；Codex 桌面使用事件接收，其他 harness 可用 `--adapter wait`；显式交接用 `bind --replace`，处理中批次先收尾 |
| `notes.py wait` / `claim` | 等待或领取任务；`--events analysis` 显式接收分析，默认不领取分析，也不能越过更早轮次。`--round N` 须带此开关，`--seq N` 只指批次，所有筛选均受全局队首约束 |
| `notes.py ensure-wait <审阅目录> --harness H --session S` | 每次开始或继续服务后在绑定会话里运行。已有存活的等待进程时立即返回（退出码 10）；缺失、过期或已退出时由本进程成为认领型 `wait`。已停止、绑定不符或处理中的批次不接管 |
| `notes.py confirm <审阅目录> --harness H --session S` | 等待型绑定每次领取成功后，在同一会话写下这一阶段的接手回执。重印这一批的办理说明，不重新领取。复核再次领取后再写一次。已领取而输出无人读取时用它续办。桌面事件改用 `wakeup.py ack` |
| `notes.py analysis <审阅目录> --round N --json` / `analysis-writeback <审阅目录> --round N --base-rev R --proposals 文件` | 读取轮次上下文 / 写回 JSON 结构提议列表或含提议、假设、事实、批注更新和死局的对象；`-` 从标准输入读取，写回须匹配领取时基线 |
| `notes.py suggest-analysis <审阅目录> <批注标识> --reason 原因` | 给未处理批注加「建议展开分析」提示，由审阅人决定是否发起 |
| `notes.py analysis-check <审阅目录> --json` | 只读各分析当前线的有效结论与待确认信息，没有活动轮次也可读取 |
| `notes.py analysis-redecide <审阅目录> --analysis A --node N --option O` / `analysis-note <审阅目录> --analysis A --note-id N --action update\|keep\|delete` | 重裁答案 / 请求更新、保留原文或删除结论已变的批注；沿用保护与确认规则 |
| `notes.py analysis-history <审阅目录> --analysis A --json` | 只读分析线、检查点及完整历史，不交出旧轮次 |
| `notes.py analysis-line <审阅目录> --analysis A --action seal\|fork\|switch\|close\|reopen [--checkpoint CP] [--line L]` | 封存、从检查点分线、切线、结案或重新打开；沿用整分析保护 |
| `notes.py analysis-refute <审阅目录> --analysis A --assumption AID` | 推翻假设；有当前直接依赖时自动分线重问，整分析被领取期间拒绝 |
| `notes.py show` / `resolve` / `reopen` | 列出批注、标为已处理、重新打开。`show --locale` 选择阅读语言，优先于 `AE_LOCALE` 和审阅设置；`show --json` 仍导出原始值 |
| `notes.py export` / `import` | 导出可再导入的批注摘要（Markdown 带版本与语言标记，或 JSON 结构化备份）／导入页面导出的 JSON 或 Markdown。`export --lang` 与 `show --locale` 同一套优先级，`--format json`、`--all`、`--page N`、`--out 文件` |
| `notes.py done` / `review` / `diff` | 结束当前阶段、给出复核结论、按页查看初改改动了哪些地方；均可用 `--locale` 选择输出语言 |
| `notes.py done REVIEW --seq N --full-check-evidence REVIEW/proof.json` | 选择全量勾稽后，提交[本阶段实际核对的页键、依据和待办](skill/annotation-everything/references/protocol.md)。收尾按实记录进度，摘要不增加已解决数 |
| `notes.py batches` | 查看处理记录 |
| `notes.py skills` | 查看或设置技能目录和常驻技能。`--locale` 选择输出语言，优先于 `AE_LOCALE` 和审阅设置；范围可写 `全部` / `报告` / `讲稿` / `风格优化` 或 `all` / `report` / `script` / `style` |
| `check_pptx_fonts.py 原始.pptx [--pdf 转换后.pdf]` | PPTX 转换前后的字体核查；`--locale auto\|zh-CN\|en` 或 `AE_LOCALE` 选界面语言 |
| `pptx_build.py --deck deck.json --out deck.pptx [--json]` | 内置 PPTX 制作器：按 `ae-pptx-deck/1` 规格写出可编辑演示文稿——命名版式、主题色与字体、章节、原生图表（内嵌可编辑数据）、备注讲稿；确定性输出，规格错误退出码 2 |
| `pptx_check.py deck.pptx [--json]` | 生成类 PPTX 的文件层检查：部件与关系目标、内容类型、版式引用与占位符、原生图表关键结构、主题部件、章节覆盖；结果结构 `ae-pptx-check/1` |
| `pptx_render.py deck.pptx --out-dir pages/ [--json]` | 可选工具渲染（LibreOffice `soffice` + poppler `pdftoppm`，可用 `AE_SOFFICE` / `AE_PDFTOPPM` 覆盖）：本次逐页 PNG 与 `ae-pptx-render/1` 清单，记录工具版本，并将页图哈希绑定到源 PPTX 哈希 |

</details>

## 使用参考

### 版面与快捷键

对照页采用控制台布局：活动栏集中放置全部批注、处理记录、审阅总览和说明；侧栏按章节列出页面及批注数。服务模式下，可从顶部选择「停止审阅」，按 `Esc` 取消确认。侧栏、讲稿和底部面板都可以收起，分别用 `[`、`]`、`\` 切换，开合状态按审阅保存在本浏览器。按 `F` 进入全屏专注，只看报告；按 `C` 打开浮动输入框，`⌘ / Ctrl + ↵` 添加批注，`P` 标注、`S` 风格优化和选区快捷键照常可用。`Esc` 先关闭浮层，再退出全屏。输入框聚焦时不触发布局快捷键。

演示逐页稿件时，按 `F` 后可用底部工具栏翻页或退出。按 `M` 开关演示指针。点击当前款式向上展开其他选项，或直接按 `1`、`4`、`6` 启用经典朱红、珊瑚折纸、蓝色飞翼。翻页保留指针，退出全屏后指针关闭。指针开启时，在稿件上按住鼠标左键拖动会从箭尖画出红色拖线，松开后停留 0.6 秒、再用 0.9 秒淡出；只移动鼠标不留线，翻页或退出全屏会立即清除拖线。

按 `R` 拖出红色标注框，按 `B` 用画笔自由画线，按 `M` 从绘制工具回到指针；拖动标注框或画笔时按下 `M` 会放弃这一笔。标注框和笔迹按页保留：翻页不丢，退出全屏时隐藏，重新进入后恢复，刷新后清空。退出全屏也会关闭绘制工具，重新进入后需再按 `R` 或 `B`。「清除本页」只移除本页的演示标记，不改正式批注。按 `P` 切换到正式标注。演示指针、拖线、标注框和笔迹都不会写入批注。[查看演示工具栏和指针示例](docs/assets/focus-pointer.zh.png)。

点**添加批注**可以先记下意见。点**添加并交给 Agent 改稿**会保存当前意见，把本次审阅各页可提交的批注一起交出。如果上一批还在等待接收，新批注会并入该批，保留原附言和改稿选项。提交前可在按钮旁核对条数，全屏下可点批次状态查看处理记录。批注已保存但交接失败时，可以直接重试。视频审阅仍在提交弹窗中勾选批注。直接打开 HTML 文件时只在本地保存。[查看全屏批注栏示例](docs/assets/inline-handoff.zh.png)。

<details>
<summary><b>批次、复核、技能与其他功能</b></summary>

<table>
  <tr>
    <td width="50%" valign="top">
      <h4>✍️ 针对原文写批注</h4>
      选中报告或讲稿中的文字后，可以标记删除、给出改写，或者引用这段文字写意见。另一侧同一页有对应句子时，页面会提示一起修改。
    </td>
    <td width="50%" valign="top">
      <h4>📍 在报告上标注位置</h4>
      单击放置标点，按住拖动框选区域；标点和框都可以拖动，框可以调整大小。导出批注时会附上标注在页面上的位置（相对页面左上角的百分比坐标）。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>🤖 一键交给 Agent</h4>
      Agent 先绑定接收会话，再配置等待或事件接收。审阅人点「交给 Agent 改稿」后，Agent 按页修改报告和讲稿，重建对照页，并逐条记录处理结果。页面常显 harness、会话短标识和接收状态；绑定后，其他会话不能直接领取批注。
    </td>
    <td valign="top">
      <h4>🔍 全量勾稽（检查全文前后一致性）</h4>
      提交时可以勾选这一项。Agent 除了处理批注，还会检查整份报告和讲稿中的数字、统计口径和前后表述是否一致，修正有依据的问题，并列出需要审阅人确认的事项。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>🧭 先改后审（可选）</h4>
      把一批批注分两段处理：先由一个模型完成初改，再由能力更强的模型复核；也可以在初改完成后停下，由审阅人决定复核还是直接定稿。批注列表顶部的「全部定稿」支持一次确认，跨批认可可定稿的初改。每条批注都会保留每个阶段的处理过程。
    </td>
    <td valign="top">
      <h4>🧩 技能与常驻技能</h4>
      自动发现本机常见技能目录里的技能（<code>~/.claude</code>、<code>~/.codex</code>、<code>~/.agents</code>、<code>~/.zcode</code> 的技能目录与插件缓存），可以按名称和说明搜索，并根据审阅内容推荐。设为常驻技能后，Agent 处理设定范围内的每条批注时都会先调用这些技能。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>🗂️ 处理记录</h4>
      按批次查看每次提交处理了几条批注、各阶段由谁处理、处理说明是什么。「当前任务详情」开关展开或收起最近一批的详情。重新打开页面时，会提示上次批注到了第几页、Agent 是否已经处理完。
    </td>
    <td valign="top">
      <h4>🔤 PPTX 字体核查</h4>
      PPTX 转成图片前，列出文件中声明的字体和本机缺少的字体；转出 PDF 后，再对照 PDF 中的字体嵌入情况。这样可以发现缺少字体时被自动替换成其他字体的问题。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>📚 审阅总览与归档</h4>
      在浏览器里查看本工作区或本机全部审阅，按状态和最近活动找到材料，查看摘要与待处理提交。可直接打开、代为启动或归档审阅，也可逐份或按范围停止审阅。<code>serve.py overview</code> 不用先运行任何审阅，<code>--under</code> 可限定目录范围。使用包含总览首页路由规则的技能副本时，单独输入 <code>/annotation-everything</code> 也可打开。
    </td>
    <td valign="top">
      <h4>🔄 正式版本自动更新</h4>
      使用技能时定期检查安装来源的正式版本，自动更新并提示；离线或技能副本有本地改动时保留现有版本。
    </td>
  </tr>
</table>

</details>

### 重建后的更新提示

<p align="center"><img src="docs/assets/update-notice.zh.png" alt="合成审阅重建后，顶部常驻更新横幅提供刷新与关闭操作，未发送批注仍保留在输入框" width="92%"></p>

服务模式下，Agent 重建对照页后，顶部会显示「对照页已更新」横幅，持续保留到手动刷新或关闭。页面不会自动刷新；点击「刷新」会保留各页未发送的批注草稿。关闭后，同一次更新不会重复提示，再次重建会重新提示。窄窗口和专注模式下也可使用，文案随界面语言切换。

### 审阅总览与归档

<p align="center"><img src="docs/assets/overview.zh.png" alt="合成审阅总览，可停止选中的审阅或停止本工作区内全部 3 份运行中的审阅" width="92%"></p>

从任一正在运行的对照页点击「审阅总览」，或打开它的 `/#overview` 地址。默认显示「本工作区」，也可切到「本机全部」。工作区取审阅所在的 git 仓库根目录；不在 git 仓库里时，取审阅目录的上一级。总览显示相对路径，其他工作区的路径用 `~` 开头或只显示审阅名。没有任何审阅运行时，可以用 `serve.py overview` 直接打开独立总览首页，也可以先用 `serve.py <审阅标识>` 启动一份。

左侧按「运行中 / 已停 / 已归档 / 失效」分组，组内按最近活动时间倒序；选中后可看摘要、用途、读者、核心问题、待接收和待复核数。运行中的点「打开」，已停的点「启动并打开」，在新标签页打开目标对照页。代为启动使用专属端口；端口被占用时先释放端口，台账条目或目录失效时先刷新总览，再按提示重试。失效条目提供 `serve.py forget <短标识>` 清理命令；独立总览首页的失效分组还可按确认数量批量清理并即时刷新，默认只清临时区缺失目录。删除元数据是单独动作，操作前可复制完整路径或打开所在目录备份；其他有效审阅的元数据保留，批注、材料和审阅目录不删除。总览里的「回到当前审阅」返回托管它的对照页。

在运行中审阅的详情里点击「停止审阅」，包括已归档但仍在运行的审阅。确认提示会列出目标和总览可见的后台活动。目标对照页会在服务关闭前尝试补传改动。出现「未完全停止」时，查看该审阅的失败原因，恢复后点击「重试停止」。已停止的审阅可通过「启动并打开」恢复。停止托管总览的审阅会中断当前连接，可从仍在运行的审阅打开总览。

选择「停止本工作区内全部运行中审阅」或「停止本机全部运行中审阅」，核对范围和数量后确认。数量包含已归档且仍在运行的审阅。确认时固定目标，后来启动的审阅可在核对范围和数量后另行停止。总览逐份显示结果，所有目标确认停止后显示「全部已停止」。部分完成时，按显示的原因处理后选择「只重试失败项」。如果托管总览的审阅已停止，按结果中的命令重新启动，再刷新原标签页继续重试。重启的托管审阅在本轮结果中仍记为已停止。

归档把不再推进的审阅从默认列表里收起，保留批注、提交和专属端口，服务继续运行。点击「展开」或勾选「显示已归档」可取消归档。当前审阅已归档时，两种视图都显示横幅，批注和提交照常可用；归档不取消已经提交的处理要求。`serve.py list` 仍列出全部审阅，并标出已归档项。

总览首页（`serve.py overview [--under 目录]`）是总览的另一种宿主：没有审阅运行时也能打开，从任一对照页进入总览的老路子不变。首页的保留地址记在审阅台账目录里，退出重启后回到同一地址；同一台账只运行一个首页，相同启动配置（规范化的 `--under`、显式 `--port`、`--locale`、钩子参数与钩子工作目录）复用当前实例，配置不同则非零退出并提示先退出。首页避开审阅专属端口，审阅服务的分配、认领与顺延也避开首页保留端口；保留端口被占用时本次临时顺延并警告。`--under` 沿用 `serve.py list --under` 的目录包含关系，列表、启动、归档、逐份或批量停止、失效清理与打开目录都在服务端核对同一范围。首页用 `Ctrl+C` 退出；首页运行期间 `update.py` 推迟更新，`ae.py uninstall` 会先拒绝，`--stop-servers` 核对进程身份后停止。实际调用的技能副本缺少 `overview` 时，用 `serve.py --help` 检查并按提示升级技能副本。

<p align="center"><img src="docs/assets/overview-home.zh.png" alt="独立总览首页显示合成样例目录内的审阅，以及批量停止和清理失效项的入口" width="92%"></p>

<details>
<summary><b>当前任务与停止审阅</b></summary>
<br>
<p align="center"><img src="docs/assets/batch-controls.zh.png" alt="处理记录中的当前任务详情开关" width="88%"></p>
按 `J` 或点击 Agent 状态打开「处理记录」。「当前任务」是最近一次「交给 Agent 改稿」的批次，详情默认收起；展开后可查看附言、处理要求、阶段和摘要。轮询刷新或切换语言会保留展开状态，新的一批默认收起。

在对照页顶部选择「停止审阅」。确认时可核对活动 Agent 工作的停止范围和重新启动方式。页面先补传待保存改动。保存失败时，恢复改动后重试。服务缺少停止状态查询能力时，按页面指引升级。见[审阅流程](skill/annotation-everything/references/workflow.zh-CN.md#2-启动服务并挂起等待)。

对照页与同一审阅地址的其他标签页同步显示「停止中」「已停止」或「未完全停止」。展开「停止组件」查看结果。处理未完成的组件后，选择「重试停止」。原浏览器存储已经不在、这些存储本轮都没有重新连接、尚未确认的数量已经显示时，总览提供「接受这 N 个并继续停止」，命令行用 `--accept-unconfirmed-saves`；这不是页面保存回执。普通确认只适用于全部未重连、无待保存报告且数量未变的登记。如果页面在确认结果前断线，用 `serve.py stop <审阅标识> --status` 查询持久状态。

底栏常显本浏览器的批注保存状态。「立即保存」会补传已添加的批注和排队操作，输入框草稿仍保留在本页。其他浏览器各自确认保存。

浏览器存储已满时，尚未入队的改动只保留在原标签页。请保持该页打开，腾出空间后在原页选择「立即保存」。服务拒绝的批注如果无法放回输入框，可从「批注」下载未能保存的改动。

停止未完成时先用原浏览器重连，再重试停止。总览和命令行按浏览器存储分组，显示历史登记（`unseen`）、最近 30 秒活跃（`active`）、静默超过 30 秒（`silent`）以及其中报告过改动或失败、尚无成功回执的数量（`changed`）。旧记录缺少数量时，再停止一次即可刷新。

- 混合场景下，可在总览单独清理历史登记，或在停止命令后加 `--clear-unseen-saves N`，N 取 `clearable`。服务离线时也可用这条命令，先运行一次普通停止刷新计数。清理后仍有待保存改动时，结果仍为 `incomplete`。
- 仅剩静默超过 30 秒且没有待保存报告的存储时，才可在总览确认放弃，或加 `--force-silent-saves N`，N 取 `silent`。静默可能是页面被冻结，未上传的改动可能永久丢失。服务会重新核对，记录放弃数量和时间。活跃、报告改动或保存失败的存储须先完成保存。

停止保留材料、批注、提交和处理记录、接收方绑定、专属端口及打开的标签页。其他审阅和共享 Agent 会话继续运行。用页面显示的 `serve.py <审阅标识>` 命令显式重新启动这份审阅。
</details>

<details>
<summary><b>导出与导入批注</b></summary>
<br>
<p align="center"><img src="docs/assets/notes-export.png" alt="「全部批注」面板：选择导出语言、复制给 Agent、下载 Markdown 或 JSON、导入" width="88%"></p>
没有 Agent 在等待时，可以在「全部批注」面板里复制全部批注，粘贴给任意 Agent；也可以下载为 Markdown 或 JSON 文件，之后再导入。

Markdown 的第一行是格式标记（`<!-- annotation-everything export v1 lang=… -->`），声明格式版本和内容语言，解析按它选中文或英文文法，与导入界面的语言无关——中文导出在英文页面、英文导出在中文页面都能导入，落库的协议值一致。导出的语言可以在面板里选，默认跟随界面；命令行用 `notes.py export --lang en`。用户正文、引用、处理说明和技能名称保持原文，只有系统包装文字翻译。没有标记的旧中文导出照读；认不出的文字会明确提示。旧版工具读不懂英文导出，会提示升级而不是猜。命令行同样能导出：`notes.py export 审阅目录 [--lang zh-CN|en] [--format json]`。
</details>

### 从材料生成初稿与报告核验

还没有报告时，可将原始材料与需求交给 Agent，按随技能安装的[内置生成范式](skill/annotation-everything/references/generation.zh-CN.md)在生成前核对九维度需求清单，并对缺失的信息密度、视觉风格或导航偏好通过宿主问答工具一轮对齐（问答工具不可用时先说明原因再文本提问，异步超时未回复则按明确默认方案继续并标为「待确认」）。

- **可执行的信息密度与篇幅规则**：围绕`演示为主`、`独立阅读`、`深入审阅`组织内容，有讲稿和无讲稿时都保持正文完整可读，并记录篇幅约束属于硬上限还是参考目标、以及 `data-kind="supplement"` 补充页是否计入总数（`request.lengthSpec`）。`hard` 的单一页数表示上限，旧记录保留精确页数检查；需求内部冲突时先提醒取舍，未解决的冲突或未回答的问答项会阻止交付。
- **具象视觉约定与任务导向导航**：将参考样张或抽象风格词转成可核对的变量、字号层级、栅格、留白与图表规则，在报告与对照页 `1280×720` Shadow DOM 渲染下实查可读性、溢出与遮挡；报告支持概览把握、按板块定位与 `结论 → 证据或补充页 → 对应分析` 的双向跳转（`href="#page-<key>"`，对照页额外支持 `data-page-ref` 兜底与「返回上一浏览页」，重排重建后仍准确）。
- **共用验收与旧记录兼容**：外部生成技能同样遵守对齐与偏差披露约定（`record.alignment`、`report.navigation`、扩展后的 `record.length`，以及 `ae-report-record/1` 可选的 `request.alignment`、`request.qa`、`request.lengthSpec`、`deviations`）；未包含新增字段的旧记录继续兼容并如实标注未记录偏好。
- **逐件核对交付**。用 `request.deliverables` 登记必需件，在 `deliverables[]` 记录附加件的版本和证据。按 [PPTX 生成指引](skill/annotation-everything/references/generation-pptx.zh-CN.md)检查文件结构、渲染与字体、逐页画面及跨格式数字口径。要求 PowerPoint 实机兼容时，另附打开与编辑的实测结果。

默认提供[报告基础样式](skill/annotation-everything/references/report-base.css)。材料读取依赖宿主实际可用的能力。Agent 登记已读、部分读取或无法读取的范围与原因，保留关键结论、数值的引用和计算口径；缺口与偏离项如实披露，全部实质材料不可读时不能宣布初稿完成。报告、所需讲稿与 `report-record.json` 核验记录保存在受控材料位置，记录契约和操作步骤见生成指引。

新生成的报告在核验记录里写一两句 `summary`，供总览识别。字段可选，旧记录仍合法；没有摘要时，总览显示「（无摘要）」和封面页标题。摘要不替代报告核验结论，写法见[生成指引第 4 步「写核验记录」](skill/annotation-everything/references/generation.zh-CN.md)。

重复页面键或严格板块检查失败会阻止重建，保留旧对照页和清单。补齐已声明的讲稿、修复断链和缺失资源，再核对受影响的批注。已有报告无需补造记录即可审阅。旧记录缺版本依据、只更新摘要或仅写 `checked` 时，仍须补验。查看 `report_check.py --json` 的 `record.currentInputs` 与 `record.impact`，按[改稿流程](skill/annotation-everything/references/workflow.zh-CN.md)维护 `verifiedInputs` 和各项证据。

核验结果 `verdict` 分列程序检查 `programPassed`、初稿 `draftComplete`、HTML 可交付 `deliverable` 和整项完成 `requestComplete`。Agent 须独立核对来源，并逐页查看独立 HTML 和对照页。批次可按实际进度收尾，所有必需件达标后才可报告整项完成。

### 语言与 Agent 操作指引

只需安装一个技能副本。中文请求（如「按批注改」）和英文请求（如 “review this report” 或 “apply my annotations”）都由同一个 `annotation-everything` 入口处理，再按请求语言加载[中文流程](skill/annotation-everything/references/workflow.zh-CN.md)或[英文流程](skill/annotation-everything/references/workflow.en.md)。两种流程先读取同一份[安全与协议约束](skill/annotation-everything/references/protocol.md)，涵盖停在待复核、子代理权限、全量勾稽的证据和不确定性要求；无需按语言重复安装。

目前支持简体中文与英文。英文地区标签共用英文资源；`zh` / `zh-Hans` 映射到简体中文，不承诺繁体或其他语言。浏览器保存的选择优先于审阅默认值，`auto` 按浏览器语言偏好顺序匹配、不支持时回退英文。省略设置的新审阅和旧命令保持中文。界面、材料和批注语言相互独立，切换语言保留草稿与待补传改动。

页面将「服务已连接」和「接收方已绑定」分开展示，常显 harness、会话短标识与等待、处理、接手未确认或接收不可用。停止等待保留绑定，不自动切换接收方；显式交接前先完成处理中批次。领取本身不是接手回执。首次配置和切换会话见[接收方绑定与交接](skill/annotation-everything/references/receiver-binding.zh-CN.md)。

服务模式可以实际提交，由已启动的等待机制或钩子接收；是否自动唤醒 Agent 取决于宿主支持。Codex 桌面可由 Agent 运行 `wakeup.py bind 审阅目录` 保存当前聊天绑定；此后正常启动或重启 `serve.py` 都会恢复事件接入。页面区分“已投递”和“聊天已确认接手”，用户无需修改 Codex 配置。适配边界与空闲验收见[Agent 机制](skill/annotation-everything/references/agent-mechanisms.zh-CN.md#事件接入流程仅在已验证平台可用)。直接打开 `index.html` 时，只提供浏览器批注、复制和导出，需导入后交给 Agent。JSON 保留完整批注结构与审阅身份；Markdown 不保留 id、页面键、时间戳或处理批次，并有旧文法的文本限制，详见[格式说明](skill/annotation-everything/references/formats.md)。[交付验收记录](docs/locale-delivery.zh-CN.md)列出三种语言组合的完整流程、兼容矩阵、验证环境与限制。

[Codex 空闲唤醒验收](docs/codex-delivery.zh-CN.md)记录隔离合成网页的两次真实空闲提交、普通重启恢复及适配限制。[接手回执验收](docs/session-receipt-acceptance.zh-CN.md)记录自动化覆盖的状态和尚未在真实宿主上验证的唤醒。

<details>
<summary><b>双语界面与交换格式的覆盖范围</b></summary>

对照页可以选择简体中文或英文。生成时传入 `--locale auto`、`zh-CN` 或 `en`，页面上也可以切换，选择只保存在本机浏览器。批注原文保持原样，对象的存储值 `报告`、`讲稿`、`报告和讲稿` 不随语言改变。未配置语言时，新审阅保持中文，已有审阅沿用已保存的选择；`AE_LOCALE` 可覆盖已保存配置，显式参数优先。批注的新增、编辑、删除、重开、引用、快捷删除与改写、放点与框选、重新标注、风格优化、页码、讲稿栏、问答标签、编辑帮助、工具提示和无障碍名称都已支持两种语言；删除确认等对话框同样跟随当前语言。技能输入栏、候选与推荐、空结果、常驻技能的范围标签与增删提示，以及 `notes.py skills` 的输出也按当前语言显示；搜索仍按技能目录里的原始名称和原始说明匹配，常驻技能范围的存储值 `all` / `报告` / `讲稿` / `style` 不变。导出的 Markdown 可以选中文或英文（默认跟随界面），页面和命令行都能跨语言导入。「交给 Agent 改稿」弹窗、提交状态徽标、处理记录、回到上次提示和服务未连接时的提示也支持两种语言。提交选项（做到定稿还是停在待复核、是否允许派发子代理、是否全量勾稽）与界面语言无关。

</details>

## 安装与维护

管理命令是仓库根目录的 `ae.py`（只用 Python 标准库），子命令包括：`install` 安装、`upgrade` 手动升级、`doctor` 体检、`repair` 修复、`uninstall` 卸载、`vault` 管理 macOS 保险箱。本工具是 Agent Skills 技能：任何采纳 Agent Skills 开放标准的 Agent 都能加载 `SKILL.md` 并按它工作。默认装进 Claude Code 的技能目录，其余 Agent 的技能目录用 `--target` 和 `--link` 覆盖（见下）。

### 安装命令与维护选项

安装需要 Python 3.9 及以上，正式支持 macOS 和 Linux。Windows 11 x64 上的 PowerShell 安装、审阅、办公材料、按能力接手与维护升级功能仍待真实 Windows 桌面最终验收。

```bash
python3 ae.py install                            # 安装：把技能复制为技能副本到 ~/.claude/skills/
python3 ae.py install --target <目录>            # 或装到其他技能目录的根（副本装在 <目录>/annotation-everything）
python3 ae.py install --link codex,agents,zcode  # 可选：同时为这些 Agent 建指向副本的软链接
python3 ae.py install --link antigravity,gemini-cli  # 可选：Antigravity 与 Gemini CLI 各有自己的技能目录
python3 ae.py install --link cursor=~/.cursor/skills  # --link 也接受 名称=路径，为任意技能目录建链接
python3 ae.py doctor                             # 体检：安装状态、运行状态、可选工具、开发环境
python3 ae.py repair                             # 修复：先列计划，安全项自动修
python3 ae.py uninstall                          # 卸载：删除技能副本和链接，默认保留审阅台账
python3 ae.py doctor --target <目录>             # doctor/repair/uninstall 同样接受 --target，定位自定义位置的副本
python3 ae.py doctor --locale en                 # 可选：界面语言 auto、zh-CN 或 en（写在子命令前后都认）
python3 ~/.claude/skills/annotation-everything/scripts/update.py check  # 立即检查正式版本，不安装
python3 ~/.claude/skills/annotation-everything/scripts/update.py now    # 立即检查并安装新版
```

Windows PowerShell 用法（普通用户权限，不要求管理员、开发者模式、符号链接或 WSL）：

```powershell
$env:PYTHONUTF8 = "1"
python ae.py install                            # 安装到 %USERPROFILE%\.claude\skills\annotation-everything
python ae.py install --target "D:\AgentSkills"  # 或直接安装到任意 Agent 技能目录，无需软链接
python ae.py upgrade                            # 手动升级（先停止运行中的审阅服务、等待者与总览首页）
python ae.py doctor --target "D:\AgentSkills" --json
```

若账户没有符号链接权限导致 `--link` 失败，工具不会静默提权，而是非零退出并给出不带 `--link` 的直接安装命令（传了 `--target` 时原样保留，也可改传 `--target <Agent 技能目录>` 直接安装到目标目录）及开启开发人员模式后重试 `--link` 的命令；Windows 首期不执行自动原地更新，升级请先停止服务和等待者后运行 `python ae.py upgrade`（或首次安装用 `python ae.py install`）。

`install --link` 与 `upgrade --link` 会保留已经指向所选技能副本的链接。后续链接创建失败时，命令恢复本次替换的旧链接，并仅移除本次新建的链接；恢复旧链接不需要创建符号链接的权限。

- **安装范围**。仓库的 `skill/annotation-everything/evals/` 保存评测样例和模拟技能。`install`（含 `--target`）、`upgrade`、自动更新和 `repair` 重同步都排除顶层 `evals/`，安装记录也不登记它。嵌套同名目录及其他运行文件照常安装。旧更新器首次更新后可能仍带有样例，可用新版 `ae.py repair` 清理，即使版本号相同也适用。工具先核对旧安装记录，发现样例有本地改动或未知文件时会保留原副本并提示。重装和修复仍会覆盖其他运行文件的手工改动。

- **版本更新**：Agent 按 `SKILL.md` 使用技能时，每份技能副本至多每天检查一次安装来源 `origin` 的正式版本标签（`v主.次.修订`），发现更高版本后自动更新并提示；预发布标签不会自动安装。自动更新只替换正在执行更新脚本的那一份副本，不扫描其他宿主目录，也不安装尚未发布的本地提交。离线、认证失败、来源不可用时保留当前版本并继续审阅；技能副本有本地改动，或审阅服务、批注进程仍在运行时，先提示并推迟更新。停止后可运行 `update.py now`；自定义安装位置请把命令中的路径换成当前技能副本的路径。设置 `AE_AUTO_UPDATE=0` 可关闭自动检查，手动命令仍可使用。
- 更新只替换技能副本，保留指向它的软链接、审阅台账与审阅目录，不修改来源仓库的检出。正式版本的本地来源通常保存在 `${XDG_DATA_HOME:-~/.local/share}/annotation-everything/updates/`，若与技能副本重叠则存到副本旁的独立目录；这些文件供后续体检、修复和更新使用，不要在仍使用该副本时删除。首次获得更新功能仍需先用包含此功能的版本运行一次 `ae.py install`。升级已有审阅时，停止旧服务、重建对照页、启动新服务并刷新浏览器。
- 更新需要 Git、来源仓库的访问权限、本机进程枚举权限，以及文件系统支持原子目录交换（macOS 的 `renamex_np`，或 Linux C 库提供的 `renameat2`）。受限环境无法确认或交换时会提示并保留当前版本；可在具备权限的终端手动运行 `update.py now`。成功切换后，旧副本保留在技能目录根下的 `.ae-update-*` 中，便于找回切换期间的并发改动。
- 体检逐项给出「通过 / 警告 / 失败」；失败项附修复或排障命令。退出码 0 表示全部通过或只有警告，1 表示有失败项，2 表示命令自身出错（`doctor --json` 输出 `error`）。开发环境类别仅在当前工作目录位于来源仓库内时出现。
- 对目标目录运行 `ae.py doctor --json`，核对 `skill-copy-present`、`skill-copy-source`、`skill-copy-sync` 和 `skill-copy-version`。四项均通过后，再核对副本内 `.install-record.json` 的 `commit` 与拟交接提交。自动更新后，来源可能是独立的正式版检出。参见[副本、警告与实机核验](docs/verify/skill-evidence.md)。
- **界面语言**：`ae.py`、`serve.py`（`serve` / `status` / `stop` / `list` / `forget` / `check` / `overview`）、`notes.py`、`check_pptx_fonts.py` 都支持 `--locale auto|zh-CN|en`（写在子命令前后都认）和环境变量 `AE_LOCALE`；生成器的帮助、结果与资源诊断也按显式 `--locale`、`AE_LOCALE`、已保存审阅配置的顺序选语言。优先级是显式参数、`AE_LOCALE`，两者都没有则中文；只有 `auto` 才读 `LC_ALL` / `LC_MESSAGES` / `LANG`。`serve.py serve`、`serve.py status` 和 `serve.py stop` 在目录解析出来后还会回落到那份审阅里保存的 `locale`；`list` / `forget` / `check` / `overview` 不对应单份审阅，只认前两级。语言选择非法时命令以退出码 2 停下并说明原因，不改动任何状态。帮助、参数说明、缺参、非法值和命令失败都用同一种语言；来源路径、命令、字体名、技能名与系统原始错误保持原文。
- **机器判定与人读文案分开**：`doctor --json` 的 `category`、`level`、`code` 和 `summary` 是旧消费者在读的判定字段，恒为中文、不随语言改值；新增的语言无关判定信息是每项的 `status`（`pass` / `warn` / `fail`）和 `category_id`（`install` / `tools` / `dev` / `runtime`），以及顶层的 `schema`（结构版本）和 `locale`（`message` 用的是哪种语言）。新消费者比较 `status` / `category_id` 即可，不必比较本地化标签；`message`、`fix_command` 里的人读文案按语言变。`serve.py` 的拒绝与错误同理：HTTP 状态和原因代码（`bad-host`、`cross-site`、`bad-origin`、`no-origin`、`bad-content-type`、`chunked`、`bad-length`、`too-large`、`bad-json`、`not-found`、`preflight`、`no-index`、`no-note`、`server-error`、`review-mismatch`、`no-api`）不随语言变，说明按服务启动时定的语言输出；未知错误只说明类型与恢复动作，不回显请求内容。
- `repair` 里删除台账失效记录（`--forget-stale`）、结束残留服务（`--stop-orphans`）、把实目录副本换成软链接（`--replace-with-links`）是破坏性操作，要显式加参数；`--dry-run` 只看计划不动手。计划与执行报告都写清楚「本次未执行」，翻译后的提示不弱化后果。
- `repair --replace-with-links` 拒绝替换技能源码目录及其父目录、子目录。保护范围包括当前 `ae.py` 所在仓库和解析出的来源仓库；即使 `--target` 指向另一份安装副本，也会保留源码与未提交改动。
- `uninstall` 任何情况下都不动审阅目录；`--purge` 才一并删除审阅台账；有 `serve.py` 在运行时会拒绝，`--stop-servers` 先停止再卸。
- **装到别的技能目录**：`install` 缺省把技能副本装到 `~/.claude/skills/`（`CLAUDE_SKILLS_DIR` 仍可覆盖），`--target <目录>` 改为装到 `<目录>/annotation-everything`；`doctor`、`repair`、`uninstall` 接受同一个 `--target` 对该副本体检、修复、卸载，失败项的修复命令会带上同一 `--target`。`--link` 接受已登记的宿主名称（如 `codex`、`agents`、`zcode`、`antigravity`、`gemini-cli`），也接受 `名称=路径`（如 `cursor=~/.cursor/skills`），为任意技能目录建指向副本的软链接并记入安装记录。已登记名称来自 skills CLI 的全局目录表（2026-11-17），其中包括 Antigravity 的 `~/.gemini/config/skills` 与 Gemini CLI 的 `~/.gemini/skills`。`doctor` 会一起检查这些目录：若其中有名为 annotation-everything 的实目录，且不是指向当前正本的软链接，体检给出警告和两条命令，`repair --replace-with-links`（显式参数，把实目录换成指向正本的软链接）和 `install --target <该目录>`（就地升级那一份副本）。没有该参数时不删除、不替换实目录。指向主目录以外的环境变量位置不在登记范围内，不会被扫描。自定义链接同样出现在体检里（悬空时报失败项与修复命令），`repair` 能重建，`uninstall` 会删除。安装记录只存在技能副本里，副本删除后未登记的自定义链接无法再被自动发现；已登记目录里的链接仍有扫描兜底。
- 停止服务前会核实正在执行的是本仓库或当前技能副本的脚本，并在发信号前复核进程身份；无法核实时拒绝停止。`--purge` 仅删除已知台账文件；台账损坏、目录内有其他文件或未登记的审阅目录时拒绝清除。

从含总览首页路由规则的仓库源码安装技能副本后，可在支持技能斜杠命令的 Agent 中单独输入 `/annotation-everything` 打开首页。有具体任务时，可以说「帮我审阅这份报告和讲稿」或「我批注完了，按批注改」。唤醒和技能调用方式因 Agent 而异。[各 Agent 的对应机制](skill/annotation-everything/references/agent-mechanisms.zh-CN.md)

Agent 自动执行修复前，遇到 `--purge`、`--forget-stale`、`--stop-orphans`、`--stop-servers` 或 `--replace-with-links`，须先取得用户同意。体检优先比较 `status` / `category_id`；安装项失败时按 `fix_command` 修复并重跑体检，其他运行状态问题和可选工具警告分别报告。

## 安全与隐私

| 约束 | 实现方式 |
|---|---|
| 只在本机访问 | 服务只监听 `127.0.0.1`，校验请求的 Host 头，不返回跨域访问（CORS）响应头 |
| 防止跨站伪造写入 | 写入请求的来源（Origin）必须与页面同源，并且内容类型必须是 JSON |
| 只开放必要的内容 | 只提供 `index.html` 和 `/api/*` 接口，审阅目录里的其他文件无法通过服务访问 |
| 不依赖第三方 Python 库 | 运行时只用 Python 标准库；字体核查会调用 `fc-list`（Windows 缺 `fc-list` 时回退读取 Windows 字体注册表）和 `pdffonts`，缺少工具时会给出安装提示 |
| 网络访问范围 | 审阅服务通过本机回环接口协调同机审阅。更新检查访问安装来源的 Git 远端，不上传审阅数据或遥测。页面嵌入本地图片和字体，阻止加载报告引用的外部资源 |
| 数据留在本地 | 批注和对照页都保存在审阅人指定的审阅目录；本机的审阅台账 `~/.annotation-everything/` 只记录审阅标识、目录路径和端口。隐私审阅只登记在保险箱内 |

隐私审阅存放在保险箱里，保险箱使用 macOS 的 AES-256 加密卷：

- **上锁时**：材料、批注、审阅名、标题和路径只以密文保存。审阅台账只记录保险箱预留的端口段。
- **解锁时**：对照页不读写 localStorage 和 sessionStorage，响应不写入浏览器缓存，标签页标题固定为「隐私审阅」。保险箱不显示在 Finder 侧栏，Spotlight 索引已关闭。
- **口令**：由审阅人在总览首页或终端输入，不写入日志、文件或钥匙串，也不经过 Agent。忘记口令后无法恢复。
- **不在保护范围内**：发往模型服务商的内容、Agent 宿主的会话记录、解锁期间本机其他程序的读取、外部程序打开文件留下的痕迹、SSD 上的残留数据。

检测到保险箱时，`ae.py uninstall --purge` 会拒绝清除审阅台账。完整的保护范围、限制和操作见[保险箱与隐私审阅说明](docs/vault-privacy.zh-CN.md)。

PR review 的全量验证包含 `serve.py check`，逐项检查以上约束；实现阶段不单独提前运行服务安全自检。

报告安全漏洞的方式见 [SECURITY.md](SECURITY.md)。

## 工作原理

### 整体架构

所有组件都在本机运行。浏览器只和本机服务通信；Agent 通过命令行读写同一个审阅目录；审阅台账只记录每份审阅的标识、目录和端口。

```mermaid
flowchart LR
    U(["审阅人"]) --> B["浏览器<br>对照页"]
    B <-->|"HTTP<br>仅 127.0.0.1"| SV["serve.py<br>本机服务"]
    SV <--> DIR[("审阅目录（每份审阅一个）<br>index.html：对照页<br>review.json：审阅标识、源文件与生成参数<br>notes.json、notes.jsonl：批注与操作日志<br>handoff.json：提交批次与处理状态<br>skills.json：技能目录与常驻技能<br>analysis/：只追加的分析问答事件")]
    NP["notes.py<br>批注命令行"] <--> DIR
    A(["Agent"]) <-->|"wait / show / analysis<br>resolve / done / analysis-writeback"| NP
    A -->|"按批注修改"| SRC["源材料<br>报告：逐页 HTML<br>讲稿：Markdown"]
    SRC --> BV["build_viewer.py<br>生成与重新生成对照页"] --> DIR
    L[("审阅台账<br>~/.annotation-everything/<br>审阅标识 → 审阅目录、专属端口")] -.-> SV
    L -.-> NP
```

### 一次改稿的完整流程

```mermaid
sequenceDiagram
    autonumber
    actor U as 审阅人
    participant P as 对照页（浏览器）
    participant S as 本机服务（127.0.0.1）
    participant A as Agent

    A->>S: 用 build_viewer.py 生成对照页，用 serve.py 启动服务
    A-->>S: 运行 notes.py wait，等待审阅人提交
    U->>P: 按页写批注：改写、引用、放置标点、框选区域
    P->>S: 每条批注自动保存到审阅目录
    U->>P: 点「交给 Agent 改稿」，可同时勾选全量勾稽
    S-->>A: 通知 Agent，并交付这一批批注
    A->>A: 按页修改报告和讲稿，重新生成对照页
    A->>S: 运行 notes.py resolve 逐条标为已处理，再运行 notes.py done 结束这一批
    S-->>P: 页面显示处理进度和处理记录
    A-->>S: 再次运行 notes.py wait，等待下一批
```

### 每一批的状态

每次点「交给 Agent 改稿」都会生成一个批次。不分两段处理时，批次从「处理中」直接变为「已处理」；选择先改后审时，初改完成后还要经过复核，或者由审阅人直接定稿。

```mermaid
stateDiagram-v2
    direction LR
    state "等待接收" as pending
    state "处理中（初改）" as claimed
    state "已初改·待复核" as drafted
    state "等待复核" as review
    state "复核中" as reviewing
    state "已处理" as done

    [*] --> pending: 审阅人点「交给 Agent 改稿」
    pending --> claimed: Agent 接收
    claimed --> done: 不分两段，处理完成
    claimed --> drafted: 初改完成，要求停在待复核
    claimed --> review: 初改完成，要求做到定稿
    drafted --> review: 审阅人请求复核
    drafted --> done: 审阅人直接定稿
    review --> reviewing: 复核方接收
    reviewing --> done: 复核完成，定稿
    done --> [*]
```

### 先改后审：初改与复核

复核方逐条给出结论：通过、自己直接再改，或者退回给审阅人决定。复核方不会把批注退回给初改方。

有可定稿的初改时，批注列表顶部显示「全部定稿」和条数。确认一次，即可定稿所属批次处于「已初改·待复核」或「等待复核」的初改；确认内容列出涉及的批次和跳过条数。「处理中」「复核中」的批次保持不变，包括打开确认后才被接收复核的批次。完成提示按服务端实际定稿、跳过的条数显示，并说明跳过原因。单条「定稿」和按批「直接定稿」继续可用。定稿由审阅人决定，Agent 没有批量定稿 CLI 命令。文件模式、服务未连接或旧服务会显示恢复方式；需要时更新技能、重启服务并刷新页面。

<p align="center"><img src="docs/assets/finalize-all.zh.png" alt="批注列表顶部的全部定稿按钮与可定稿初改条数" width="88%"></p>

```mermaid
flowchart LR
    S["一批批注"] --> D["初改<br>例如交给成本较低的模型"]
    D --> W{"审阅人的要求"}
    W -->|"停在待复核"| H["审阅人查看初改结果"]
    H -->|"请求复核"| RV
    H -->|"直接定稿"| F["已处理"]
    W -->|"做到定稿"| RV["复核<br>例如由能力更强的模型处理"]
    RV -->|"通过"| F
    RV -->|"复核方直接再改"| F
    RV -->|"退回给审阅人决定"| U["标出待审阅人决定的批注和原因"]
```

## 项目结构

```text
skill/annotation-everything/       技能本体，安装时复制除顶层 evals/ 外的运行时文件
├── SKILL.md                       中英文发现入口，按请求语言加载流程
├── LICENSE、NOTICE                 随技能副本分发的许可证与归属声明
├── references/
│   ├── protocol.md               共用安全、停止条件与协议约束
│   ├── workflow.zh-CN.md          中文操作流程
│   ├── workflow.en.md             英文操作流程
│   ├── analysis.zh-CN.md          分析轮次：接收、读取与写回
│   ├── analysis.en.md             英文分析轮次指引
│   ├── generation.zh-CN.md        中文生成范式、核验清单与记录契约
│   ├── generation.en.md           英文生成范式、核验清单与记录契约
│   ├── report-base.css            逐页 HTML 报告的基础样式
│   ├── agent-mechanisms.zh-CN.md  各 Agent 的等待、技能调用与分派机制
│   ├── agent-mechanisms.en.md     英文 Agent 机制对照
│   ├── receiver-binding.zh-CN.md  接收方身份、状态与显式交接
│   ├── receiver-binding.en.md     英文接收方绑定与交接
│   ├── word-native.{zh-CN,en}.md  Word 原页审阅的绑定、恢复与浏览器入口
│   ├── formats.md                 中文输入与输出格式
│   └── formats.en.md              英文输入与输出格式
├── locales/                       中英消息（zh-CN.json、en.json）和语言选择契约
├── word-taskpane/                 Word 加载项清单与任务窗格资源
├── scripts/
│   ├── build_viewer.py            生成对照页 index.html 和 review.json
│   ├── video_review.py            读取 MP4 时间基准并保存各版成片
│   ├── video_source.py            关联成片与源工程，记录审阅人的入口选择
│   ├── video_engines.py           发现合成并用工程引擎渲染选定入口
│   ├── docx_review.py             逐页渲染 DOCX，记录分页可信度与结构诊断，按段落重定位批注
│   ├── docx_edit.py               按批注字节级回写 DOCX，校验、备份与原子替换
│   ├── word_taskpane.py           Word 任务窗格的同源 HTTPS 连接与身份核对
│   ├── word_context.py            Word 选区提交、批次收回及说明与建议交回
│   ├── word_revisions.py          所选 Word 修订、逐项写入许可与原生回读
│   ├── pptx_reader.py             PPTX 包安全读取：OOXML 元素模型、能力矩阵与幻灯片身份
│   ├── pptx_report.py             PPTX 对照页构建，Poppler 渲染 LibreOffice 输出或外部 PDF，记录字体证据
│   ├── pptx_text.py               用可选的 Poppler GLib 和 pdfinfo 核对页面与字符位置
│   ├── pptx_powerpoint.py         用本机 PowerPoint 导出 PPTX 画面：容器内副本、按唯一名导出、失败时先关后删
│   ├── pptx_edit.py               回写 PPTX 文本、备注与白名单几何/样式：预检、快照与原子替换
│   ├── pptx_build.py              内置 PPTX 制作器：按 ae-pptx-deck/1 规格确定性写出可编辑文稿（版式、主题、章节、原生图表、备注）
│   ├── pptx_check.py              生成类 PPTX 的文件层检查：部件、关系、版式、图表结构与章节
│   ├── pptx_render.py             经可选 LibreOffice/poppler 把 PPTX 渲染成逐页 PNG，并写带哈希的渲染清单
│   ├── report_check.py            报告产物核验：确定规则、覆盖与交付判定
│   ├── report_freshness.py        输入指纹、受影响页与改稿复验依据
│   ├── i18n.py                    读取共享词典，并按所选语言插值；持进程级的界面语言状态（入口设置一次，各模块共用）；命令行共用的语言样板（取 --locale、翻译 argparse 报错、报告非法语言）
│   ├── update.py                  检查正式版本并更新技能副本
│   ├── content_manifest.py        记录技能副本的文件、目录和链接指纹
│   ├── viewer_template.html       对照页与审阅总览模板（服务模式和本地文件模式）
│   ├── serve.py                   本机服务：serve / status / stop / list / forget / check / overview
│   ├── review_overview.py         总览范围、报告摘要与归档标记
│   ├── review_save.py             目标审阅浏览器的保存回执
│   ├── review_stop.py             审阅级持久停止状态与各组件停止协调
│   ├── wakeup.py                  接收会话绑定；Codex 事件投递、回执、取消与去重
│   ├── listener.py                检查绑定会话的监听状态，协调等待进程接替
│   ├── notes.py                   批注命令行：wait / show / resolve / done / review 等
│   ├── notes_store.py             批注存储：原子写入、文件锁、操作日志
│   ├── analysis_store.py          分析存储：只追加事件、轮次推导与批注联动
│   ├── export_format.py           批注交换格式：带标记的 Markdown 文法与 JSON 备份
│   ├── ledger.py                  审阅台账：审阅标识、审阅目录和专属端口（含总览首页的保留端口）；服务状态文件与存活判断、复制目录判断
│   ├── vault.py                   macOS 保险箱的加密卷后端、生命周期与路径检查
│   ├── vault_reviews.py           隐私审阅的登记、查找、材料副本与上锁流程
│   ├── vault_daemon.py            保险箱闲置计时与自动上锁的守护进程
│   ├── vault_move.py              审阅移进、移出保险箱：复制校验、路径改写、转登记与回滚
│   ├── match.py                   在报告与讲稿之间查找对应句子
│   ├── skill_sources.py           发现本机的技能目录
│   ├── fsutil.py                  原子写入、文件锁和 CSP 脚本哈希的公共小工具
│   └── check_pptx_fonts.py        PPTX 与 PDF 字体核查
└── evals/                         技能评测用例，含生成、核验与改稿（仅供源码评测，不装入正式技能副本）
ae.py                             统一管理命令：install 安装技能副本，upgrade 手动升级，doctor 体检，repair 修复，uninstall 卸载，vault 管理 macOS 保险箱
verify.py                         统一验证入口：plan 解释范围，run 执行并记录，report 只读记录
verify_fix.py                     预览改动、校验独占范围与 Python 修复结果
verify_text.py                    受控文本分类、只读试行与逐项证据
verify_text_web.py                模板、窗格、脚本与文档检查
verify_text_config.py             配置、词典、工作流、Shell 与 Git 检查
verify_text_policy.py             规则启用、存量比对与复发判定
verify_selection.py               阶段选测与影子对照策略：版本化映射、保守回退与遗漏对照
verify_evidence.py                证据复用策略：同输入同环境且当前有效的通过记录跨阶段引用
verify_report.py                  持续效率报告、同环境分组、有界回顾与去重
verify_parallel.py                验证组内的有界进程调度；保留原资源锁与失败证据
host_isolation.py                 同机资源隔离协议：验证参与方按共享资源互斥的锁与声明
pyproject.toml                    锁定的 Ruff 配置（版本、py39 兼容目标、120 列行宽与规则集）
.git-blame-ignore-revs            git blame 默认忽略的提交列表（如全仓 Ruff 格式化提交）
fixtures/sample/                   合成样例（虚构数据）
fixtures/docx/                     合成 DOCX 样例、生成脚本与 Word 收件人保存件核对
fixtures/pptx/                     合成 PPTX 样例生成器（多页、跨 run 样式、备注、只读结构）
fixtures/video/                    可复现的 Remotion 与 HyperFrames 工程，含画面和声音变化
fixtures/show-baseline/            notes.py show 中英输出的逐字基线（合成数据）
fixtures/verify-doc-allowlist.json  文档门禁路径与依赖契约的合成数据
fixtures/verify-text-bytes.json    受保护的许可、快照与逐字基准清单
fixtures/external-report-skill/    合成外部生成技能，测试外部产物走同一验收
fixtures/external-report-skill-lite/ 合成外部生成技能的精简变体，验证缺依据时如实列为缺口
tests/                             单元测试和浏览器端到端测试
tests/test_report_alignment.py     初稿九维度对齐、信息密度与篇幅、视觉与任务导向导航契约
tests/test_build_integrity.py      构建与重建的输出保护、资源与定位
tests/report_inputs.py             合成核验记录和输入
tests/test_report_freshness.py     改稿后的核验失效、部分复查与恢复
tests/test_verify_text*.py         分类、专项试行与规则启用
tests/test_verify_fix.py           独占范围、写入保护与二次格式化
tests/test_grade_iteration.py      技能评测的执行证据、自动断言与待判分
tests/test_section_requirements.py 新建与重建时的板块检查、页面导航和兼容性
tests/test_docx_review.py          DOCX 渲染、分页、不可信输入与集成回归
tests/test_docx_anchor.py          DOCX 批注段落定位、重建重映射、show 与导出
tests/test_docx_edit.py            DOCX 回写、字节保留、写前闸门、失败恢复与命令行
tests/test_word_*.py               Word 绑定、提交、附带批注、修订恢复与收件人验收证据
tests/test_pptx_reader.py          PPTX 包读取、元素模型、能力矩阵与不可信输入
tests/test_pptx_build.py           内置 PPTX 制作器：deck 规格校验、可编辑包、主题/版式/图表/备注与确定性
tests/test_pptx_check.py           PPTX 文件层检查与合成反例（关系缺失、图表结构、证据陈旧）
tests/test_pptx_render.py          假工具下的渲染探测：缺失诊断与清单哈希绑定
tests/test_report_check_deliverables.py  额外交付判定：哈希绑定、页面覆盖、跨格式一致性与实测披露
tests/test_pptx_report.py          PPTX 页名、画面来源、重建提示、字体证据与格式路由
tests/test_pptx_powerpoint.py      PowerPoint 导出协议、失败清理、来源切换、发现提示与重建复用（假 osascript）
tests/test_build_commit.py         构建提交保护：提交点前失败或 Ctrl+C 时恢复对照页、清单与导出缓存，批注不动
tests/test_pptx_annotations.py     PPTX 幻灯片定位：存储契约与整页/元素/文本/点/区域字段
tests/test_pptx_remap.py           PPTX 重建重映射、批注交换与演讲者备注处理
tests/test_pptx_edit.py            PPTX 文本与备注回写、字节保留、写前闸门与命令行
tests/test_pptx_ops.py             PPTX 白名单几何/样式回写、拒绝矩阵与自动警告
tests/test_prune.py                失效台账批量清理、元数据归属保护、命令行与总览接口
tests/e2e_waits.py                  浏览器条件等待：有界轮询、事件等待与场景级超时诊断
tests/e2e_scenarios.py              浏览器场景注册表与选择调度（无浏览器依赖）
tests/e2e_servers.py                端到端测试的服务起停与中断后的兜底清理
tools/
├── setup-dev.sh                   启用仓库自带的 git 钩子并配置 blame.ignoreRevsFile
├── collect_verify_history.py      只读 GitHub 上已有的验证构件与合并事件，不启动测试
├── grade_iteration.py             分列技能评测执行与断言结果，写入 grading.json
├── verify_pptx_powerpoint.py      macOS PowerPoint 手动真机验收（合成稿，非 macOS 跳过，见 docs/verify/real-machine-acceptance.md）
├── text-web/                      Web 试行解析器和锁定依赖，仅开发与 CI 使用
├── release.py                     CI 通过后打版本标签、补全 Release 并关闭里程碑
└── git-hooks/                     拒绝在 main 上提交、推送到 main、删除 main
.github/                           CI、issue 模板和 PR 模板
.github/workflows/text-trial.yml   独立文本试行与脱敏构件
docs/                              架构决策记录（ADR）、Agent 协作约定、README 配图
docs/verify/                       验证记录字段契约、统一入口接入说明与浏览器场景注册
docs/verify/quality-matrix.md      验收场景、检查编号、入口与待验范围
docs/verify/text-baseline.json     首次只读盘点存量
LICENSE、NOTICE                    Apache-2.0 许可证与归属声明
SECURITY.md                        漏洞报告方式与安全范围
GLOSSARY.md                        术语表
```

## 开发

克隆后运行 `tools/setup-dev.sh` 启用 Git 钩子，并将 `.git-blame-ignore-revs` 加入仓库的 blame 配置。重复运行会保留其他忽略清单。Windows 环境缺少 Bash 时，在仓库根目录用 PowerShell 执行以下命令。

```powershell
git config core.hooksPath tools/git-hooks
git config --local --replace-all blame.ignoreRevsFile .git-blame-ignore-revs '^[.]git-blame-ignore-revs$'
```

关联工作树共享这项配置。切换到缺少清单的旧版本后，可在该工作树运行 `git blame --no-ignore-revs-file -- verify.py` 查看完整归属。要查看指定提交中的某一行，可用同一个选项，例如 `git blame --no-ignore-revs-file -L 622,622 41ec733e -- verify.py`。

实现阶段只做直接相关的快速单元（首反馈目标 60 秒）、Lint 和格式检查，开 PR 后交接。用户发起 PR review 后，审查者在最新提交完成全量审查和适用的本地验收。参见[质量门禁验收索引](docs/verify/quality-matrix.md)。

`protect-main` 要求 GitHub Actions 的 `单元测试与服务安全自检（Python 3.12）` 和 `Lint 静态检查`（`verify-lint` 构件）两项成功。合并前按[生效规则和回读步骤](docs/verify/github-checks.md)核对 PR 源提交与 CI 检出。文本试行独立报告。Windows 与 Python 3.9 CI 已暂停，Ruff 兼容目标为 `py39`。Windows 的 `browser` 检查（`tests/e2e_browser.py`，默认 `chrome`，支持 `AE_E2E_BROWSER_CHANNEL=msedge` 验证 Edge）与真实宿主 Agent 交互验收在真实 Windows 11 桌面完成。

Lint 与格式检查使用 `pyproject.toml` 锁定的 Ruff `0.17.5`。先运行 `python3 verify.py plan --group lint --phase development`。如果「本次将执行」只列出 `lint`，运行 `python3 verify.py run --group lint --phase development` 执行全仓只读检查并记录结果。如果效率守卫加入了产品测试，将本次扩大的检查移交 PR review。

计划和验证记录中的复现命令为 `python3 verify.py _lint-runner`。它依次执行 `ruff check .` 和 `ruff format --check .`，任一项失败时返回 `1`。用 `python3 verify.py report --run <ID>` 核对两步的启动状态、退出码和耗时。uv 缓存权限受限时可用临时缓存自动重试一次，持续受阻的步骤保持待验。按[安全修复流程](docs/verify/text-policy.md)仅处理本次独占且能证明等价的改动。混合编辑只提示，修复后复核差异并重跑检查。`git diff --check` 单列为空白检查。运行时只使用 Python 标准库，类型检查仍未配置。快速检查范围、纯文档改动、慢项移交及证据要求见 [AGENTS.md](AGENTS.md#开发与-pr-review) 与[验证接入说明](docs/verify/onboarding.md)。

独立试行前，按 [Web](docs/verify/text-web.md) 与[配置检查](docs/verify/text-config.md)准备开发工具。Web 依赖使用 `npm ci --ignore-scripts --no-audit --no-fund --prefix tools/text-web`。仅当 `python3 verify.py plan --group text-trial --phase development` 只列出该组时才单独执行。查看 [text-trial.json 的覆盖与诊断](docs/verify/text-trial.md)。使用 AE 无需安装试行工具。

```bash
python3 verify.py plan                                            # 统一验证入口：解释将执行哪些组与命令
python3 verify.py plan --phase development                        # 只读建议；全量回退要求移交 PR review
python3 verify.py run unit-related tests/test_i18n.py --phase development --timeout 60 # 快速单元示例；按改动选择用例 / 类
python3 verify.py plan --group lint --phase development           # 先查看「本次将执行」
python3 verify.py run --group lint --phase development            # 只在计划仅列出 lint 时执行
python3 verify.py _lint-runner                                    # 计划与记录中的复现命令：依次执行 ruff check 与 ruff format --check
git diff --check                                                 # 空白检查（单列于 Ruff lint / 格式化之外）
python3 verify.py run --group all --phase pr --pr <编号>           # 用户发起 PR review 后：完整验收
AE_VERIFY_SERIAL=1 python3 verify.py run --group all --phase pr    # PR review 串行回退；保留全部验证范围
python3 verify.py run --group all --phase pr --no-reuse            # PR review 独立复测：全部实际执行
python3 verify.py report --latest                                 # 只读最近一次记录，不启动测试
python3 verify.py report --efficiency                             # 只读已有记录的持续效率报告
python3 verify.py report --efficiency --rebuild                   # 重建投影与增量回顾，不启动测试
python3 -m unittest discover tests                               # PR review 直接诊断：完整单元（只用标准库）
uv run --no-project --with playwright python tests/e2e_browser.py   # PR review 直接诊断：浏览器（使用本机的 Google Chrome）
python3 skill/annotation-everything/scripts/serve.py check          # PR review 直接诊断：服务安全自检
python3 ae.py install                                               # 同步到 ~/.claude/skills/
uv run --no-project --with playwright python tests/e2e_browser.py --list            # 浏览器场景清单（ID、行为、fixture、隔离）
uv run --no-project --with playwright python tests/e2e_browser.py --only skill-i18n # 只跑选定的浏览器场景（逗号分隔、去重；--delivery-only 等旧参数保留为别名）
```

验证记录保留提交、基线、完整输入指纹、环境和逐用例耗时。报告保留原结果，另列当前证据是否有效。仅当全部有效差异限于双语 README 和 `docs/assets/`、基线和内置策略可信且没有回退或守卫扩项时，`run --group all --phase pr` 才可将本地产品组记为 `not_applicable`。其他 PR 实际执行全量。CI 与 Lint 始终要验。空集合与全跳过均返回 1。

完整单元、完整浏览器与敏感模块直跑在同一台机器上共享资源锁，跨 worktree 和独立检出生效。锁等待与持锁分别计时，等待超时保留未完成。纯逻辑组不受影响。验收服务自检时对照逐条结果、汇总和退出码。详见[同机资源隔离协议](docs/verify/isolation.md)。

验证组内部最多使用 3 个独立进程。敏感单元模块、执行器测试和未分类的新模块仍在原验证进程串行执行，只有显式允许的模块才并行；完整浏览器场景分别使用独立浏览器、合成 HOME、台账与技能目录。整组继续持有原有资源锁，不会与其他工作区的敏感验证重叠。`AE_VERIFY_SERIAL=1` 恢复串行；执行方式进入环境记录，失败与未完成结果不会被后续成功覆盖。边界与回退见 [docs/verify/parallel-execution.md](docs/verify/parallel-execution.md)。

阶段选测与影子对照默认开启：`run` 依据版本化的映射（`verify_selection.py`）记录「当前改动建议跑什么」，除符合内置文档允许列表的 PR 豁免外，实际执行仍是请求的组；结束时把建议范围与实际结果并列对照，完整检查发现而建议范围没覆盖的失败保留为候选遗漏并归因。未知路径、坏基线、损坏规则、测试清单缺口和策略自身变化一律建议回退完整检查并解释原因。CLI 的 `issue` 标签用于需求阶段，不自动启动测试；issue 实现用 `development` 记录快速单元，全量回退要求移交 PR review。若效率守卫要求扩大实际范围，快速阶段只读计划，不绕过守卫。策略、回退情形与对照样本见 [docs/verify/selection-strategy.md](docs/verify/selection-strategy.md)。

同一工作会话内，`issue`、`development`、`review` 和 `manual` 阶段可引用 24 小时内的有效证据。复用要求基线、输入指纹、环境与策略版本一致，且原检查覆盖本次范围。仅产品测试可按内置策略忽略允许列表内的文档差异，Lint 始终要求完整指纹一致。只保存会话标识摘要，依次采用 `AE_VERIFY_SESSION`、`CODEX_THREAD_ID`、`CLAUDE_SESSION_ID`。终端设置见[接入说明](docs/verify/onboarding.md)。

无法确认会话、依赖宿主状态、点名类或用例的补测以及 `pr`、`ci` 门禁均不复用。报告列出引用来源、范围和理由，引用不重复计数。来源损坏、过期或失效时，相应证据与影子结论同步失效。`--no-reuse` 强制实际执行。

持续效率报告：自动更新耗时、重复执行、证据引用与失败候选；只读历史用 `python3 verify.py report --efficiency`，重建衍生归档用 `--rebuild`，不启动产品测试。比较、周期回顾、CI 缺口与策略维护见 [docs/verify/efficiency.md](docs/verify/efficiency.md)。工程提效的覆盖对照、性能样本和合成原始证据见[总验收记录](docs/verify/final-acceptance.md)。

浏览器端到端测试按场景注册执行：无参数跑全部注册场景；`--list` 列出场景清单，`--only 场景1,场景2` 去重后只跑目标场景及其声明的准备步骤，未知、空或冲突的选择在启动浏览器前报错。场景注册表、旧参数别名与新增场景的接入规则见 [docs/verify/browser-scenarios.md](docs/verify/browser-scenarios.md)。

浏览器等待按待验证的行为观察 DOM、文件状态、网络事件或服务修订，并在超时时记录场景、条件和最后状态。必要的固定观察窗口、行为对照和性能证据见 [docs/verify/browser-waits.md](docs/verify/browser-waits.md)。

- 测试会把审阅台账放到临时目录（环境变量 `AE_HOME`）。手动试用或运行技能评测时，也建议先执行 `export AE_HOME=$(mktemp -d)`，避免临时审阅登记进本机真实的台账，或占用真实审阅的专属端口。
- 验收产物可用 `AE_DELIVERY_ARTIFACTS` 指向 `skill/annotation-everything-workspace/` 下的目录，保留合成源材料、命令输出、批次状态、离线导出和截图。具体命令与评测边界见[交付验收记录](docs/locale-delivery.zh-CN.md)。
- `main` 只通过 PR 的 squash 合并更新：从 issue 开分支，PR 正文写 `Closes #编号`，全量审查、验证及 CI 通过后合并，issue 随合并自动关闭。完整流程见 [AGENTS.md](AGENTS.md)「分支、issue 与 PR」。
- 仓库中只放合成样例。真实材料、批注和审阅目录一律不放进仓库，也不放进技能目录。
- 术语以 [GLOSSARY.md](GLOSSARY.md) 为准；架构决策记录见 [docs/adr/](docs/adr/)；协作约定见 [AGENTS.md](AGENTS.md)。

## 许可证

本项目按 [Apache License 2.0](LICENSE)（`Apache-2.0`）授权。再分发或改编时，请保留许可证、版权声明和 [NOTICE](NOTICE) 中的归属声明。

# 输入与输出格式

[English format reference](formats.en.md) · [中文操作流程](workflow.zh-CN.md) · [共用安全与协议约束](protocol.md)

本页讲已有报告、讲稿与审阅数据的格式。**从原始材料生成新报告**时，先读[报告生成：默认范式](generation.zh-CN.md)；新报告随附的核验记录（schema `ae-report-record/1`，存为报告旁的 `report-record.json`）与公开核验入口 `scripts/report_check.py` 的字段契约以那份指引为准，已有报告没有记录时直接审阅、不需要补建。

## 报告 HTML

逐页一个 `section`，`class` 含 `page`，带页码与唯一键；版面按 1280×720 设计（对照页按这个尺寸缩放）：

```html
<!doctype html><html><head><title>示例报告</title>
<style>.page{width:1280px;height:720px;padding:56px}</style></head><body>
<section class="page" data-page="1" data-key="cover" id="page-cover"><h1>封面</h1></section>
<section class="page" data-page="2" data-key="toc" id="page-toc">
  <a class="toc-row" href="#page-sum" data-range-start="sum" data-range-end="rev">
    <span class="toc-label">开篇</span><span class="toc-title">结论与收入</span></a>
</section>
<section class="page" data-page="3" data-key="sum" id="page-sum"><h2>结论</h2>…</section>
<section class="page" data-page="4" data-key="rev" id="page-rev"><h2>收入</h2>…</section>
</body></html>
```

- 所有 `<style>` 和本地 `<link rel="stylesheet">` 按出现顺序收进对照页（Shadow DOM 隔离，不影响外壳；注释掉的不算）；样式里的 `:root`、`html` 改写成 `:host`，`body` 改写成页面舞台：变量、文字、颜色、背景照常生效，`body` 上的布局属性（padding、flex、grid、min-height 等）会被复位，免得幻灯片被挤偏；`html` 上的字号会搬到外层，`rem` 照常。`vw`/`vh` 与 `@media` 按浏览器窗口而不是幻灯片计算，依赖它们的版式可能和单独打开时不同。`<script>` 与内联事件（`onclick` 等）不执行。
- 本地相对路径的图片、字体、音视频（`src`、`srcset`、`poster`、CSS `url()`）会内联成 data URI，单个上限 10 MB；只收报告所在目录之内的文件（`--asset-root` 可放宽），其他类型或目录外的文件跳过并警告；外链（http/https）不加载，生成时打印警告。
- section 可以嵌套别的 section（卡片等），按层级识别；class 必须含独立的 `page`（`page-wrapper` 之类不算页）。页码重复或不是整数会报错。
- 页内链接写 `href="#page-<key>"` 时，在对照页里点击会跳到那一页（同时支持 `data-page-ref="<key>"` 兜底）；顶栏另带「返回上一浏览页」控件，作为报告显式双向返回链接的补充（不替代结论与证据页之间的显式 `<a href="#page-<key>">` 返回链接）。
- 补充页在 `<section class="page" ...>` 上标 `data-kind="supplement"`；是否计入篇幅约束由 `report-record.json` 的 `request.lengthSpec.includeSupplements` 决定。
- 板块导航推断规则：取带 `data-range-start` / `data-range-end`（值为页面键）的链接；有 `.toc-label` 的链接时只取这些主条目；嵌套在别的范围里的子范围不进导航条。`--rebuild` 在页面重排后按当前页面键重新推断范围。
- 缺 `data-key` 时用 `id` 去掉 `page-` 前缀，再不行用 `p<页码>`。没有讲稿时，页标题取该页第一个 h1–h3。

构建前检查页码和键。重复键会列出冲突页并拒绝替换。请在生成初稿时分配唯一且稳定的语义键，重建时沿用原键。只有在获得授权后才能修改已有报告或讲稿。输出请选择独立的空目录或对应审阅目录。重建会核对对照页和清单的审阅标识、页序、键和板块，结构错误或声明的检查未满足时保留旧版。

缺少锚点、导航范围倒置或资源未打包时，可以继续安全审阅。交付前请核对提示中的页面、目标键与资源路径，修复断链，补齐必要资源，重建并复核画面。全局样式问题可能影响所有页面。

不是这种结构的材料（PPT、PDF、普通网页；Word 文档见下一节）：先转成逐页 section 结构再用本 skill（例如每页一张图片放进 section，也能在上面标注）。

PPTX 转图前，运行 `python3 $S/check_pptx_fonts.py 原始.pptx`。检查器读取幻灯片、母版、布局和主题中的字体声明，并用本机 `fc-list` 枚举字体（Windows 缺少 `fc-list` 时改读系统字体注册表）；不会解压或修改原文件。转出 PDF 后，运行 `python3 $S/check_pptx_fonts.py 原始.pptx --pdf 转换后.pdf`，用 `pdffonts` 列出字体名称及 `emb`（是否嵌入）、`sub`（是否子集）等证据。退出码 0 表示本次检查没有发现差异，1 表示有待核查或未知项，2 表示输入或所需工具出错。未检出仅表示这次枚举没找到，主题字体可能未被使用；主题里按文字脚本列出的备选字体（`<a:font script=…>`）单独汇总，不计入未检出，中日韩文字或阿拉伯、希伯来、南亚等文字没有显式指定对应的东亚或复杂文种字体时记为未知；别名、样式名、混合回退、轮廓化文字或图片可能无法按名称对应，名称一致也不能证明逐字形渲染正确。缺少 `fc-list`（或 Windows 字体注册表）或 `pdffonts` 时按提示安装工具（如 fontconfig、poppler）或人工核对，不要把未知当成通过；缺少这些可选工具不会阻断基础 HTML 与 DOCX 审阅。补齐字体并重新转换后，逐页检查换行、间距和遮挡。

## Word 文档（DOCX）

`--report` 也可以直接给 `.docx`，不用先转成逐页 HTML：

```bash
python3 $S/build_viewer.py --report 合同.docx --out 合同-review --name "采购合同"
```

- **分页**：按 Word 保存时写下的渲染分页（`w:lastRenderedPageBreak`）、硬分页符、段前分页和分节符切页。页面尺寸、方向和页边距取自各节设置，A4 纵向就按 794×1123 像素显示，不改成横向舞台；内容比页高时页面向下延伸，不截断。对照页按页宽适配，可纵向滚动。
- **分页可信度**：生成器、`review.json`（`docx.pagination`）和对照页横幅都会标明分页可信度。

  | 值 | 含义 | 处理 |
  |---|---|---|
  | `verified` | 有渲染分页，页数与 `docProps/app.xml` 记录的一致 | 可视为 Word 原分页 |
  | `unverified` | 有渲染分页，但页数对不上或没有记录 | 分页可能已过期；用 Word 打开另存一次后重建 |
  | `estimated` | 文档没有渲染分页（python-docx、部分在线工具导出） | 只按显式分页符切，页码不是 Word 页码；用 Word 或 WPS 另存一次后重建 |

  不提供「原页图像」只读模式。
- **定位**：正文段落带 `data-docx-p`（`document.xml` 里 `w:p` 的文档顺序编号）和 `data-docx-pid`（`w14:paraId`），文字运行带 `data-docx-r`。页面键优先取页首段落的 paraId（从段落中间开始的页加 `~c`），没有 paraId 时取页首正文的摘要；正文段落另带 `data-docx-d`（段落文本摘要：保留空白的完整正文 SHA-1 前 12 位），跨页段落的续片带 `data-docx-o`（这一片在段落里的起始字符偏移）。页眉页脚、文本框和续表重复的表头不带定位。
- **批注定位**：在报告上引用文字、放点或框选时，批注写入带版本号的 `docx` 字段（见下文 `notes.json`），记录所在段落的 paraId、段落序号、文本摘要和选区在段落内的字符偏移。浏览器拿不到 Shadow DOM 里的选区时（非 Chromium），页面在当前页按文本反查：只有一个段落含这段文字才写定位，并把来源记为 `text`。重建时先按段落找回批注现在所在的页，同步 `page`、`key`、`title`：paraId 在文档里唯一时用它；没有 paraId、paraId 重复或已不存在时，用段落序号与文本摘要互证（摘要唯一即认定，摘要有多处相同时要求序号也一致），并在生成器输出里说明。跨段引用和框选会同时核对起点与终点，并同步两端段落序号。任一端找不到、无法确认或顺序倒置时标 `orphan`，页码与旧指纹不动；用户在页面上确认归属或把批注挪到别的页后，这条批注的 `docx` 定位随之去掉，之后按页面键处理。文本摘要保留空白，纯分页重排不影响摘要；文字或空白被编辑后，只有唯一 paraId 仍能确认段落身份。单页段落保留 `changed` 和旧指纹；改动段落跨页时无法证明旧偏移所在的片段，标 `orphan`，不按旧偏移挪页。缺少唯一 paraId 时，文本编辑导致摘要不匹配也保留待确认状态。页面键只用于没有段落定位的批注。`review.json` 的 `docx.fingerprint` 记录源文件的 SHA-256；批注的 `docx.fp` 与它相同，表示定位已按当前版本核对。
- **回写**：`docx_edit.py apply 审阅目录 --batch N` 或重复 `--id ID` 回写未处理的报告侧快捷删除／替换；自由批注用 `replace 审阅目录 --paragraph N --from 原文 --to 新文`，段落序号从 0 开始。paraId、序号与文本摘要相互核对，原文先精确匹配，再忽略空白差异；重复文字要求选区偏移能唯一确认。跨运行修改保留运行格式；跨段、制表符、符号及换行结构不自动回写。选中只读结构、无可靠定位或跨段范围时，快捷修改仍记录为批注并说明限制。
  - 只重写目标段落中实际变化的 `w:t`；保留其他 XML 字节、ZIP 其他成员的本地头／压缩流／描述符，中央目录仅调整必需的偏移。支持 UTF-8、BOM、命名空间前缀变化、实体、CDATA 和空文本元素；UTF-16、ZIP64／分卷等不支持的包结构明确拒绝。包大小上限 256 MiB，XML 部件上限 64 MiB，解压后成员合计上限 512 MiB。
  - 默认原地写入：先保存 0600 的二进制备份，再将新包写入同目录临时文件并 fsync；重开检查 XML、段落数、预期文本及所有成员 CRC，提交前再次核对源指纹与 Word 锁文件，通过后才 `os.replace`。失败不替换原件，已生成备份保留。备份位置为 `.snapshots/batch-N/docx-writeback/`；未指定批次时 N 为 0。
  - 写前拒绝 Word 锁文件（`~$`）、源文件被 Office/WPS 或系统预览占用（Windows 共享冲突同样拒写，保留原文件、批注与已生成备份；关闭占用后重试并重新核对源指纹与定位）、与 `review.json` 不同的源指纹、数字签名、编辑保护及修订模式。只有修订模式可用 `--allow-untracked` 显式放行，并提示「AE 写入的是不留痕改动」；原生修订段落仍只读。其余拒绝原因按提示在 Word 中处理并重建，不提供强制覆盖。
  - `--dry-run` 只预演；`--output 新路径` 写到尚不存在的新文件并保留源文件；`--locale zh-CN|en` 选择命令行语言。回写不会改变批注状态或刷新指纹，成功后须重建、核对结果并记录处理状态，详见[改稿流程](workflow.zh-CN.md)。`notes.py` 的二进制快照与按页文本 diff 同样适用。
- **不支持**：旧版二进制 `.doc`、加密文档、Strict Open XML 会直接报错并说明处理办法，不按文本读取。DOCX 按不可信输入处理：颜色、字体名写进样式前会校验，XML 部件限制大小并拒绝 DTD。

支持矩阵（生成器只列出「近似」「占位」「不显示」或段落只读的结构，并给出所在页；对照页「查看限制清单」同样列出）：

| 结构 | 显示 | 所在段落能否回写 |
|---|---|---|
| 正文、高亮、删除线、加粗倾斜下划线、字号颜色 | 原样 | 能 |
| 表格（列宽、合并单元格、底纹、边框、重复表头） | 近似：表样式的条件格式不还原；跨页行按分页标记切开 | 能 |
| 列表编号 | 近似：按 Word 规则计算，不可选中 | 能（编号本身不回写） |
| 页眉页脚 | 近似：按节、首页和奇偶页显示；PAGE / NUMPAGES / SECTIONPAGES 按实际页码 | 不适用 |
| 图片 | 近似：按原尺寸内联，同一张图只内联一次；超过 10 MB 显示占位 | 不适用 |
| 浮动图片、形状 | 近似：显示在锚点处，位置不保真 | 不适用 |
| Word 原生修订（插入、删除、移动、表格行列修订） | 近似：插入绿色下划线、删除红色删除线，不接受也不拒绝 | 不能 |
| 格式修订 | 近似：只显示修改后的格式 | 不能 |
| Word 批注 | 占位：`[W编号]` 标记加悬停文字，范围加底色；不导入为 AE 批注 | 能 |
| 文本框 | 近似：在锚点处以虚线框内联显示 | 不能（也不能定位） |
| 域（目录、日期、交叉引用等） | 近似：显示 Word 保存的结果 | 不能 |
| 脚注、尾注 | 占位：只显示引用标记 | 不适用 |
| 公式 | 近似：按纯文字显示 | 不能 |
| 内容控件 | 近似：显示其中内容 | 不能 |
| 隐藏文字 | 不显示（与 Word 默认一致） | 不能 |
| 嵌入对象（OLE）、外链图片、不支持的图片格式 | 占位 | 不能 |
| 分栏 | 近似：按单栏显示 | 不适用 |
| 未识别结构 | 不显示，诊断里列出元素名 | 不能 |

`review.json` 里 `format` 为 `{"report": "docx", "version": 1}`。版本高于当前安装能处理的版本时，`--rebuild`、`serve.py` 和 `notes.py` 都会明确报错，不按普通文本读取。旧审阅没有 `format` 字段，仍按逐页 HTML 处理。

## 视频 MP4 与成片版本

`--report` 直接接受本地 `.mp4`（不接受讲稿输入）：

```bash
python3 $S/build_viewer.py --report 成片.mp4 --out 成片-review --name "合成短片"
```

- 构建只读标准库能确认的 MP4 元数据：恰好一条视频轨、实际画面宽高、恒定帧率、媒体时长与样本表。缺少这些证据、可变帧时长或认不出容器时明确报错，不猜测帧率，也不把文本预览冒充视频审阅。
- 带编辑列表的 MP4 按实际播放区间登记时长和帧数。支持从呈现帧边界开始的单段原速剪辑。多段、空片段、停帧、变速或越界的剪辑会在登记前报错。
- 首版登记 `V1`：原文件按字节复制为审阅内私有 `media/v1.mp4`（0600），清单记录 SHA-256、宽高、时长、fps 与帧时间基准。此后原输出文件被覆盖不影响已登记版本；`--rebuild` 只读私有副本，不迁移或改写视频批注。
- `review.json` 写 `format: {"report": "video", "version": 1}` 与 `video.currentVersionId` / `versions[]`。版本高于当前安装能处理的版本时，各入口明确报错。
- 视频批注的兼容 `page` 固定为 1；真实位置在 `notes.json` 的 `video` 字段（见下文）。尚未关联源工程时，对照页说明先批成片，改源提交要等后续关联 Remotion / HyperFrames 工程。
- 媒体只经本机服务读取：`GET /api/video/versions` 与 `GET /api/video/versions/<versionId>` 返回登记元数据（不含私有路径），`GET/HEAD /api/video/<reviewId>/versions/<versionId>/media` 返回该版本字节并支持单个 `Range: bytes=…`。未登记版本、任意 path 参数、跨审阅路径、`..`、绝对路径或 `media/` 内符号链接一律 404；Host、同源 Origin、无 CORS 与「只暴露 index.html 及 /api/*」边界不变。
- 页面和接收端使用版本元数据中的 `url` 读取成片。升级前保存的无审阅标识媒体链接会返回 404。可重新打开审阅获取新链接，旧版静态页面可用 `--rebuild` 更新。
- 先批 MP4 时，在「关联源工程」填写引擎、本机工程根目录和入口。对于 Remotion 和 HyperFrames，服务先静态核对入口和候选成片。只有一个可识别的入口和一份候选成片时，服务检查成片的媒体参数、SHA-256 和修改时间，再从本机台账核对该工程、入口、当前源输入和成片的渲染凭据。全部相符后，页面直接关联工程（`match=verified`）。
- 待确认时，页面列出原片和工程现存成片的尺寸、帧率、帧数、时长及差异。参数一致时，文件内容不同、成片早于源文件修改、缺少渲染凭据也会要求核对。每个候选入口展示能从声明读到的参数，其余标为「未知」。
- 填写的 Remotion 入口与静态声明不符时，页面同时列出可见入口和手填项。动态入口可先在工程环境运行 `video_engines.py inspect PROJECT` 核对，再在页面确认。页面按所选入口记为 `match=confirmed`，将关联保存在 `review.json` 的 `video.sourceProject`。原批注可继续回看原版。接口为 `GET/POST /api/video/source-project` 与 `POST /api/video/source-project/confirm`。确认请求携带所见提议的 `proposalRevision`。提议被替换时服务返回 409，审阅人需查看新提议后确认。
- `notes.py show` 和 `notes.py wait` 的人读输出列出改稿的源工程根目录、引擎和入口，审阅目录内的成片标为复核材料。未绑定工程时，输出提示先关联并确认入口。
- 视频首次提交时，弹窗默认勾选可提交的批注。每次提交都带显式的 `noteIds` 和唯一的操作标识 `submitId`。服务需要已确认的源工程和有效的接收会话绑定。页面会说明缺少的条件，并保留勾选。
- 提交时固定所选批注的原话、位置、版本证据、既有复核记录、工程入口和批次附言。同一 `submitId` 重试会返回原批次的 `seq` 和 `status`。页面提示这批是否仍在等待接收、已被领取或已经收尾，即使已有更新的批次也能核对原提交。另一次显式提交可交付其他批注，仍在途的条目须先完成当前批次。服务通过 `video-handoff-snapshot` 声明支持这份快照。旧服务仍可按原约定办理文档批次。
- 领取负载自含范围：绑定会话 `notes.py claim` 的 JSON 带 `reviewId`、`seq`、`noteIds`、`userMessage`，以及每条批注的 `materials[]`（`noteId`、`text`、可选 `quote`、`video` 定位〔版本、帧或半开区间、时间基准、可选点/框〕、`media`〔相对 URL、审阅内私有路径、SHA-256；本机服务在线时另有绝对 URL〕，及已有的 `videoReview` 历史）；已绑定源工程时另有 `sourceProject`（引擎、工程根、入口、对准的成片版本），并带 `video` 公开版本清单。`notes.py wait` 的人读输出带同样的源工程行，未选中的批注不出现，不需要再读 `show --batch` 才拿到范围。
- 多版本成片、原批注回执与人工验收门禁（#195）：
  - `notes.py video-receipt 审阅目录 [--seq N] [--review-id ID] [--receipt 文件|-] [--movie 新成片.mp4] [--receipt-id ID] [--render-error 原因] [--summary 说明] [--no-finish] [--by 角色] [--json]` 在原批注下写回本轮回执。新成片在台账元数据锁内先经 0600 临时文件落盘并校验（恒定帧率、单视频轨、有效宽高与时长）再原子移入 `media/v{N}.mp4`，追加进 `review.json` 的 `video.versions[]` 并更新 `currentVersionId` 与清除 `lastFailure`（绝不覆盖已有 `V1` 或泄露本机路径）；渲染失败或新成片不可播放时在 `video.lastFailure` / `video.failures[]` 记账并保留上一有效版本。若登记进程意外退出，下次在同一审阅登记成片或恢复发布时，会在元数据锁内清理 AE 私有目录 `media/.ae-staging/` 中的复制槽。审阅目录中已有的其他临时文件由其创建方管理。
  - `--render-error` 可带引擎原始输出。私有 `review.json` 的 `video.failures[]` 保存原文，本机 `notes.py show` 显示最近一次失败原因。静态 `index.html`、公开版本清单和单版接口使用 `lastFailure.stage` 或 `playbackFailure.stage` 生成所选语言的摘要。`render`、`probe` 和 `decode` 分别表示渲染、媒体探测和浏览器解码失败。未知阶段显示「新版成片暂不可用」。实时批注、逐条处理痕迹和批次回执中的同一诊断也显示阶段摘要。接收会话逐条另写的未处理说明、审阅人的意见及答复保留原文。已有失败记录在重建和查询时沿用此约定。
  - 删除已提交的批注时，处理记录会在原批次记下撤回。其余条目都有回执或人工决定后，接收会话即可收尾。旧版视频批次若停在 Agent 复核阶段，可在对照页选择「恢复视频审阅」。能确认原领取身份时由原会话继续补交，已交齐的初改交回审阅人。无法确认原领取身份时，处理记录列出需重新勾选的遗漏 ID。
  - 一份审阅中，每次交回结果都使用不同的 `receiptId`。同一次操作重试时沿用原标识，返回已登记的回执。省略 `--seq` 时，已知标识按原批次处理，新标识使用唯一已领取的批次。同时有多个已领取批次，或旧记录归属不明确时，核对处理记录并用 `--seq` 指定原批次。指定批次须与回执的既有记录相符。
  - 交回新成片时，默认沿用提交快照中的当前版，或同批上一次可用的成片。若另一批已发布新版，接收方须在当前版上重新渲染，再用新的 `receiptId` 补交，并在回执 JSON 对象顶层填写 `baseVersionId`，例如 `"baseVersionId": "V3"`。渲染或探测失败只在批次接受回执后记入失败历史。
  - 原定位保存在 `video`，每轮回执追加到 `videoReview.history[]`。`fixed` 和 `deleted` 要进入 `pending_review`，须提供本批成功登记的改后版本、改动说明，以及该版本范围内的目标位置。原批注是时间段时，新位置须给出可播放区间或剪口上下文。仅回报一帧会标为缺证据，审阅人可补齐范围。删除镜头需要带前后文的 `cut`。分次交回加 `--no-finish` 保持批次处理中，并预先提供 `--receipt-id` 或回执 JSON 顶层的 `receiptId`。若输出丢失，原样重试只登记一次。交回其余结果时换用新标识，最后一次省略 `--no-finish` 收尾。缺目标、提问、待定位和渲染失败分别显示为 `missing_evidence`、`needs_reply`、`needs_relocate` 和 `failed`。
  - 接收会话通过 `video-receipt` 交回证据。页面单条或成组通过前，浏览器按各条批注的原位置和新版目标位置实际解码，服务核对所见证据修订、批次、说明和登记媒体。旧证据须重新打开。若浏览器报告新版解码失败或格式不支持，带 `video-decode-feedback` 能力的服务通过同源 `POST /api/video/playback-failure` 保存批注、批次、版本、证据修订和媒体错误码。页面可继续打开上一有效版，绑定会话可在原批次用新回执交回修好的成片。
  - 如果等待复核时已解绑，先重新绑定最初领取该批次的宿主和会话，再用 `video-receipt` 补交。若还有其他处理中批次、分析或投递，先完成这些工作再改绑。对于缺少领取身份且无法确认原会话的旧批次，审阅人可在页面重新勾选解码失败的条目并提交。
  - 若原领取会话已离开，审阅人可在「处理记录」中找到失败批次，点「放弃本批补交」并确认。带 `video-release-repair` 能力的服务接收同源 `POST /api/video/release-repair`，请求须带 `X-AE-Review`、原 `batch` 和失败成片的 `versionId`。批次中的 `videoRepairRelease` 记录版本、失败批注 ID、操作人和时间。原成片、回执和人工决定保留，其他版本仍待复核的条目可继续复核。审阅人可按现有规则改绑或解绑，再从提交窗口重新勾选失败项。重复放弃同一版本只返回当前状态。
  - 原领取会话仍可在同批补交。若沿用解码失败版本的回执标识，`video-receipt` 以非零状态退出并提示换用新的 `--receipt-id`。
- 前后对照、删镜剪口与人工重定位（#196）：
  - 对照页提供并排的原版 / 改后独立 `<video>` 对照舞台（`video-compare` 特性）：按各自登记版本的 `timebase`（`num/den`）与 `fps` 换算帧与半开区间，画面意见各自停到对应帧并叠加对应 `mark`，时序/声音意见可分别点击播放各自不静音（`muted = false`）的区间且互不抢音轨，删除镜头（`outcome: "deleted"`，`target.kind: "cut"`）展示删除说明与剪口并按显式或有界上下文窗口播放新版上下文，同时保留原片可回看。
  - 审阅人可在未定稿条目的对照舞台或卡片打开人工重定位（`POST /api/notes/<id>/video-relocate`，声明 `video-relocate` 特性；沿用 Host、同源 `Origin`、JSON `Content-Type`、`X-AE-Review` 与停审门禁）：从 `needs_relocate`、`missing_evidence`、`pending_review` 或已有未补全位置的新版条目补齐或校正 `versionId`、`target`（严格校界，越界/未登记版本拒绝）与可选 `summary`/`reason`，将此前位置/原因归档进 `videoReview.relocatedFrom` 并追加 `videoReview.history[]` 与 `trail`（不改原 `video` 与正文，后续 `video-receipt` 也不抹除重定位追溯）；缺改动说明时仍保持 `missing_evidence`，不能进入可验收。
  - 旧记录可以凭该批注自己的依据补定位，包括已初改状态、原批注上的处理批次、已登记成片的批次中点名的 ID、逐条初改或定位痕迹，以及该条回执或目标中保存的新版标识。服务在交接摘要的 `videoRelocationBatches` 中列出可校正的 ID 和批次，缺少可核对批次时值为 `null`。这类条目可补录新版位置，继续标为缺证据。只登记了其他条目的新版时，新批注仍显示为未提交。已有人工决定的批注保留决定、决定批次、答复、退回理由及其证据。
- 人工逐条 / 选择性批量通过、退回与原 ID 下再交（#197）：
  - 服务声明 `video-decisions`，页面使用 `POST /api/notes/<id>/video-decision` 发出 `approve`、`return` 或 `reply`。请求可以带 `expectedBatch`、`expectedVersion`。退回与答复需要服务支持 `video-feedback-revision`。三种决定都要带与页面所见 `videoReview.evidenceRevision` 对应的 `expectedEvidence`。没有修订标识的旧回执使用 `legacy`。新回执、位置校正、退回和答复都会更新修订标识。提交位置校正同样需要所见修订和服务的 `video-relocate-revision` 能力。
    - `approve` 将符合条件的条目标为 `approved`，记录决定者、时间、批次和历史，同时更新批次统计。
    - `return`（必填非空 `reason`）：仅保存在原批注与 `notes.json`（设 `status = "open"`、`videoReview.state = "returned"`、`decision = "returned"`、`returnReason`、`decisionBatch`、`decidedAt`、`decidedBy`，清 `draft*`/`resolved*` 与在途占用并写入历史与 `returned` 痕迹），**绝不自动创建待处理批次**。
    - `reply` 只接受仍为 `open`、当轮 `state = "needs_reply"` 且尚无人工决定的条目。保存非空答复时写入 `reply`、`repliedAt`、`repliedBy`、`decision = "replied"` 和 `decisionBatch`。相同答复可按原修订幂等重试，接收会话再次提问后可作新答复。
  - `videoReview.state` 保留七个存储值。卡片、统计、处理记录和重交窗口从 `decision = "replied"` 显示「已答复」，旧答复无需迁移。批次统计分别给出 `needsReplyIds` / `needsReplyCount` 和 `repliedIds` / `repliedCount`。新写入的回执、校正、退回和答复历史保存 `previousEvidenceRevision` 与 `evidenceRevision`，可沿原批注核对每次决定所用的证据。
  - `POST /api/handoff/finalize-all` 接收明确勾选的批次、批注 ID 和 `evidence` 映射（每个 ID 对应所见修订）。服务只通过仍就绪且修订匹配的条目。通过后不可撤销。返回的 `skipped` 按批注 ID 给出待答复、已答复、待定位、缺证据或媒体不可读等原因。修订不匹配时返回 `reason: "changed"` 和 `detail: "evidence-changed"`，请重新打开相应批注核对。
  - 视频批次由接收会话提交回执后交回审阅人。分次交齐后可用 `notes.py done` 收尾。使用 `--draft` 也遵守这一路径。有初改等待人工复核时停在 `drafted`，其余已交回的批次结束。视频批次的 `POST /api/handoff/review` 提示在页面核对证据。
  - HTML、DOCX、PPTX 审阅会拒绝新增、导入或补写视频定位。历史批注已有的视频定位与人工决定继续保留。同批普通批注可按文档规则定稿。
  - 选择性重交与防陈旧 / 防改写：返工交接弹窗若已有往轮回执则默认空选、提供「只选退回项」与状态标签，使只选退回条目的新批次仅在 `claim` / `wait` / `show --batch` 交付所选批注及上轮 `videoReview` 上下文（不混入已通过或未提交的答复条目）。重复确认、`approve` 后重放、`set_status("open")` 或陈旧回执（已 `approved` 一律拒绝 `note-already-decided`，已 `returned`/`replied` 于第 `k` 批则拒绝同批或更早批次 `<= k` 的陈旧回执 `stale-receipt`）均不能覆盖已记录的人工决定；新提交的第 `m > k` 返工批次在同一批注 ID 下交回 V3 回执时，保留完整 V1→V2→V3 历史。

### 逐条视频回执示例

把回执保存为 UTF-8 的 `receipt.json`，在 `notes.py video-receipt` 中用 `--receipt receipt.json` 提交。顶层 `notes` 是本次交回的条目清单。每条从领取结果的 `noteIds` 取一个原批注 ID，同一清单中的 ID 唯一。

| 条目字段 | 何时填写 |
|---|---|
| `noteId`、`outcome` | 每条必填。处理结果可取 `fixed`（已改）、`deleted`（已删镜头）、`question`（待答复）、`needs_relocate`（待定位）或 `failed`（未能处理）。 |
| `summary`、`target` | 已改和已删镜头要送回复核时，写清改动，并给出新版中的对应位置。CLI 会逐项列出本次回执中缺证据的 ID，JSON 输出为 `missingEvidenceIds`。 |
| `versionId` | 可选，填写本批已登记的新版。省略时使用本次 `--movie` 登记的新版或本批最近登记的新版。 |
| `question` | 结果为 `question` 时，写出审阅人要回答的问题。 |
| `relocateReason` | 结果为 `needs_relocate` 时，说明为何无法确认新版位置。 |
| `failure` | 结果为 `failed` 时，写明该项未能处理的原因。整次渲染失败可用 `--render-error` 提供共同原因，省略清单时只给本批仍可接收失败回执的未处理条目记账。 |

`target` 的帧号从 0 开始。单帧写 `{"kind":"frame","frame":108}`，区间写 `{"kind":"range","startFrame":132,"endFrame":180}`，播放范围包含起点、排除终点。原批注是区间时，新位置也要能播放一段。删镜用 `kind: "cut"` 和剪口 `frame`。可一起省略 `contextStart`、`contextEnd`，由播放器按帧率取窗口。显式的半开窗口必须覆盖剪口两侧在片内的帧。片中满足 `contextStart < frame < contextEnd`，第 0 帧从 0 开始，总帧数处以总帧数结束。

下例假设本批领取了 `n1` 至 `n5`，并用 `--movie` 交回新成片。实际使用时换成本批的 ID、改动说明与新版帧号，每次新的交回换一个 `receiptId`。

```json
{
  "receiptId": "demo-cut-2",
  "notes": [
    {"noteId": "n1", "outcome": "fixed", "summary": "上移字幕，露出图标", "target": {"kind": "frame", "frame": 108}},
    {"noteId": "n2", "outcome": "deleted", "summary": "删除重复镜头", "target": {"kind": "cut", "frame": 60, "contextStart": 45, "contextEnd": 75}},
    {"noteId": "n3", "outcome": "question", "question": "片头保留几秒？"},
    {"noteId": "n4", "outcome": "needs_relocate", "relocateReason": "原转场在新版拆成两段，请确认指哪一段"},
    {"noteId": "n5", "outcome": "failed", "failure": "缺少片尾调色用的源素材"}
  ]
}
```

收尾时，接收端逐项核对本批所选批注、此前分次交回的回执和已有人工决定。若命令列出遗漏的 ID，把这些条目补进本次清单后重试。也可先用 `--no-finish` 和预先指定的回执标识交回已有结果，再换新标识补交其余条目。

## 从源工程直接开始（Remotion / HyperFrames）

`--report` 也接受本地源工程目录（同样不接受讲稿输入），产出的审阅与 MP4 入口同一形态（同一 `format: video` 清单、V1 私有副本、SHA-256、批注与交接流程）：

```bash
python3 $S/build_viewer.py --report 源工程目录 --out 工程-review --name "短片审阅"
python3 $S/video_engines.py inspect 源工程目录        # 只读巡检：引擎、候选、成片证据（JSON）
```

- **AE 根据工程文件识别引擎。列出 Remotion 合成时会运行工程本地 CLI 并加载入口。**Remotion：`package.json` 依赖含 `remotion`（或工程内有 `node_modules/.bin/remotion`），入口取 `remotion.config.ts` 的 `setEntryPoint`，否则按 `src/index.tsx/.ts/.jsx/.js` 顺序；合成清单由工程内 `node_modules/.bin/remotion compositions <入口>` 列出，支持带表头的列表和 Remotion 4 的 `ID FPS 宽x高 帧数 (秒数)` 格式。HyperFrames：依赖含 `hyperframes`（或有对应 bin），候选为工程根与一层子目录的 HTML（排除 `node_modules` 与隐藏目录），帧率优先取 `<html data-fps>`，其次取带 `data-composition-id` 的元素，均未声明时按 30 fps 处理，宽高与时长以实际渲染结果为准。两种引擎标志同时出现时明确报错。入口或 composition 路径解析后越出工程一律拒绝。
- `video_engines.py inspect PROJECT --locale zh-CN` 可按语言查看候选、媒体参数和读取错误。Remotion 配置须可读并使用 UTF-8。MP4 元数据支持最多 32 层媒体盒嵌套，超出时请重新导出成片。页面逐份显示工程成片的读取诊断。媒体接口接受单个字节范围，每个偏移量或后缀长度最多 20 位十进制数字。无法读取的范围返回 HTTP 416 和 `Content-Range: bytes */文件大小`。
- AE 用本机 Remotion 或 HyperFrames 工程成功渲染后，在该 `AE_HOME` 的私有台账记录工程根、所选合成、源码与静态素材的内容指纹，以及成片 SHA-256。再次构建时，只有凭据相符、成片新鲜且候选唯一才能自动复用。外部导出、同规格参考片、陈旧成片或多个候选都须核对。`video_engines.py inspect PROJECT` 列出候选，`--reuse-movie PATH` 确认复用，`--no-reuse` 重新渲染。输入指纹涵盖隐藏素材和工程内可核实的链接目标。含工程外、断裂或无法核实的输入时须人工确认。升级后，使用旧指纹的成片可以手动确认，也可重新渲染以建立新凭据。
- 工程入口构建成功后，清单的 `video.sourceProject` 记录引擎、所选入口与 V1 的对应关系。工程渲染或自动复用的成片与入口声明相符时记为 `match=verified`。显式使用 `--reuse-movie` 确认的成片记为 `match=confirmed`。声明与实际成片有差异时先保留 `pending`，在页面查看差异后确认。可用 `--video-composition` 指定巡检发现的合成。
- **渲染在工程环境调用其引擎**：cwd 为工程根，`shell=False` 固定 argv——Remotion `render <入口> <合成ID> <输出> --codec=h264 --overwrite=false`，HyperFrames `render . --format mp4 -o <输出> -c <composition HTML>`；只用工程内 `node_modules/.bin`，缺失时明确报错并提示先在工程内安装依赖，AE 不安装依赖、不联网、不隐式 `npx`。输出写入审阅目录 `.render/` 暂存（新路径预先检查不存在），登记 V1 后删除。凭据写入失败时清除本次暂存，修复提示中的目录或文件后可重试。通过 `--render-timeout` 或环境变量 `AE_VIDEO_RENDER_TIMEOUT` 设置有限超时秒数，须大于 0 且最多为 2147483，默认 1800。超时或等待中断时回收已启动的引擎进程组。渲染产物仍须通过 MP4 探测（恒定帧率、单视频轨），否则明确拒绝。
- **失败给可执行的恢复信息**：引擎退出码与 stderr 摘录、缺依赖时的安装提示、超时的重试建议都在错误里；修复后重新运行同一命令即可继续同一审阅（失败尝试不写 `review.json`）。已登记 V1 的审阅再用工程目录进入会明确拒绝，重建用 `--rebuild`。
- 单元测试用 `tests/fixtures/video/` 的合成工程骨架与假引擎命令验证 argv、路径边界、超时与失败恢复。真实渲染所用的两个工程由仓库里的 `fixtures/video/make_demos.py` 生成。

## PPTX（直接审阅与白名单回写）

`--report 演示.pptx` 按原始顺序、尺寸和方向逐页展示。为限制渲染时的内存占用，幻灯片宽高均不得超过 56 英寸。旧版二进制 `.ppt`、`.pptm`、`.potx`、`.ppsx` 请先用 PowerPoint 或 WPS 另存为 `.pptx`。页名依次取标题占位符（`title` 或 `ctrTitle`）的非空文字、首个有文字元素的首行、元素名，最后按页码显示。标题中的换行、软换行和不换行空格规整为空格，页名最多 60 个字符。对照页和 `pptx_render.py` 共用 150 DPI。13⅓ 英寸宽的 16:9 幻灯片约为 2000 × 1125 像素，舞台仍为 1280 × 720，点和区域沿用归一化坐标。内嵌图片会增大 `index.html`。

- **默认画面**由 LibreOffice（`soffice`）转换，Poppler（`pdftoppm`）出图。横幅提醒折行和字距可能与 PowerPoint 不同。macOS 可安装 LibreOffice.app，Linux 可安装 `libreoffice` 和 `poppler-utils`，Windows 探测 `PATH`、`Program Files` 和 `LocalAppData\Programs` 等常见安装位置。缺工具、转换失败或输出为空会报错，不影响 HTML 和 DOCX 审阅。
- **外部画面**用 `--pptx-pdf 画面.pdf` 指定，只需 Poppler。请从 PowerPoint 或 WPS 按原顺序逐页导出，AE 不操作这些应用；要让 AE 代为导出，用下面的 PowerPoint 画面。构建检查 PDF 可读性、总页数和每页渲染后的宽高比（短边允许 0.2% 或 1 像素的取整误差，取较大值）。任一检查失败即停止，保留原对照页，不切回 LibreOffice。画面顺序、内容和导出来源仍需人工确认。
- **PowerPoint 画面**用 `--pptx-renderer powerpoint` 启用，仅支持 macOS 上的 Microsoft PowerPoint，仍需要 Poppler。AE 把稿件复制进 PowerPoint 的沙箱容器目录，按唯一文件名打开副本、导出 PDF、只关闭这一份；判断原稿是否开着时只读取其他已打开文稿的路径，不读它们的内容，也不用 PowerPoint 改稿。PowerPoint 由这次构建启动、且关闭副本后没有其他文稿时才退出，导出成功与失败都一样。稿件还在 PowerPoint 中打开（含同目录的 `~$` 锁文件）时拒绝导出。成功、失败、超时或 Ctrl+C 之后都先确认副本已从 PowerPoint 关闭，再删除它的目录，被超时或 Ctrl+C 中断的导出要连续两次确认；关不掉时保留目录，命令行提示副本名称。首次使用时 macOS 请求运行命令的应用对 PowerPoint 的自动化权限。PowerPoint 正显示对话框或等待授权时会拒绝打开副本，命令行提示用户查看 PowerPoint 窗口。PowerPoint 导出 PDF 时不含隐藏幻灯片，含隐藏页的稿件以页数不符停止并说明原因。隐私审阅一律拒绝（导出要把稿件复制到保险箱外）；其他系统明确提示不支持，可继续用 `--pptx-pdf`。
- **清单与重建**沿用 PPTX 格式 v1。`review.json` 中 `pptx.renderer.source` 为 `libreoffice`（旧清单缺省）、`external-pdf` 或 `powerpoint`。外部模式用 `sources.pptxPdf` 和 `sourcesAbs.pptxPdf` 记录相对与绝对路径，`renderer.pdfFingerprint` 记录 PDF 内容的 SHA-256，`pairedPptxFingerprint` 保存这份 PDF 首次配对时的 PPTX 指纹。重建优先使用相对路径。PDF 内容相同而 PPTX 指纹不同，`stale` 为真，命令行和横幅持续提示「画面可能过期」。更新 PDF 后重建即可解除。隐私审阅使用卷内材料副本和卷内临时区。PDF 不进入批注快照或回写目标。PowerPoint 来源把导出的 PDF 存在审阅目录的 `.pptx-export.pdf`：`pdfFingerprint` 记它的 SHA-256，`pairedPptxFingerprint` 记导出时的 PPTX 指纹，`stale` 恒为假，`reused` 表示这次构建是否复用了上次的导出。重建时来源为 `powerpoint`、PPTX 指纹等于 `pairedPptxFingerprint`、缓存内容等于 `pdfFingerprint` 三者同时成立才复用，否则重新导出。清单只记画面来源的类型，不含命令或本机路径。任何来源下，构建都把导出缓存、`index.html`、`review.json` 的写入和批注页码重映射当作一次提交：重映射完成之前失败或被 Ctrl+C 打断，三者恢复成构建前的内容，`notes.json` 不动；之后失败则保留新页面与重映射后的批注页码。
- **导出缓存保护**：只有本审阅上次登记的 PowerPoint 导出可被替换或清理。导出目标是未登记的同名文件或符号链接时停止，请核对后另选审阅目录。将该 PDF 改作外部原件时保留文件。提交前再次核对 PPTX 与复用的 PDF，若期间有变更，先处理变更再重建。
- **字体与视觉核验**先运行 `python3 $S/check_pptx_fonts.py 演示.pptx`，再加 `--pdf 画面.pdf` 检查导出字体。两种来源均保留 `pptx.unverified` 中的 `visual`。字体和页数相符也不能证明 PDF 来自这份 PPTX，交付前逐页核对换行、字距与遮挡。

**在画面上选字**。在同一文本框或单元格的一个段落里拖选，松开鼠标即可引用原文。全屏时也能拖选。普通文本框可以记录删除和替换，表格单元格、组合内文字等只读内容可批注，需在 PowerPoint 或 WPS 中修改。批注沿用幻灯片定位 v1，记录元素、段落和 Unicode 码点偏移。视觉折行不增加字符，回写不能跨过显式换行。

在 macOS 和 Linux 上构建时，AE 用 `pdfinfo` 核对 PDF 页面的方向与边界，用 Poppler GLib 读取字符位置并与 PPTX 原文核对。仅安装 `pdftoppm` 也能出图。缺少可选工具、页面旋转、裁剪框与出图边界不一致、画面过期或无法确定选区时，拖选会打开「元素文本」。如果处于全屏，AE 会先退出全屏。按 Esc 可取消正在拖选的范围。

遇到竖排、旋转、多栏、从右向左排版，或其他元素遮住选区时，请在「元素文本」中选择原文。

表格文字批注额外记录行、列和格内段号。中英文 Markdown 定位行及 `pptx.text.cell` 的 `row`、`column`、`paragraph` 都从 0 开始，界面行列从 1 开始。重建时只在原格原段核对文字。行列增减或无法确认原格时，请手动核对批注。已有审阅重建后可用新功能，无需迁移批注。

幻灯片下方的「元素文本」默认折叠。点击标题或聚焦后按回车、空格切换。同一浏览器中，普通审阅在翻页、刷新和重建后都保留手动选择。隐私审阅只在当前页面内记住选择，刷新后恢复折叠。点选带文字的元素会临时展开并滚动到高亮文字，不改动偏好。全屏时文本区隐藏，退出后恢复。无可选文字的页面不显示标题。仍可点选元素、放点和框选区域。核对排版时请看渲染图。

**文本与备注回写**：`python3 $S/pptx_edit.py apply 审阅目录 --batch N`（或重复 `--id ID`）回写未处理的报告侧快捷替换／删除与讲稿侧已有备注修改。报告侧按批注的幻灯片定位（幻灯片键 + 元素身份 + 逻辑段落 + 码点偏移）落到具体 `a:t`，跨 run 选区保留未触及文本及其属性；讲稿侧只在未使用外部讲稿时回写已有备注部件，按引用原文唯一命中定位。只重写目标幻灯片/备注部件，其余部件与 ZIP 元数据按原字节保留；先保存 0600 二进制备份（`.snapshots/batch-N/pptx-writeback/`），再经临时文件原子替换，写后重开核对全部成员 CRC 与文本模型。写前及替换时拒绝 PowerPoint 锁文件（`~$`）、文件被 Office/WPS/预览占用（失败时原文件、批注与备份均保留，关闭占用后重试并重新核对源指纹）与源指纹变化；`--dry-run` 只预演；`--output 新路径` 写到尚不存在的新文件；回写不改批注状态，成功后须重建对照页并重新渲染受影响页面核对。

**几何与样式回写（白名单契约 v1）**：Agent 通过 `python3 $S/pptx_edit.py ops 审阅目录 --ops 操作文件` 下发明确的元素级修改；操作文件是 UTF-8 JSON `{"v": 1, "ops": [...]}`，`v` 高于实现支持的版本时整体拒绝。每个操作形如：

```json
{"v": 1, "ops": [
  {"id": "move-title", "slide": "s260", "aspect": "geometry", "unit": "normalized",
   "set": {"x": 0.25, "y": 0.125, "width": 0.5, "height": 0.25},
   "target": {"key": "e2", "id": "2", "digest": "64位证据摘要"}},
  {"id": "recolor", "slide": "s260", "aspect": "style", "scope": "fill",
   "props": {"color": "FF8800"},
   "target": {"key": "e2", "id": "2", "digest": "64位证据摘要"}}
]}
```

- **目标**：`slide` 是持久幻灯片键，`target` 与批注交换的元素目标同一形状（`key`/`id`/`digest` 必填）。回写先按身份找回元素：形状标识在幻灯片内唯一即认，否则用证据摘要消歧；找回失败、证据冲突或重复标识一律拒绝，不猜相近对象。同一元素在一次操作组里只能命中一个操作。
- **能力边界**：只有读取层能力矩阵声明 `geometryWrite` / `styleWrite` 的元素可写——顶层普通形状（含带显式 `a:xfrm` 的占位符）。组合形状内部、图片、图表、SmartArt、媒体、OLE、含扩展或字段的形状保持只读；没有自身 `a:xfrm`（几何继承自布局）的元素不能写几何。
- **几何（aspect=geometry）**：`unit` 必须是 `normalized`（归一化坐标，0 到 1，相对幻灯片画布）；其他单位拒绝。`set` 给出 `x`、`y`、`width`、`height` 的非空子集，按画布尺寸换算为源文件 EMU（`a:off` 的 x/y 与 `a:ext` 的 cx/cy），未设置的维度保持原值。位置为负、尺寸非正、超出画布（容差 0.0001）或换算后退化拒绝。
- **样式（aspect=style）**：`scope` 为 `text`（作用于形状内全部文字 run）、`fill`（形状填充）或 `line`（线条）。允许的属性只有——text：`bold`、`italic`、`underline`（布尔；false 写显式关闭）、`size`（磅，1 到 4000，写为百分之一磅）、`color`（6 位 sRGB 十六进制）；fill：`color`；line：`color`、`width`（磅，大于 0 且不超过 1584，写为 EMU）。写入一律是直接格式：改 run 的 `a:rPr` 属性与填充、`p:spPr` 里的填充、`a:ln` 的宽度与填充；未触及属性、子元素（如 `a:prstDash`）与元素字节原样保留，新元素按 ECMA-376 子元素顺序插入。未知属性、白名单外的子元素结构、超范围的取值与「与当前直接格式完全一致」的空操作都拒绝；无法证明改写安全的结构保持只读，不猜测继承结果。
- **预检与闭环**：多元素修改逐目标预检，任一目标不安全整组不写入；与文本回写共用同一套指纹、快照与原子替换闭环。结果 JSON 的 `changes` 逐操作列出实际属性变化（`from`/`to`，几何为 EMU，样式为契约单位；`from` 为 `null` 表示原来没有直接格式，文本属性跨 run 不一致时为 `mixed`）。`warnings` 是自动几何提示（新矩形与其他元素重叠、尺寸缩小可能文字溢出、EMU 取整后边缘略出画布），只提示不阻塞；`visual` 恒为 `{"status": "notRun"}`——视觉核验在重建对照页并逐页核对前未执行，不得视为通过。
- **不支持**：任意 XML 路径或属性写入、图表数据、SmartArt、动画、媒体、母版/主题改写、整份换风格或自动重排；这些请在 PowerPoint/WPS 中完成。

## 讲稿 Markdown

中文与英文两种页头、字段写法都认，同一份讲稿里还能混用。认哪种写法与界面语言无关：中文界面可以审阅英文讲稿，英文界面可以审阅中文讲稿；标题和正文按原文进页面，不翻译。合成样例见 `fixtures/sample/script.md`（中文）与 `fixtures/sample/script.en.md`（英文），两份结构与内容一一对应。

```markdown
# 讲稿：示例报告          ← 一级标题（报告没有 <title> 时作为页面标题）

## 使用说明                ← 第一个页头之前的内容进「说明」浮层（支持标题、列表、表格）
- 每页先讲结论。

### 第 3 页｜结论：收入增长 12%        ← 中文页头
**时长**：1.5 分钟         ← 用于累计用时
**讲法**：                  ← 逐行写，每行一段（下面那行就是正文）
逐行写，每行一段。
**过渡**：收入结构上……
**可能被问**：
- 问：新店贡献多少？答：约三分之二。

### Page 3｜Conclusion: revenue up 12%   ← 英文页头，与上面等价
**Duration**: 1.5 min
**Talking points**:          ← 逐行写，每行一段（下面那行就是正文）
One line per paragraph.
**Transition**: In the revenue mix…
**Likely questions**:
- Q: How much from new stores? A: About two thirds.
```

- 页头：`###` 之后写页码，中文写「第 N 页」，英文写「Page N」（大小写、`Page` 后有没有空格都不限），再用全角「｜」或半角「|」与标题分开。
- 字段名中英文都认，冒号全角半角都可以；英文字段名大小写、词间空格不限。

| 字段 | 中文 | 英文（规范写法） | 英文别名 |
|---|---|---|---|
| 时长 | `**时长**` | `**Duration**` | `**Time**` |
| 讲法 | `**讲法**` | `**Talking points**` | `**Talking point**`、`**Talk**` |
| 过渡 | `**过渡**` | `**Transition**` | — |
| 问答 | `**可能被问**` | `**Likely questions**` | `**Likely question**`、`**Q&A**`、`**Questions**` |

- 问答逐行写「问：……答：……」或「Q: … A: …」；答的标记取行内先出现的那个，问的标记只在行首才去掉；行首的 `-`、`*`、`•` 会去掉，不写项目符号也行。英文 `A:` 前面必须是空白、标点或行首——「套餐A：」「plan A:」里的 `A:` 是正文，不当成答标记。
- 时长写「N 分钟」「N 秒」「1 分 30 秒」或「N min」「N minutes」「N seconds」「N s」；一段里有几个数就累加几段，认不出的单位和数字不计入累计用时（有时长字段却一段都读不出来时生成器会警告，不静默按 0 秒算）。
- 没有任何字段的页，整页正文按「讲法」显示；第一个字段之前的内容也按「讲法」显示，不会凭空消失。
- 讲稿页码须与报告页序一一对应，且同一份讲稿里不能重复；不一致时生成器列出差异并退出，`--lenient` 以报告页序为准（缺讲稿的页显示为空）。
- 认不出的页头（`### Page 3 结论` 少了分隔符、`####` 用错层级、`### 第 3 页 结论` 等）和重复的页码是格式错误：生成器给出行号、原文和期望写法后退出，不把错输入当成空讲稿交付，`--lenient` 也不放过这一类（宽容只针对页码不一致）。正文里不要写以 `### 第 N 页` 或 `### Page N` 开头的行，那会被当成页头。
- 字段的处理规则：
  - 重复字段：采用最后一次的值，并警告前面几次出现在哪几行。
  - 认不出的字段名（英文写错，或用了 `**备注**` 这类自有字段）：不当成字段，内容按正文保留，并警告。旧讲稿里写错的字段不会让文字消失，只是不计入时长、问答和过渡。
- 生成器按界面的当前语言给出上面这些诊断（`--locale auto`、`zh-CN`、`en`，与讲稿本身用哪种语言无关）。

## notes.json

```json
{
  "version": 1,
  "rev": 7,
  "updatedAt": "2026-10-27T18:19:25+08:00",
  "notes": [
    {
      "id": "mvqj9tn44u4o8a",
      "page": 3,
      "title": "结论：收入增长 12%",
      "target": "报告",                     // 报告 / 讲稿 / 报告和讲稿
      "text": "把 +12% 改成「同比 +12%」",
      "quote": "+12%",                      // 用户选中的原文，可为空
      "quoteFrom": "报告",                  // 引用来自哪一侧
      "pin": {"x": 38.8, "y": 59.8},        // 报告上的标注之一：点（百分比），可为 null
      "region": {"x": 5, "y": 22, "w": 40, "h": 25},  // 报告上的标注之二：框（左上角 + 宽高，百分比）；一条批注只有点或框之一
      "status": "resolved",                 // open 未处理 / drafted 已初改·待复核（两段流程）/ resolved 已处理 / held 搁住
      "at": "2026-10-27T10:19:14.129Z",
      "updatedAt": "…",                     // 编辑过才有
      "resolvedAt": "…", "resolvedBy": "claude", "resolution": "标题与 KPI 已改",
      "resolvedBatch": 3,                   // 定为已处理时所在的批次（handoff 的 seq），处理记录据此统计
      "draftedAt": "…", "draftedBy": "sonnet-初改", "draftBatch": 3,   // 两段流程的初改（drafted 时 resolution 是初改说明）
      "trail": [                            // 处理痕迹：只追加（最多 50 条），谁、哪个阶段、第几批、做了什么、理由
        {"at": "…", "by": "sonnet-初改", "stage": "draft", "batch": 3, "action": "drafted", "note": "标题改短"},
        {"at": "…", "by": "opus-复核", "stage": "review", "batch": 3, "action": "revised", "note": "再收短，讲稿同步"}
      ],   // action：drafted 初改 / resolved 处理 / finalized 定稿 / approved 复核通过 / revised 复核再改 / returned 退回给用户 / reopened / accepted 用户定稿
      // 以下字段都可选
      "edit": {"op": "replace", "from": "+12%", "to": "同比 +12%"},   // 快捷修改：delete（无 to）/ replace
      "pair": {"side": "讲稿", "text": "收入同比增长 12%", "match": "similar"},  // 另一侧对应句，用户勾选了同时改；match: exact / similar
      "style": {"scope": "region"},        // 风格优化；scope 跟着标注走：有框 region、有点 pin、都没有 page
      "anchor": "table「渠道 二季度 三季度」",   // 位置线索：点下或框里的元素（拖动标注后重新计算）
      "skills": ["humanizer-zh"],                // 处理这条前要调用的技能
      "key": "sum",                              // 页面键（报告 section 的 data-key），重建时据此校正 page
      "orphan": true,                            // 重建后原页面（DOCX：原段落）已找不到（待确认），确认后去掉
      "docx": {                                  // DOCX 审阅的段落定位（HTML 报告的批注没有）；v 是字段版本
        "v": 1,
        "kind": "quote",                         // quote 引用选区 / pin 点 / region 框
        "via": "selection",                      // 定位来源：selection 浏览器选区 / text 按文本唯一匹配反查 / point 标注处的段落
        "fp": "<源文件 SHA-256>",                 // 定位按哪个版本的源文件核对过；与 review.json 的 docx.fingerprint 相同即当前版本
        "para": {"id": "1A000007", "n": 6, "digest": "54f68cf0074a"},   // paraId（没有为 null）、段落序号、文本摘要
        "start": 12, "end": 30,                  // 选区在段落内的字符偏移（按 Unicode 码点，不含自动编号）；点和框只在跨页段落的续片上带 start
        "endPara": {"id": null, "n": 7, "digest": "…"},   // 选区或框跨段落时的最后一段；此时 end 是它里面的偏移
        "run": 1,                                // 文字运行序号，只作提示
        "changed": true                          // 重建后段落还在但文字已变：偏移与摘要对应旧版本，fp 不更新
      },
      "video": {                                 // 视频审阅的定位（其他审阅没有）；写入后不可变
        "v": 1,
        "versionId": "V1",                        // 定位绑定的成片版本
        "startFrame": 120, "endFrame": 180,       // 半开区间 [startFrame,endFrame)；30 fps 下即 4–6 秒。单帧定位改写 "frame": 96（从 0 计）
        "fps": 30, "timebase": {"num": 1, "den": 30},   // 主时间基准：帧；timebase 是每帧秒数
        "frames": 180, "videoWidth": 640, "videoHeight": 360,
        "mark": {"kind": "region", "x": 0.1, "y": 0.8, "width": 0.5, "height": 0.1}   // 可选：相对实际视频画面的归一化点 / 区域
      },
      "videoReview": {                           // 视频回执受保护字段（不能由通用 PATCH / 导入篡改）
        "v": 1,
        "state": "pending_review",               // pending_review / needs_reply / needs_relocate / missing_evidence / failed / returned / approved
        "batch": 1, "receiptId": "rcpt-1", "outcome": "fixed", "versionId": "V2",
        "summary": "片头+12帧并上移字幕",
        "target": {"kind": "frame", "versionId": "V2", "frame": 108},   // 支持 frame / range / cut（可选 contextStart/End）
        "decision": "approved", "decisionBatch": 1, "decidedAt": "…", "decidedBy": "page",   // 可选：approve/return/reply 人工决定
        "returnReason": "…", "reply": "…", "repliedAt": "…", "repliedBy": "page",
        "relocatedFrom": { …人工重定位前最早位置/原因快照（如有）… },
        "history": [ …按原批注累计的各轮回执、人工决定与重定位证据… ]
      }
    }
  ]
}
```

- `held` 表示暂不交给 Agent 改稿，`hold` 记录「分析中」或「结论已变」，`heldBy` 记录关联分析。快照只收 `open`。`fromAnalysis`、`basis` 和源批注的 `analysisId` 记录分析关联，同 id 更新与导入保留认不出的扩展字段。
- 旧版工具导入未知 `held` 时退回 `open`，旧页面也显示为未处理；旧服务的快照仍只收 `open`。升级后重启服务，重新生成并刷新页面，避免旧页面手动改写状态。
- 快捷修改的 `text` 是固定说法（「删除引用的这段文字」「改为：…」），`quote` 等于 `edit.from`，旧工具照样能看懂。
- 生成对照页时若审阅目录里已有批注：没有 `key` 的按上一版 review.json 的页码补上，再按 `key` 把 `page` 改成新版的页码；`key` 在新版里找不到的标 `orphan`。旧键冲突、批注与旧页矛盾或仅有页码且无法证明两侧内容未变时，保留原页码并标 `orphan`。请在对照页确认归属后再写回，独立意见可继续处理。DOCX 审阅里带 `docx` 定位的批注先按段落校正，不走页面键，规则见上文「批注定位」。
- `docx.v` 高于当前安装支持的版本时，字段原样保留（上限 4000 字符），不用于重建定位；`notes.py show` 会标明不可用于回写。没有 `docx` 字段的旧批注按原规则读取。
- `video.v` 为 1 时必须恰好带 `frame` 或 `startFrame`/`endFrame` 之一；帧从 0 计，区间为 `[start,end)`，`fps` 与 `timebase` 是主时间基准，`mark` 相对实际视频画面归一化（点 `{kind,x,y}` 或区域 `{kind,x,y,width,height}`）。同一批注的 `video` 定位写入后不可变：编辑正文、状态或导入都不能改版本、帧、区间或标记，避免原证据被覆盖。`video.v` 高于当前安装支持的版本时原样保留（上限 4000 字符），`notes.py show` 标明不可用于定位。视频审阅的页面要求服务声明 `video` 特性；旧服务会丢字段，页面阻断写入并提示重启新版服务。Markdown 导出用 `视频定位：{…}` / `Video location: {…}` 整行 JSON 往返。
- 风格优化的 `target` 固定为报告；`text` 是用户写的方向，没写时为「风格优化：整页 / 框选处 / 标点处」。
- 0.3 及更早只有风格优化能框选，框存在 `style.region` 里；读入时自动挪到顶层 `region`（下次写盘落成新格式），原来的风格范围和点都保留——所以旧批注可能点和框并存、或「整页」风格优化带一个点。0.3 页面发来的 `{style:{region}}` 改动按顶层 `region` 处理。
- 批注归哪一批：`resolve` / `review` 不带 `--seq` 时按批注归属找（待复核的初改 → 它的初改批次；提交时包含它的在途批次，复核中优先、同级取最早），不再取「最新一批」；同时有几批处理中时 `done` 必须带 `--seq`。别的批次还在等复核的初改，不能在另一批里处理。
- 页面新建和「重新标注」时 `pin`、`region` 一起发（另一个为 `null`），所以新批注只有一种标注；拖动只发被拖的那一个，另一个不动。改动动了标注时，风格范围跟着标注走（只拖动、原范围是整页的保持整页）。
- 页面轮询的 `GET /api/notes` 只带最新一批（`handoff.latest`、计数、`total`）；完整处理记录 `history` 由 `GET /api/handoff` 和 `notes.py batches` 提供。服务响应里带 `version` 与 `features`（含 `marks`、`batches`），页面据此识别旧版服务。DOCX 审阅的页面要求服务声明 `docx` 特性：没有声明这项特性的旧版服务会丢弃 `docx` 字段，页面连上这样的服务时显示阻断提示并停止写入，重启新版服务并刷新后恢复。视频审阅同理要求 `video` 特性；媒体与元数据 API 见上文「视频 MP4」。

`notes.jsonl` 每行一条操作：`{"ts","rev","op":"add|update|resolve|draft|reopen|review|finalize|video-decision|delete|import|handoff|handoff-update|handoff-claim|handoff-done|handoff-review|handoff-finalize","by":…,"id"|"seq",…}`。

## handoff.json（「交给 Agent」的提交）

```json
{
  "version": 1, "seq": 3, "updatedAt": "…",
  "items": [
    {"seq": 3, "status": "pending",            // pending 等待接收 → claimed 处理中 →〔drafted 已初改·待复核 → review 等待复核 → reviewing 复核中〕→ done 已处理
     "target": "final",                       // 用户要求做到：final 定稿 / review 已初改·待复核
     "allowSubagents": false,                 // 用户是否允许代理派发子代理（不允许时由主代理亲自处理）
     "fullCheck": true,                       // 本批处理后是否全量勾稽报告和讲稿；旧批次缺省为 false
     "at": "…", "by": "page", "userMessage": "先改第 7–12 页",  // 用户原始附言
     "message": "先改第 7–12 页\n\n【本批提交选项】全量勾稽：…",  // 兼容旧版 wait；勾选时附加勾稽要求
     "openCount": 5, "openIds": ["…"], "pages": [7, 9, 12], "updates": 1,
     "claimedAt": "…", "claimedBy": "claude", "doneAt": "…", "doneBy": "claude", "summary": "改了 4 条，1 条等你定",
     // 以下由 done 记下（处理记录）：这批里代理标为已处理的批注、涉及页、提交时的批注还剩几条未处理
     "resolvedIds": ["…"], "resolvedCount": 4, "resolvedPages": [7, 9], "leftOpen": 1,
     "draftedIds": ["…"], "draftedCount": 2,  // 已初改·待复核的批注
     "stages": [                              // 各阶段：draft 初改 / review 复核 / accept 用户直接定稿
       {"stage": "draft", "by": "sonnet-初改", "claimedAt": "…", "doneAt": "…", "doneBy": "…", "summary": "…", "draftedIds": ["…"]},
       {"stage": "review", "by": "opus-复核", "claimedAt": "…", "doneAt": "…", "summary": "…",
        "approved": 5, "revised": 2, "returned": 1, "resolved": 1}],
     "reviewRequestedAt": "…", "reviewMessage": "重点看第 7 页",
     "alwaysSkills": [{"name": "humanizer-zh", "scope": "讲稿"}]}   // 提交时的常驻技能
  ]
}
```

不用 `notes.py wait` 的代理：定时运行 `notes.py claim 审阅目录`（有等待中的提交就接收并输出 JSON，退出码 0；没有返回 3），处理完用 `notes.py done` 收尾。勾选全量勾稽时，`message` 附加该要求，确保仍在等待的旧版 Agent 也能读到；`userMessage` 保留用户输入的原文，旧批次没有此字段。可以读这个文件看状态，但**不要直接改它**：写入要经过 notes.py / 服务的文件锁，否则可能覆盖用户刚合并进来的附言。保留最近 200 批。更早的 Word 选区批次若仍待接收、正在处理、等待窗格确认收件，或含尚未撤回的建议，同样保留，以便恢复提交或核对建议来源。

页面接口：`POST /api/handoff` `{message, target, allowSubagents, fullCheck, userMessage}` 提交一批；新批次的 `fullCheck` 缺省为 false，合并待接收的批次时缺省表示保留原值，显式传入布尔值才更新；请求复核时保留原批次的要求。勾选时页面在 `message` 开头放勾稽要求，并用 `userMessage` 传原始附言；新服务保存原文并生成兼容旧 Agent 的 `message`。响应中的 `acceptedFullCheck` 确认该批次实际保存的选项。`POST /api/handoff/review` `{seq, message, allowSubagents}` 请求复核；`POST /api/handoff/finalize` `{seq}` 直接定稿。轮询状态里的 `inFlightIds` 是已交给 Agent、还在路上的批注（页面「批注」按钮据此显示「处理中」）。服务功能列表中的 `full-check` 表示支持这个选项；页面发送前检查功能，服务未确认保存时保留待补传提交并提醒核对批次状态。若服务在检查后切换到旧版，旧服务可能已经接收提交；其 4,000 字上限包含兼容提示，因此可能截短旧 Agent 首次收到的附言，恢复新版后重试会携带完整原文，也可能形成另一批。旧服务和旧页面共同更新待接收批次时也可能覆盖兼容提示，使用新选项前应升级服务并刷新页面。

`POST /api/server/stop` 对旧页面同样进入审阅级停止生命周期。先拒绝新提交和后台工作，完成保存保护、等待者退出与轮次取消确认，最后停止 HTTP；HTTP 只有在 `server_close()` 返回后才记为停止。请求体可带 `acceptUnconfirmed`：只接受与当前尚未确认的浏览器存储数量完全一致、且这些存储本轮都没有重新连接的整数。已有页面重新连接，或数量变化，则不接受。接受的是审阅人确认，不是页面保存回执；回执失败、本轮重新连接的页面、协议不可用或登记读不出时不能用它跳过。`.annotation-stop.json` 私有原子记录停止标识、`stopping` / `stopped` / `incomplete`、各组件确认以及 hook 配置与进程号。已接受的数量、时间和「审阅人」记在 `saveAcceptances`，只含计数，不含页面标识或来源。独立 hook 在服务消失后仍须实际退出；`connecting` / `sending` 投递属于活动工作，停止与直接投递由同一分发锁协调，取消快照后不能再开始新轮次。普通命令行或总览的显式启动即使复用运行中的服务也会解除停止状态，批次、绑定和专属端口不变。`stop-review` 声明审阅级停止能力。

`stop-review-status` 声明对照页的状态协议。`GET /api/server/stop` 需要匹配本审阅的 `X-AE-Review`，返回 `{app, reviewId, stop}`。`GET /api/notes` 带相同的 `stop` 快照。快照包含 `reviewId`、`stopId`、`state`、`attempts`、递增的 `revision` 及各组件的状态和原因码。添加 `?wait=<stopId>` 可在该次停止进行期间等候结果。新对照页在确认保存后发送 `POST /api/server/stop`，附 `waitForExit: true` 和从快照读取的 `expectedStop: {stopId, attempts}`。如果已经开始其他尝试，服务返回当前快照。成功时在监听端口关闭并写入持久终态后回复。旧页面仍可使用原请求。新页面连接缺少该能力的服务时提示升级。

全部定稿仅供审阅人在页面确认，不提供 Agent 或 CLI 入口。服务功能列表中的 `finalize-all` 声明支持；不支持时页面隐藏按钮并提示更新技能、重启服务和刷新。`GET /api/notes` 的 `handoff.finalizable` 与 `GET /api/handoff` 的顶层 `finalizable` 提供 `{count, batches: [{seq, ids}], skipped: [{id, batch, reason}]}`：只把 `drafted` 批注且批次为 `drafted` / `review` 的条目列为可定稿，`claimed` / `reviewing` 的初改列为跳过。

`POST /api/handoff/finalize-all` 的 JSON 请求为 `{batches: [{seq, ids}]}`，使用审阅人确认的快照；批次号为正整数，批注 ID 与批次不能重复，空列表不写入。服务在同一把 `.notes.lock` 内重读并核对批次、状态与归属：非视频审阅保持整批通过语义（同批新增或漏选即整批跳过）；**视频审阅**则只对本次显式选定且仍满足 `review_readiness` 的 `pending_review` 条目记为人工通过（`decision: "approved"`、`decidedAt`、`decidedBy`、`history`），同批未勾选的就绪条目留在 `drafted`，非完备条目按实际状态列入 `skipped`。确认后新出现的批次不顺带定稿。响应包含 `finalizedCount`、`finalizedIds`、本次有批注定稿的批次号列表 `batches`、`skippedCount` 和 `skipped`，另带更新后的 `doc` 与 `handoff`。跳过原因：`claimed` 正在初改、`reviewing` 正在复核、`unavailable` 批次不可定稿或不存在、`changed` 状态或批次归属变化、`unconfirmed` 不在本次确认范围、`unready` 视频批注缺少有效回执证据或处于未待复核状态。页面以实际结果显示部分成功；取消确认不发写请求，断线时不暂存或乐观定稿。

新增摘要和响应字段可被旧页面忽略，磁盘格式与批次状态机不变；批注沿用 `accepted` 痕迹，批次沿用 `accept` 阶段、`done` 状态及既有逐批日志。旧页面连接新服务仍可用原入口；新页面连接旧服务时先做功能协商。写接口与其他写操作共用 Host 校验、同源 Origin、JSON Content-Type、无 CORS 头的安全门。

源文件快照：代理接收初改时把 review.json 里的报告与讲稿源文件存到审阅目录 `.snapshots/batch-N/base/`，初改收尾时存 `draft/`（目录 0700、文件 0600，只留最近 30 批），`notes.py diff` 据此按页对比。审阅目录含经营数据时，快照同样不要外传。

处理记录（页面「处理记录」/ `notes.py batches`）：每次提交算一批。服务返回的状态里 `history` 是全部批次（新的在前，不含 `openIds`）；处理中的批次按当前进度实时统计（`live`），0.3 留下没记 `resolvedIds` 的旧批次按「接收到收尾之间代理标的」推算（`estimated`）。

## skills.json（技能目录，可选）

`{"version": 1, "skills": [{"name": "humanizer-zh", "desc": "中文润色"}], "always": [{"name": "humanizer-zh", "scope": "讲稿"}]}`。

- `skills`：技能目录。生成和重建时从常见技能目录及插件缓存读取名称、说明；插件技能使用 `插件:技能` 调用名，插件缓存不代表当前已启用。可用 `--skills-from` 指定来源或 `--no-scan-skills` 禁用扫描，也可用 `notes.py skills` 手工维护。页面「技能」输入栏把目录和用过的技能列为候选。
- `.skill-sources.json`：私有来源记录，保存扫描结果、手工覆盖和排除项；来源路径只保存哈希。目录更新与常驻技能使用同一把锁。手工移除不会在重建时恢复；扫描不完整时保留该来源旧记录并警告。`skills.json` 结构不变，但旧版 `notes.py` 写回超过 200 项的目录可能截断，应先升级。
- `always`：常驻技能，范围内的每条批注处理前都要先调用；`scope` 为 `all`（全部批注）/ `报告` / `讲稿`（对象含该侧，「报告和讲稿」两侧都算）/ `style`（风格优化），最多 20 个。页面「常驻技能」（`POST /api/skills/always`）或 `notes.py skills --always …` 设置；`show` / `wait` 把适用的常驻技能列进每条批注的「技能」；每批提交时把当时的名单记进 handoff 的 `alwaysSkills`。
- 两者都在生成对照页时嵌进页面，本地文件模式同样可见。文件模式下改常驻技能只存本浏览器（之后 Agent 改了名单并重建，以新名单为准）；「复制全部 / 下载 Markdown」的开头一行、「下载 JSON」的 `alwaysSkills` 都会带上，`notes.py import` 或页面「导入…」时随之写入（审阅目录里已有不同的名单时，命令行只提示、页面先询问）。
- 读 skills.json 时坏项跳过、好项保留（字符串项当「全部批注」）；页面和命令行写入时严格校验：一项里写了几个名字会拆开，超过 20 个报错。命令行同一条命令里先删（`--always-remove`）后加（`--always-add`），改范围就是删了再加。

## 分析数据

分析保存在 `analysis/<分析标识>/events.jsonl`：每行一个只追加事件，首个发起事件带 `schema`，当前状态由日志推导。问答不按批次或处理痕迹的保留上限截断。`analysis/counter.json` 分配审阅内唯一轮次号；`handoff.json` 的 `submitSeq` 为改稿、复核和分析分配共享交出序号 `order`，同秒提交也能区分先后。

分析、批注与批次共用 `.notes.lock`。从批注发起分析会同锁搁住源批注并移出待领取快照；空批次记为 `void`，不再领取。结论草稿只存分析事件，确认后才写入 `notes.json`，不新增批注草稿状态。页面引用保留稳定 `key`，转出和确认时重定位；页面删除或键有歧义时标为 `orphan`。

`GET /api/analysis` 返回摘要和队列计数，传 `?analysis=<标识>` 时追加完整状态、关联批注 `linkedNotes` 和当前线轮次上下文；再加 `&round=N` 可只读该分析任意轮次，不切线。审阅人写操作为 `/api/analysis/start|answer|submit|convert|confirm|release|activate|pause|redecide|update-note|keep-note|delete-note|seal|fork|switch-line|close|reopen|refute`，沿用 Host、Origin、JSON Content-Type、审阅身份及相关接收方校验。`start` 接受源 `noteId`，也接受没有源批注的 `focus` 和可选 `page`。服务用 `analysis` 能力标记声明支持，文件模式不提供分析。

轮次的 `line` 标明所属分析线。`assumptions` 保存带稳定标识的假设，`confirmed` 按线记录 `pending`、`confirmed` 或 `rejected`，`refuted` 与不认同分开；决策的 `assumptions` 记录直接依赖。`facts` 保存稳定标识、原文、出处及可选问题引用。`analysis-writeback --proposals` 接受旧问题列表，或含 `proposals`、`assumptions`、`facts` 的对象。新增、拆分、合并和作废均是待确认结构提议；确认前不改树，旧节点和决策保留。详细字段与处理约束见[分析操作指引](analysis.zh-CN.md)。

自由文本回答保留原话并生成稳定选项；`park` 将问题放入搁置区；`verify` 记录查证请求，`allowExternal` 缺省为布尔值 `false`。暂停和切换分析只改变焦点，不增加基线版本，也不取消已交出或处理中的轮次。`notes.py suggest-analysis` 仅写入批注的 `analysisSuggestion`，不会创建分析。

`protection` 给出本分析是否有领取中的轮次；节点的 `branch` 区分当前选择、断枝与作废。重裁或请求更新会作废本线未领取轮次，基线拒收也会作废原轮；有效原答带入同线重新出题，不重复创建已经确认的实体。已处理或作废轮次不能继续作答，领取中的合法作答不增加基线版本。

从分析转出的批注用 `tracking` 控制是否跟踪依据。依据失效只联动未处理或「结论已变」搁住的批注；已领取/复核批次中的批注不移出，已处理状态不回改。`updateRequests` 保存请求，`updates` 保存 Agent 新文本草稿，轮次的 `U:` 条目确认后才改普通批注，并把旧文和旧依据追加到 `analysisHistory`。写回对象可带 `updates: [{noteId, text, node?}]`；拒绝新文本不会覆盖原文。

`lines` 保存各线的最新节点投影，`nodes` 保持为当前线投影；决策、假设、事实与节点选项身份跨线共享。`checkpoints` 使用稳定 `cpN` 标识，包含 `line`、来源轮次、是否自动/封存及当时快照。快照含焦点、节点、决策、假设、事实、有效结论、未决与搁置问题，不递归嵌入旧检查点。封存已有检查点只改变 `sealed`，不重拍快照；从检查点分线不更换继承实体的身份。

快照的 `pendingProposals` 保留尚未确认的结构提议，分线不预建节点。推翻后节点的 `reopened` 保留原决策、原答案、假设和撤下原因，`needsReview` 包含自身与祖先的失效依赖；旧线的 `basedOnRefuted` 标记相应假设。假设不成立是全局事实，旧快照与冻结上下文仍保留当时判断。

写回对象可追加 `deadEnds`，使用稳定 `key` 提议选项或整线死局，记录完整 `reason` 及已有假设依赖。`state.deadEnds` 分配稳定 `eN` 身份，状态为 `pending`、`confirmed`、`rejected` 或 `review`；依赖推翻时同一条死局转为 `review`，不另建身份。轮次 `D:` 条目仍通过作答确认，不新增单独确认接口。下一轮按 D → U → A → S → Q 组成；死局拒绝只向页面提供理由和假设原文等安全参数，用当前语言呈现。

新轮次在 `done` / `void` 时冻结完整上下文；历史读取带 `historical: true`，保留原 `items`、`answeredItems`、回答、说明及 `writeback`。旧日志没有冻结上下文时仍可兼容推导。轮次所属线与页面当前线分开：后台领取、作答、写回及自动检查点归本轮所属线，批注有效性按页面当前线同步。`closed` 拒绝作答和状态修改，重新打开会排队新请求；没有分析删除操作。

JSON 与 Markdown 导出都不包含分析事件、问答、问题树或轮次队列。批注 JSON 可保留 `held` 及来源、依据引用，但不能据此恢复分析；JSON 仅备份批注与常驻技能，不是整份审阅归档，完整保留需备份审阅目录。Markdown 沿用旧文法，不保留分析关联和搁住原因，导入后按未处理批注解释。

## 审阅目录里的文件

| 文件 | 谁写 | 用途 |
|---|---|---|
| `index.html` | build_viewer.py | 对照页 |
| `review.json` | build_viewer.py | 审阅标识 `reviewId`（页面据此认服务，重建不变；目录被复制后重建会换新）、审阅名 `name`（`--name`，默认取标题）、导出标签 `namespace`（审阅名 + 标识前 4 位）、`reviewDir`、页码/键/标题、源文件路径（`sources` 相对审阅目录，`sourcesAbs` 绝对路径兜底）、构建参数（`--rebuild` 用） |
| `notes.json` | 服务 / notes.py | 批注当前状态（以它为准） |
| `notes.jsonl` | 服务 / notes.py | 操作日志 |
| `handoff.json` | 服务 / notes.py | 改稿提交、处理状态与共享交出序号 |
| `analysis/<分析标识>/events.jsonl` | 服务 / notes.py | 只追加的分析事件，推导问题树、轮次、决策与结论草稿 |
| `analysis/counter.json` | 服务 / notes.py | 审阅内唯一轮次号分配 |
| `skills.json` | 生成器 / 服务 / notes.py | 技能目录与常驻技能（可选） |
| `.skill-sources.json` | 生成器 / notes.py | 技能扫描来源、手工覆盖与排除项（可选） |
| `.snapshots/batch-N/{base,draft}/` | notes.py | 初改前后的源文件快照，`notes.py diff` 用（含源文件内容，按经营数据对待） |
| `server.log` | 服务 | 启停、改动、拒绝原因代码、错误（请求字段已过滤，但仍属不可信数据） |
| `.annotation-server.json` | 服务 | 运行中的 pid、端口、地址、是否配了钩子；停止时删除 |
| `.annotation-serving.lock` | 服务 | 支持保险箱的平台在服务运行期间持有共享锁。即使临时端口的状态文件丢失，也拒绝移动或遗忘活动审阅 |
| `.annotation-stop.json` | `serve.py stop` / 服务 | 审阅级停止标识、`stopping` / `stopped` / `incomplete` 状态与各组件确认；私有原子写入，显式启动才解除停止，不写入台账 |
| `.annotation-wait.<pid>.json` | notes.py wait | 每个等待进程登记 pid 和阶段 draft / review / any。带绑定的认领等待另记身份、有效期和 `events`（`batches` 只收批次，`analysis` 也收分析轮次）。旧版缺少此字段时无法确定接收范围。结束时删除，进程已退出的视为没有 |
| `.annotation-listener.<绑定>.lock` | notes.py wait / ensure-wait | 绑定会话的监听锁：接收全部提交的认领型等待（`--events analysis`、阶段 any）运行期间独占持有，并写入自己的 pid，正常退出时清空；进程退出即由系统释放，`ensure-wait` 据此判断监听是否存活；文件本身保留 |
| `.notes.lock` | 服务 / notes.py | 文件锁 |

这些文件都可能含被审阅材料的内容，跟材料一样对待：不进 git、不外发。工具新建的文件权限为 0600。

## 审阅台账（审阅目录之外）

`~/.annotation-everything/reviews.json`（环境变量 `AE_HOME` 可改目录；目录 0700、文件 0600），按审阅标识记录：

```json
{"version": 1, "reviews": {"acd0afb38465ebe1": {"dir": "/…/v7-review", "port": 8765}}}
```

- 只存标识、审阅目录绝对路径、专属端口（`null` 表示还没启动过）。审阅名、运行与提交状态由 `serve.py list` 现场从审阅目录读。
- 生成对照页、启动服务、运行 notes.py 时登记；目录搬家后按标识更新路径。专属端口第一次 `serve` 时分配，只有 `serve.py forget` 或 `serve.py prune` 才释放。
- 写入在 `~/.annotation-everything/.reviews.lock` 文件锁下读改写，原子替换；读不加锁。文件损坏时不会被覆盖，相关命令只警告、照常干活。**不要手改**，用 `list` / `forget` / `prune` / `--claim-port`。
- 复制出来的审阅目录（原目录还在、标识相同）不会顶替原条目，`--rebuild` 换了新标识后才登记。

## 失效台账清理

`serve.py prune --stale [--list] [--under 目录 | --all]` 实际清理时使用一次台账排他锁，预览读取台账快照。默认只选 `/tmp/`、`/private/tmp/`、`/var/folders/`（Windows 上为 `tempfile.gettempdir()`、`%TEMP%`、`%TMP%`，包括符号链接解析后的路径）下目录不在的条目。`--under` 选范围内全部失效条目，`--all` 选全部失效条目。`--list` 不改台账或元数据，空 `AE_HOME` 也不会在预览时创建。与 `--delete-metadata` 同用时，预览会检查当前运行状态，跳过运行中的审阅。

总览首页用 `POST /api/overview/prune` 提交 `{reviewIds, allStale, deleteMetadata}`。服务端套用启动时的 `--under` 范围，在台账锁内复核每个目标。`reviewIds` 固定确认框里的目标。响应包含 `removed`、`metadataDeleted`、`metadataPreserved`、`metadataErrors` 和 `skipped`。打开目录用 `POST /api/overview/reveal` 提交 `{reviewId}`，只接受范围内目录仍存在的标识不符条目。系统文件管理器启动失败、返回非零退出码或超时未确认时，接口返回 `500 overview-reveal-failed`，总览提示复制完整路径并手动打开。

`--delete-metadata` 必须配合 `--under` 或 `--all`。该选项和总览对应动作只删除归档、接收方绑定、投递、等待和停止状态文件，不删除审阅目录、批注或材料。目录含另一个有效 `reviewId` 时保留元数据并报告 `owned-by-other-review`；manifest 不可读、缺失或结构无效时也保留元数据。运行状态结构无效时保留元数据；有存活服务时同时跳过元数据删除和台账移除。删除前用目录文件描述符固定目标，并持有 `.annotation-metadata.lock`；manifest 和运行状态写入方使用同一把锁，最终检查、台账提交和隔离区清理都在临界区内。目标文件先移入私有隔离区再提交台账，提交前失败用 no-replace 硬链接恢复；冲突同时保留新文件和隔离区旧文件并报告路径。提交后清理失败在 `metadataErrors` 返回隔离路径。总览提供复制完整路径和打开目录的备份入口。

## 审阅总览停止

总览客户端用 `POST /api/overview/stop` 提交 `{reviewId, scope}`，其中 `reviewId` 是目标审阅的完整标识，`scope` 取 `workspace` 或 `all`。看到尚未确认的数量后，第二次确认可再带 `acceptUnconfirmedSaves`，语义与 `acceptUnconfirmed` 相同，数量写在请求体里。`X-AE-Review` 仍指托管总览的审阅。成功响应中的 `reviewId` 指目标，`stop` 包含操作状态和组件结果。`GET /api/overview` 的每行也提供 `stop`，按目标持久状态刷新。`overview-stop` 声明总览停止能力，`stop-save-protection` 声明保存回执能力。

批量停止在确认时记录范围和目标审阅标识。总览逐份发送同一停止请求，并在原标签页的会话存储中保留最近一次批量结果。请求响应或持久状态确认停止过程完成后，总览才将目标计为已停止。

目标页面用同源 JSON `POST /api/server/save-protection` 登记浏览器存储来源。停止期间，目标服务返回带 `stopId` 和尝试令牌的保存请求。页面在本机浏览器补传队列后提交同一请求的回执。`.annotation-save-pages.json` 在审阅目录内私有写入登记信息，包含随机标识和本机来源。页面失联或回执失败时，目标服务保持可用，便于重试。

页面用 `changed: true` 上报排队操作，服务返回本页的 `changeToken`。补传成功且队列与失败列表都为空时，页面用 `drained` 交回最新令牌。该回执只核销本页的改动，停止时仍需单独回执。未写进共享队列的操作另报 `pageOnly: true`，对应的页面登记跨重启保留，其他标签页不能代为确认。

按范围确认使用 `saveDecision`，包含 `kind`（`history` 或 `silent`）、正整数 `count` 和停止快照的 `revision`。离线清理时，私有登记文件的 `historyOffer` 保存停止标识和可清理存储集合的摘要，供下次确认核对。

## 导出与导入（批注摘要）

页面「批注 → 复制全部 / 下载 Markdown / 下载 JSON」与 `notes.py export` 输出同一种文法；页面「导入…」与 `notes.py import` 读它。页面和命令行各有一份实现，遵守同一份规范（Python 实现在 `scripts/export_format.py`，页面在 `viewer_template.html` 的「导出 / 导入」一节）。

```markdown
<!-- annotation-everything export v1 lang=zh-CN -->      ← 第一行：格式版本与内容语言
# 批注 · 示例报告
导出时间：2026-10-31 09:34:00；共 5 条（未处理 3），涉及 2 页
报告上的标注：标点是一个点，框选是一块区域；坐标为相对页面左上角的百分比（横向 x、纵向 y，宽、高）。
常驻技能（每条批注按范围处理前都先调用）：humanizer-zh（讲稿）

## 第 3 页｜结论：收入增长 12%
1. 【报告·标点 1（x 38.8%，y 59.8%）】把 +12% 改成「同比 +12%」
   第二行也要改
   > 引用（报告）：+12%
2. 【讲稿·框选 2（x 5%，y 20%，宽 60%，高 30%）】【已初改·待复核】改为：删掉整段
   > 引用（讲稿）：原句甲乙
   初改说明：已缩短
   风格优化：框选处
   位置线索：table「渠道」
   技能：humanizer-zh、dataviz
   ↔ 另一侧（报告·相同）：对应句子
```

英文导出是同一份文法的对照翻译，只翻译系统包装文字；用户正文、引用、处理说明和技能名称保持原文：

```markdown
<!-- annotation-everything export v1 lang=en -->
# Annotations · Sample review
Exported 2026-10-31 09:34:00; 5 notes (3 open) across 2 pages
Marks on the report: a pin is a point and a region is a box; coordinates are percentages from the top-left corner of the page (x across, y down, width, height).
Persistent skills (run before every note within scope): humanizer-zh (Script)

## Page 3 | Conclusion: revenue up 12% YoY
1. [Report · Pin 1 (x 38.8%, y 59.8%)] Change +12% to "YoY +12%"
   > Quote (Report): +12%
2. [Script · Region 2 (x 5%, y 20%, w 60%, h 30%)] [Drafted] 改为：删掉整段
   > Quote (Script): 原句甲乙
   Draft note: 已缩短
   Style: Region
   Position hint: table「渠道」
   Skills: humanizer-zh, dataviz
   ↔ Other side (Report · identical): 对应句子
```

- 第一行的标记声明格式版本 `v1` 与内容语言（`zh-CN` / `en`）。 开头三行（标题、计数、标注说明）只给人看，不参与解析；其中「未处理 / open」与页面一致，把已初改·待复核也算作还没定稿。**解析按标记选文法，与导入界面的语言无关**：中文导出在英文界面、英文导出在中文界面都能导入，落库的协议值一致。
- 文法里的字面量（页头、`【】` / `[]`、`引用` / `Quote`、`风格优化` / `Style` 等）写死在实现里，**不从界面词典取**。改界面文案不会改变已发布的交换文法；要改文法就升版本号，旧工具会明确报「不支持 v2」而不是猜。
- 中文文法与 0.3 以来的旧格式逐字相同，只多一个标记行，所以旧工具读新的中文导出与读旧导出没有区别。**旧工具读不懂英文导出**：它找不到 `## 第 N 页｜` 页头，会报「没找到批注」。升级 `notes.py` 和对照页到同一版本即可。
- 没有标记的文字按旧中文格式读；没有标记又读不出批注的算「无法识别」，导入时给出明确提示，不猜、不静默丢弃。
- 对象为空时写固定字面量 `未指定`（两种语言都一样，它是文法的一部分，不是界面文案），导入时原样成为 `target`。

### Markdown 的往返范围

逐项声明（都有对得上的合成用例，见 `tests/test_export_format.py` 与 `tests/e2e_browser.py` 的 `export_import_checks`）：

| 字段 | 写法 | 往返 |
|---|---|---|
| 页码与页标题 | `## 第 3 页｜标题` / `## Page 3 \| Title` | 支持 |
| 对象 | `【报告】` / `[Report]`，`报告` / `讲稿` / `报告和讲稿` | 支持，导入还原成中文存储值 |
| 正文（含多行） | 条目的方括号之后；换行后缩进 3 空格 | 支持，但受下面「三条限制」约束 |
| 状态 | `【已处理】` / `[Resolved] `、`【已初改·待复核】` / `[Drafted] ` | 支持 |
| 标注 | `·标点 N（x ..%，y ..%）` / ` · Pin N (x ..%, y ..%)`；框选同理，带宽高 | 支持，坐标数字不改写 |
| 引用与来源 | `> 引用（报告）：` / `> Quote (Report): ` | 支持；引用里的换行折成一行 |
| 处理说明 | `处理说明：` / `初改说明：`，英文 `Resolution: ` / `Draft note: ` | 支持 |
| 风格优化 | `风格优化：整页 / 标点处 / 框选处` / `Style: Whole page / Pin / Region` | 只写范围标签；0.3 那种把坐标写在 `区域（x ..%）` 里的写法只读不写 |
| 位置线索 | `位置线索：` / `Position hint: ` | 支持 |
| DOCX 段落定位 | `DOCX 定位：v1 引用 · 段落 6（paraId 1A000007，摘要 54f68cf0074a） · 字符 12–30 · 运行 1 · 来源 选区 · 指纹 …` / `DOCX location: v1 quote · paragraph 6 (paraId 1A000007, digest 54f68cf0074a) · chars 12–30 · run 1 · source selection · fingerprint …` | 支持 v1；更高版本只写版本号，完整内容在 JSON 备份里，导入时略过这一行 |
| 本条指定的技能 | `技能：` / `Skills: ` | 支持；带 `（常驻·范围）` 来源标签的项不写进单条（常驻技能走开头那一行） |
| 另一侧对应句 | `↔ 另一侧（报告·相同）：` / `↔ Other side (Report · identical): ` | 支持 |
| 常驻技能 | 开头 `常驻技能（…）：` / `Persistent skills (…): ` | 支持，范围还原成 `all` / `报告` / `讲稿` / `style` |
| 痕迹、孤立页警告、页面键不一致警告、来源标签 | — | **不进交换格式**；它们在 `notes.py show` 的阅读输出里 |

Markdown 不是完整审阅归档：不保存 `id`、时间戳、处理痕迹和批次。JSON 保留完整批注结构，但不包含分析、提交记录或源文件快照；完整审阅需备份审阅目录。

#### 从 0.3 继承下来的三条限制（都有用例钉住，改动要先改测试）

批注正文是自由文本，而元信息行和正文共用同一套「3 空格缩进」，所以下面三种写法会被按元信息读。**这是 0.3 以来就有的取舍，不是本次引入的回归**；没有去改它，是因为改解析规则会动到已经发布的中文导入文法（旧工具读新导出必须和读旧导出一样），而本 issue 允许把兼容限制记录下来。三种情况页面和命令行行为完全一致。

1. **正文里某一行（去掉缩进后）读起来像元信息行**——`风格优化：…`、`处理说明：…` / `初改说明：…`、`技能：…`、`位置线索：…`、`↔ 另一侧（…）：…`、`> 引用…`——这一行不再算正文，并写进对应字段。导出的元信息行排在正文续行之后，所以批注真有的字段不会被同形的正文行改掉；但批注**本来没有**这个字段时，会凭正文造出一个来：引用被造出来会改掉重复判定，快捷修改的 `edit.from` 也会跟着变。「先一句结论、下面 `> 引用（…）：原句`」这种写法请改用 JSON 导出，或把引用行挪到批注之外。
2. **多行正文里的空行会被丢掉**（导出时空行也写 3 空格，导入时空白行不算续行）；正文末尾的换行同样不保留。
3. **正文以状态标记开头**（`【已处理】` / `【已初改·待复核】`，英文 `[Resolved] ` / `[Drafted] `）时，开头那段会被当成状态——一条未处理意见可能被导成已处理，之后默认导出就不再包含它。写完批注尽量避免以这几个字开头。

要原样保留这类内容，用 JSON 导出（`notes` 是原始对象，不做任何文本解析）。


### JSON

页面「下载 JSON」与 `notes.py export --format json`：

```json
{"version": 1, "reviewId": "…", "name": "审阅名", "namespace": "导出标签", "lang": "en",
 "notes": [ …整份 notes，协议值原样… ], "alwaysSkills": [ … ]}
```

- `notes` 是 `notes.json` 里的原始对象，`target`、`status`、`scope` 等协议值不改写；`lang` 记录导出时的内容语言，是新增的元信息，**旧消费者按 key 读取、直接忽略即可**。
- 页面下载的 JSON 始终是整份批注；命令行的 `--all` / `--page N` 对 Markdown 和 JSON 一样有效，默认只含未处理。
- 身份核对、去重、更新与冲突提示不变：`reviewId` 与目标审阅不同时 `notes.py import` 拒绝（`--force` 强制），页面「导入…」先问；同 id 而导入方更新得更晚的才覆盖，否则跳过；内容相同（页码、对象、正文、引用、标注、是否风格优化）算重复。
- 用户按已支持方式编辑导出后再导入，**以看得见的正文为准**：Markdown 的正文是唯一内容，没有隐藏副本；JSON 里只改 `text` 时，结构化的快捷修改（`edit`）从 `text` 重新推导，不会写回改之前的内容。
- 「未能保存」与「其他审阅的未保存改动」的下载另带 `ops`（原始改动队列，供核对）。

### 命令行

```bash
python3 $S/notes.py export 审阅目录 [--lang zh-CN|en|auto] [--format md|json] [--all] [--page N] [--out 文件]
python3 $S/notes.py import 审阅目录 批注文件.md|json [--force]
```

`--lang` 的优先级与 `show --locale` 相同：`--lang` > `AE_LOCALE` > 审阅里存的 `locale` > 中文。默认只导未处理，`--all` 含已处理。不带 `--out` 时打印到标准输出；`--out` 指定完整文件路径，不接受目录。页面下载的文件名保留审阅识别 `namespace` 和 12 位紧凑 UTC 时间，只有按语言换的前缀会变（`批注_` / `annotations_`）；导出时间写本地时间 `YYYY-MM-DD HH:MM:SS`，两种语言同一格式，时间戳、数值和坐标都不随地区格式改变。

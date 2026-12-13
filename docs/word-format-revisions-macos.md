# Word 格式修订的逐项裁决实验

2026-12-13 · [#225](https://github.com/hezhongtang/annotation-everything/issues/225) · macOS 26.7.3，Word 16.115.3，Office.js 报告 Mac 16.115.1129.3。

**结论**　隔开目标时，12 种格式各有一条接受样本和一条拒绝样本，24 条都能保存、重开并逐条裁决。连续两段设为相同的段落格式时，Word 把每对显示为一条修订。在第二个居中段里点一次 Word 的「拒绝」，两段一起恢复为左对齐。当前不能承诺每条建议都能由收件人单独裁决。按 #225 的首步约定暂停功能接入，保留全部属性，等待范围决定。

## 复现方法

1. 用 [DOCX 合成工具](../fixtures/docx/make_sample.py) 中的 `Doc.r`、`Doc.p` 和 `package` 自行构造两份本地文档。直接运行该脚本生成的默认样例含有旧修订和批注，不适合此实验。第一段放唯一对照串，随后按下表顺序，每种属性各放两段 `AE225 <属性> accept example` 和 `AE225 <属性> reject example`。连续组共 25 段。间隔组在每个目标后再放一个不修改的 `AE225 separator`，共 49 段。每个目标初始为一个文本游程，字符和段落初值见表，行距为固定 15 磅。两组均无旧修订或批注。
2. 按 [Mac 侧载说明](word-taskpane-prototype.md) 准备本机 HTTPS 服务和侧载清单。按下述读写步骤另建临时 Office.js 实验页，仓库交付的窗格没有实验按钮。限定到两个合成文件，核对路径、对照串、全部段落文字、段数、修订跟踪 `TrackAll` 和空修订集合。Word 使用「所有标记」。在首段末尾用 `insertText(" CONTROL", "End")` 创建唯一的 `Added` 对照修订。当前本机文件未取得可用的 `coauthoring.me.name`，用 Word 同次生成的对照修订的非空作者逐项比对。只记录是否一致。
3. 每段只改一个属性。字符属性写到 `paragraph.getRange("Content").font`，段落属性直接写到 `paragraph`。每次单独执行 `context.sync()`，再读属性、段落文字和 `paragraph.getRange("Whole").getTrackedChanges()` 的类型与作者。对照段不参与格式裁决。
4. 保存、关闭、重开。先只读核对各段，并用 `document.body.getTrackedChanges()` 和每条修订的 `getRange().text` 核对总数与跨段范围。按文档顺序逐段重新取得修订，对署名相符的 `Formatted` 调用 Word 的 `accept()` 或 `reject()`。逐次同步并回读，再保存、关闭、重开间隔组。另取连续组待审副本，只用 Word 自带「审阅 → 更改」测试收件人操作。
5. 用标准库 `zipfile` 和 `xml.etree.ElementTree` 读取各份保存件的 `word/document.xml`，核对正文、对照修订、`w:rPrChange`、`w:pPrChange` 和作者。实验页、证书、原始文件和实际署名均不入库。

## 逐项记录

下表的类型、署名、重开、接受和拒绝列均为**间隔组**实测。每行两份目标均在重开后保留相应格式修订。接受、拒绝列记录裁决后再次重开的 Office.js 读数。最后一列是**连续组**整篇回读时两个相邻目标的情况。

| 属性 | 原值 | 写入值 | 类型 | 同对照作者 | 重开 | 接受后 | 拒绝后 | 连续组 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 加粗 `bold` | false | true | Formatted | 是 | 保留 | true | false | 两条 |
| 斜体 `italic` | false | true | Formatted | 是 | 保留 | true | false | 两条 |
| 下划线 `underline` | None | Single | Formatted | 是 | 保留 | Single | None | 两条 |
| 字号 `size` | 11 | 16 | Formatted | 是 | 保留 | 16 | 11 | 两条 |
| 字体 `name` | Arial | Times New Roman | Formatted | 是 | 保留 | Times New Roman | Arial | 两条 |
| 字色 `color` | #000000 | #FF0000 | Formatted | 是 | 保留 | #FF0000 | #000000 | 两条 |
| 高亮 `highlightColor` | null | #FFFF00 | Formatted | 是 | 保留 | #FFFF00 | null | 两条 |
| 对齐 `alignment` | Left | Centered | Formatted | 是 | 保留 | Centered | Left | 一条跨两段 |
| 左缩进 `leftIndent` | 0 | 24 | Formatted | 是 | 保留 | 24 | 0 | 一条跨两段 |
| 右缩进 `rightIndent` | 0 | 24 | Formatted | 是 | 保留 | 24 | 0 | 一条跨两段 |
| 首行缩进 `firstLineIndent` | 0 | 18 | Formatted | 是 | 保留 | 18 | 0 | 一条跨两段 |
| 行距 `lineSpacing` | -15 | 24 | Formatted | 是 | 保留 | 24 | -15 | 一条跨两段 |

间隔组重开时共有 24 条 `Formatted` 和 1 条对照插入。裁决后再重开只剩对照插入，12 个接受项保留新值，12 个拒绝项恢复原值。正文与分隔段逐字一致。数值记录保留 Word 自身读数，包括固定行距的负号。

## 为什么必须核对收件人的操作

- **连续组的整篇回读**只有 19 条 `Formatted`。按目标从 1 起计，对齐、左缩进、右缩进、首行缩进和行距分别覆盖 15–16、17–18、19–20、21–22、23–24。每对的第二段写入后值已变，单独查询该段却得不到修订。保存重开后仍然如此。
- **连续组的逐段接口**先在第一段的范围内接受，再查询第二段，此时能单独取到第二段修订并拒绝。按此顺序，12 对都能得到预期新旧值，目标文字不变。这个顺序不能证明用户能自由选择裁决顺序。
- **Word 自带按钮**在连续组待审副本中，把插入点放在第二个居中段内，只点一次「拒绝」并保存。两个段落都失去居中设置，两处段落修订也同时消失，其余 8 处段落修订保留。随后选择「接受」处理缩进，后续保存件中左右缩进各自两段都已裁决。未逐一用功能区复测所有属性组合。
- **文件记录**两份待审件各有 18 个字符格式变更节点和 10 个段落格式变更节点。高亮每段拆成 3 个字符变更节点。所有变更节点的作者都与对照插入一致。文件节点数、Word 整篇修订数和可独立裁决的条数需要分别核对。

## 保存件摘要

| 本机合成保存件 | SHA-256 |
| --- | --- |
| 连续组待审 | `770ff8396fc1ee1d6fbbc638ee120230b05a23aefc3ae3f3dc9c5af772c7ffd0` |
| 连续组仅点一次拒绝 | `4f09d82c1e95c37e53098b4c55d1ec93f928aeccf1e1fe72b7c7d184ea0fc47f` |
| 连续组按段依序裁决 | `14f96a3cfcf415baa82b5012e4ffe2b131878932dcd558692da7e316faae55c1` |
| 间隔组待审 | `d7a8713645313450e610a8874c6a7d4be7cd3031282ef3ddaa566134c220a34d` |
| 间隔组裁决后 | `1fec408530b76793c4bd5daf7501ea42d35d594d39c3c3ce35f51c39e74e828b` |

结论仅覆盖上述 Word 版本、普通正文、英文样例、指定属性值与操作顺序。没有验证 Windows、独立收件设备、同一游程叠加多种属性、旧批注或旧修订冲突，也没有启用格式建议交回或写入。

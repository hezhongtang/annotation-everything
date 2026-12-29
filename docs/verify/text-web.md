# 模板、窗格和文档的只读试行

在开发检出根目录准备独立的 Web 解析器，再按[试行入口](text-trial.md)运行。安装限开发目录，禁用依赖脚本。嵌套视频样例无须安装依赖或打开入口。

```sh
npm ci --ignore-scripts --no-audit --no-fund --prefix tools/text-web
python3 verify.py plan --group text-trial --phase development
python3 verify.py run --group text-trial --phase development --no-reuse
```

试行 CI 使用 Node 22.16.0。开发与 CI 共用 [package-lock.json](../../tools/text-web/package-lock.json)，直接依赖为 Babel parser、traverse 7.29.14，globals 17.4.0 与 css-tree 3.2.1。Python 仅用标准库。仓库试行会校验安装版本，实测运行时版本、片段数、退出码和耗时见 `text-trial.json` 的 `steps`。缺 Node、版本不符、解析器崩溃或超时时，对应片段记 `web.tool` 受阻。检查安装、锁文件和路径后重跑。试行不改变产品门禁，独立的开发工具不随技能安装。

## 诊断和复核

| 范围 | 怎样判断和恢复 |
| --- | --- |
| D06 模板 | `html.placeholder` 核对插槽及标题两处复用，使用单行合成值保留源行。按 `html.tag`、`html.duplicate-id`、`html.reference` 核对嵌套、全页 ID、本地引用和页内锚点。资源只能来自允许的 Git 清单。 |
| D06 样式 | `css.syntax`、`css.property`、`css.value`、`css.duplicate`、`css.reference` 定位声明、语法和资源。保留自定义变量、前缀和不同值的回退。新语法与实际呈现由浏览器补验。 |
| D06 / D07 脚本 | `js` 和 `tsx` 的 `syntax`、`import`、`undefined` 对应语法、字面量导入及未定义名。`unused` 仅提示。按 `fragment` 区分页面脚本、模块、tools 下的 Node 模块、CommonJS、测试替身和 TSX。核对最近的 package.json、跟踪的相对路径及宿主全局。只分析语法树，不执行待检代码。动态拼接、运行时注入、导出成员与 TS 类型留待项目复核。 |
| D07 窗格 | `word.fragments` 核对拼装标记和四份来源。按 `word.namespace`、`word.id`、`word.resource`、`word.path` 核对 OfficeApp、VersionOverrides、bt、resid 类型与本机 HTTPS 路由。`word.host` 保留实机待验，需在 Word 核实加载、绑定和修订。 |
| D08 文档 | `markdown.level` 提示标题跳级，允许讲稿直接进入第三级页头。`markdown.fence`、`markdown.link`、`markdown.anchor` 核对反引号与波浪线围栏、行内和定义式本地链接、标题重复后缀及显式锚点。普通说明、技能、讲稿与判分标准的用途跟随清单。代码示例保留。扫描器不联网。已有外链超时记录可通过环境变量 `AE_TEXT_LINK_TIMEOUTS` 按行传入 URL，匹配时仅记 `markdown.remote-timeout` 提示。 |
| D08 / W08 双语同步 | `docs` 和 `svg` 规则核对产品版本、徽章及替代文字、对应头图、SVG 命名空间、ID、资源和语言线索。专名、语义及视觉仍由人核实。版本变动时，试行 CI 从事件读取基线 SHA、PR 正文与里程碑，核对 `Closes #编号` 和 `v版本`。本地优先比较 origin/main，未配置远端时可与 HEAD 比较工作树。`release.evidence` 表示缺证，审查者仍要在 GitHub 确认实际关联和关闭状态。 |

## 选型及改写边界

合成测试比较了语法树与纯结构检查。平衡的括号仍可能包含非法声明或未定义名。Babel 与 css-tree 在一个子进程中解析整批片段，能够分别定位这类缺陷，并保持测试局部假对象、合法回退和非脚本数据块可用。模板与 Markdown 的项目语法、清单命名空间及跨文件引用由 Python 核对。针对 Ruff 0.17.5 的两步结果均采用结构化诊断，格式差异按行记录，旧的纯文本提示不足以识别当前输出。

`web.format` 试行范围限文首可判定的分隔空格，包括首个标签与属性、代码声明、简单 CSS 选择器和普通文档标题。在内存副本比较，绝不写回。模板里的脚本、样式、中文换行、讲稿页头、示例、快照和坐标都保留原文。Markdown 的 Python 围栏只归 Ruff，其余围栏不交给排版器。其余排版暂不自动规范化。

[合成回归](../../tests/test_verify_text_web.py)通过扫描入口验证错误、合法输入与缺证。格式用例逐份比对一次差异、再次处理的零差异和工作树原字节。开发机装好工具后运行 `python3 verify.py run tests.test_verify_text_web --phase development`。未安装时涉及真实 Node 解析的用例会标注跳过，其余结构、缺证及保护用例独立执行。

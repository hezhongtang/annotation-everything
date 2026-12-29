# 配置、事件、脚本和 Git 规则的只读试行

[受控文本试行](text-trial.md)按用途调用 [verify_text_config.py](../../verify_text_config.py)。规则覆盖 #270 的 D09、D10、D11 和 W02。开发检出使用 Python 3.11 以上与本机 Git。较早的 Python 3.9 和 3.10 另需开发依赖 `tomli==2.2.1`。在开发虚拟环境安装固定版本的工具，确保安装目录在 PATH 中。检查全部类型时也需准备 [Web 工具](text-web.md)。

```sh
python3 -m pip install --only-binary=:all: PyYAML==6.0.3 shellcheck-py==0.11.0.1
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
python3 verify.py plan --group text-trial --phase development
python3 verify.py run --group text-trial --phase development --no-reuse
```

确认计划只列出 text-trial 后执行最后一步。也可用本机版本完全匹配的 ShellCheck 0.11.0 和 actionlint 1.7.12。只有[独立试行](../../.github/workflows/text-trial.yml)准备这组 CI 工具，正式 CI、发版与 AE 运行时不依赖它们。工具缺失、版本不符、超时、输出不可判读时保留对应的受阻范围，修复环境后用同一输入复跑。已完成的试行仍可有诊断。

## 读报告和复核

在运行目录的 `text-trial.json` 中查 `issues` 的文件、行、规则与 `fragment`。键缺失时对应文件没有原始行，用词典键定位。按 `steps` 核对专项执行数和耗时，ShellCheck、actionlint 另有逐文件版本、状态、退出码和耗时。分类汇总见 `coverage`。

| 用途 | 排查与边界 |
| --- | --- |
| JSON 与双语词典 | 语法检查先保留键对，再定位同一对象内的重复键和非标准数值。词典对照 locale、字符串值、命名占位符与计数分支。英文保留 one 与 other，中文计数只留主键。强制的全局词典契约仍由 `tests/test_i18n_catalog_contract.py` 负责。 |
| JSONL | 按物理 LF 分行，损坏行不阻止后续诊断。批注操作的 rev 递增，交接操作允许只有 seq。导入、重映射与成批操作按实际协议核对。分析事件首行须有 started、schema 和标识。新事件用 UTF-8 与 LF 追加，保留历史行和已有换行。 |
| YAML | PyYAML BaseLoader 保留 on 字面量，按节点定位重复键和语法问题。Actions 另由 actionlint 检查表达式、依赖和脚本，按受控清单核对本地 uses，简单脚本路径失配只提示。动态目录、折叠块与非 Shell 脚本需人工复核。表单核对必填字段、ID 与选项。评测核对 1.1 版本、名称、预期和本用例的受控脚本引用。 |
| TOML | 用 tomllib 或锁定 tomli 校验语法与重复键。pyproject.toml 的 required-version 与 verify.py 的 RUFF_VERSION 应一致。 |
| Shell 和 Git 钩子 | 按 shebang 选择 ShellCheck 方言，核对 Git 钩子可执行位。子进程在空目录仅读标准输入，不启用外部源码或用户 RC。Actions 中的 run 由 actionlint 调用 ShellCheck。既有 CI 摘要中包裹占位符的 Markdown 反引号和两处钩子 read 语句中的三个协议占位变量按原文识别为例外。其他位置的相同规则照常提示。 |
| Git | 只复制根规则到隔离空仓库。用 check-ignore 核对办公文件、批注、密钥与合成样例的有效匹配，用 check-attr 核对 LF、CRLF 和二进制属性。按完整历史验证 blame 清单提交存在，浅克隆缺对象记受阻。原有 main 提交、推送、删除及引用更新保护保持不变。检查不运行待检钩子，也不修改用户配置。 |

## 格式与复现

`config.format` 仅在内存副本中试算普通 JSON 行首键的冒号前空格、普通 TOML 首行简单赋值的等号两侧空格。检查前后均可解析且值相同才提示。仅改结构空格，不重建字符串或数值。受保护的词典、事件、样例、工作流、脚本、钩子与 Git 规则不参与改写。YAML 触发条件、表达式、块文本、解释器、here-document 和 Git 规则顺序按原字节保留。

[合成用例](../../tests/test_verify_text_config.py)覆盖失败、恢复、工具缺失和重复处理。复跑用 `python3 verify.py run unit-related tests/test_verify_text_config.py --phase development --no-reuse`。检查跳过清单，缺试行专用工具时须在已准备环境中补验。验证时无需启动 eval、工作流或任何待检脚本。

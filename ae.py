#!/usr/bin/env python3
"""annotation-everything 统一管理命令：维护技能副本与管理保险箱。

用法：
  python3 ae.py install [--target 目录]
                                    # 把技能本体复制为技能副本；缺省装到 ~/.claude/skills（CLAUDE_SKILLS_DIR
                                    # 可覆盖），--target 指定技能目录的根（副本装在 <目录>/annotation-everything）
  python3 ae.py install --link codex,agents,zcode,antigravity,gemini-cli
                                    # 同时在这些 Agent 的技能目录里建指向技能副本的软链接；
                                    # --link 也接受 名称=路径（如 cursor=~/.cursor/skills）为任意目录建链接
  python3 ae.py doctor [--json] [--target 目录]
                                    # 体检：逐项检查并给出级别与修复命令；--target 定位自定义位置的副本。
                                    # 已登记宿主目录里的实目录副本只警告，不删除
  python3 ae.py repair [--dry-run] [--forget-stale] [--stop-orphans] [--replace-with-links] [--target 目录]
                                    # 修复体检发现的问题：先打印计划；安全项自动修，
                                    # 删除台账失效记录、结束残留服务、把实目录换成软链接需显式参数
  python3 ae.py uninstall [--purge] [--stop-servers] [--target 目录]
                                    # 删除技能副本与指向它的链接；默认保留审阅台账（--purge 一并删除），
                                    # 任何情况下不动审阅目录；检测到 serve.py 在运行会拒绝（--stop-servers 先结束）

  python3 ae.py vault {create,unlock,lock,status,config,passwd,destroy}
  python3 ae.py vault move-in <审阅>
  python3 ae.py vault move-out <审阅> --to <目录>
                                    # 管理 macOS 保险箱，status / config 可加 --json

  以上命令都可加 --locale auto|zh-CN|en（也可写在子命令后面）：界面语言优先用显式参数，
  再是环境变量 AE_LOCALE，都没有则中文；只有 auto 才读 LC_ALL / LC_MESSAGES / LANG。

约定：
- 只用 Python 标准库，语法兼容 Python 3.9；
- 退出码：0 全部通过或只有警告，1 有失败项，2 命令自身出错；
- 安装记录只写在技能副本里，不进仓库；
- doctor --json 的 category / level / code 是给旧消费者读的判定字段，恒为中文、不随语言改值；
  新增的 status / category_id 是语言无关的判定字段，`locale` 说明 message 用的哪种语言。
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import errno
import getpass
import hashlib
import http.client
import importlib
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from typing import Callable, Optional

APP = "annotation-everything"
SKILL_NAME = "annotation-everything"
SKILL_SRC = Path("skill") / SKILL_NAME
RECORD_NAME = ".install-record.json"
SERVE_PY = SKILL_SRC / "scripts" / "serve.py"
# 已登记的宿主技能目录，相对用户主目录。名单取 skills CLI 的全局目录表（2026-11-17），
# 并纳入 Antigravity（~/.gemini/config/skills）与 Gemini CLI（~/.gemini/skills）这两个不同目录。
# Codex 仍走 CODEX_HOME（默认 ~/.codex/skills），不改成 ~/.agents/skills。
# 多家共用同一路径的只登记一次：~/.agents/skills 用 agents，Antigravity 的目录用 antigravity。
# 新目录只解析主目录下的固定相对路径，不读 XDG_CONFIG_HOME、GROK_HOME、HERMES_HOME、
# AUTOHAND_HOME、VIBE_HOME、CLAUDE_CONFIG_DIR 或 APPDATA。那些变量指向主目录外时，
# 视为未登记的自定义目录，不扫描。CODEX_HOME 与 CLAUDE_SKILLS_DIR 保持原有覆盖。
# 自动更新不读这张表，仍只替换正在执行更新脚本的那一份副本。
_SKILL_ROOTS = (
    ("agents", (".agents", "skills")),
    ("zcode", (".zcode", "skills")),
    ("antigravity", (".gemini", "config", "skills")),
    ("gemini-cli", (".gemini", "skills")),
    ("cursor", (".cursor", "skills")),
    ("grok", (".grok", "skills")),
    ("github-copilot", (".copilot", "skills")),
    ("droid", (".factory", "skills")),
    ("opencode", (".config", "opencode", "skills")),
    ("goose", (".config", "goose", "skills")),
    ("amp", (".config", "agents", "skills")),
    ("aider-desk", (".aider-desk", "skills")),
    ("astrbot", (".astrbot", "data", "skills")),
    ("autohand-code", (".autohand", "skills")),
    ("augment", (".augment", "skills")),
    ("bob", (".bob", "skills")),
    ("openclaw", (".openclaw", "skills")),
    ("clawdbot", (".clawdbot", "skills")),
    ("moltbot", (".moltbot", "skills")),
    ("codearts-agent", (".codeartsdoer", "skills")),
    ("codebuddy", (".codebuddy", "skills")),
    ("codemaker", (".codemaker", "skills")),
    ("codestudio", (".codestudio", "skills")),
    ("command-code", (".commandcode", "skills")),
    ("continue", (".continue", "skills")),
    ("cortex", (".snowflake", "cortex", "skills")),
    ("crush", (".config", "crush", "skills")),
    ("deepagents", (".deepagents", "agent", "skills")),
    ("devin", (".config", "devin", "skills")),
    ("firebender", (".firebender", "skills")),
    ("forgecode", (".forge", "skills")),
    ("hermes-agent", (".hermes", "skills")),
    ("inference-sh", (".inferencesh", "skills")),
    ("jazz", (".jazz", "skills")),
    ("junie", (".junie", "skills")),
    ("iflow-cli", (".iflow", "skills")),
    ("kilo", (".kilo", "skills")),
    ("kimchi", (".config", "kimchi", "harness", "skills")),
    ("kiro-cli", (".kiro", "skills")),
    ("kode", (".kode", "skills")),
    ("lingma", (".lingma", "skills")),
    ("mcpjam", (".mcpjam", "skills")),
    ("minimax-code", (".minimax", "skills")),
    ("mistral-vibe", (".vibe", "skills")),
    ("moxby", (".moxby", "skills")),
    ("mux", (".mux", "skills")),
    ("openhands", (".openhands", "skills")),
    ("ona", (".ona", "skills")),
    ("posit-assistant", (".posit", "assistant", "skills")),
    ("qoder", (".qoder", "skills")),
    ("qoder-cn", (".qoder-cn", "skills")),
    ("qwen-code", (".qwen", "skills")),
    ("reasonix", (".reasonix", "skills")),
    ("rovodev", (".rovodev", "skills")),
    ("roo", (".roo", "skills")),
    ("tabnine-cli", (".tabnine", "agent", "skills")),
    ("terramind", (".terramind", "skills")),
    ("tinycloud", (".tinycloud", "skills")),
    ("trae", (".trae", "skills")),
    ("trae-cn", (".trae-cn", "skills")),
    ("windsurf", (".codeium", "windsurf", "skills")),
    ("zencoder", (".zencoder", "skills")),
    ("neovate", (".neovate", "skills")),
    ("pochi", (".pochi", "skills")),
    ("adal", (".adal", "skills")),
)
# --link 接受的已登记名称。其他位置仍用 名称=路径。
LINK_AGENTS = ("codex", "claude-code") + tuple(name for name, _parts in _SKILL_ROOTS)
# 复制与比对都忽略的缓存文件：字节码、系统杂项
EXCLUDED_DIRS = {"__pycache__"}
EXCLUDED_NAMES = {".DS_Store"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
# 技能根下的顶层排除目录：评测用例只留在仓库，不进入正式安装副本与分发指纹
EXCLUDED_TOP_LEVEL_DIRS = {"evals"}

# 体检的级别与类别（文字即对用户的输出，勿改为英文）
LEVEL_PASS, LEVEL_WARN, LEVEL_FAIL = "通过", "警告", "失败"
CATEGORY_INSTALL = "安装状态"
CATEGORY_TOOLS = "可选工具"
CATEGORY_DEV = "开发环境"
CATEGORY_RUNTIME = "运行状态"
MIN_PYTHON = (3, 9)

# 级别与类别到语言无关判定值的映射：旧字段保持中文，新字段让消费者不必比较本地化标签
LEVEL_STATUS = {LEVEL_PASS: "pass", LEVEL_WARN: "warn", LEVEL_FAIL: "fail"}
CATEGORY_IDS = {CATEGORY_INSTALL: "install", CATEGORY_TOOLS: "tools", CATEGORY_DEV: "dev", CATEGORY_RUNTIME: "runtime"}
# doctor --json 的结构版本：1 是没有语言无关判定字段的旧结构
DOCTOR_SCHEMA = 2
# 链接状态到显示用消息 key 的映射（状态本身是内部判定值，保持中文）
LINK_STATUS_KEYS = {
    "正常": "doctor.linkStatus.ok",
    "悬空": "doctor.linkStatus.dangling",
    "指向别处": "doctor.linkStatus.elsewhere",
    "已不是链接": "doctor.linkStatus.notLink",
    "已删除": "doctor.linkStatus.gone",
}

_skill_modules: dict = {}
_locale = "zh-CN"
_messages: Optional[Callable[..., str]] = None

# 本入口的 CLI 消息 key 表：argparse 报错类别与语言选择问题 → 消息 key。
# 类别名与 i18n 的 CLI 语言样板一致；技能副本是旧版时这里不能引用那些常量，
# 所以按字面量写
ERROR_KEYS = {
    "invalid-choice": "cli.ae.err.unknownCommand",
    "missing-value": "cli.ae.err.missingValue",
    "unknown-argument": "cli.ae.err.unknownArgument",
    "missing-argument": "cli.ae.err.missingCommand",
    "generic": "cli.ae.err.generic",
    "empty-locale": "cli.ae.err.emptyLocale",
    "invalid-locale": "cli.ae.err.invalidLocale",
}


def skill_module(name: str):
    """加载技能本体 scripts 里的模块（i18n、ledger）：一套实现，仓库与技能副本共用。

    优先用 ae.py 所在仓库的本体；从别处跑 ae.py 时回退到技能副本自己的 scripts。
    """
    if name in _skill_modules:
        return _skill_modules[name]
    roots = (Path(__file__).resolve().parent / SKILL_SRC / "scripts", skill_copy_dir() / "scripts")
    for root in roots:
        if not (root / f"{name}.py").is_file():
            continue
        sys.path.insert(0, str(root))
        try:
            module = importlib.import_module(name)
        except ImportError:
            sys.path.remove(str(root))
            continue
        _skill_modules[name] = module
        return module
    raise ImportError(f"找不到技能本体的 {name}.py")


def i18n_module():
    return skill_module("i18n")


def ui_language():
    """技能本体的界面语言公共实现（进程级状态与消息查找）；副本是还没有它的旧版本时
    返回 None，用 ae.py 自己记的语言兜底。"""
    try:
        module = i18n_module()
    except ImportError:
        return None
    return module if hasattr(module, "set_locale") else None


def current_locale() -> str:
    """当前界面语言；main() 按共同契约解析后设置，未设置前保持中文。"""
    state = ui_language()
    return state.current_locale() if state is not None else _locale


def set_locale(locale: str) -> None:
    """设置界面语言并重置消息查找。非法值由调用方先解析掉，这里只接受具体 locale。"""
    global _locale, _messages
    _locale = locale
    _messages = None
    # 界面语言只有进程级一个来源：定住它，台账错误与技能扫描警告也就用同一种语言，
    # 不必再逐个模块传递（免得漏设一个就中英混排）
    state = ui_language()
    if state is not None:
        state.set_locale(locale)
        return
    # 技能副本是还没有进程级语言状态的旧版本：台账与技能发现各自保存语言，只能逐个传下去
    for name in ("ledger", "skill_sources"):
        try:
            skill_module(name).set_locale(locale)
        except ImportError:
            pass


def T(key: str, **params: object) -> str:
    """按当前语言取一条消息；缺译时回退另一种语言（见 locales/README.md 的契约）。"""
    global _messages
    state = ui_language()
    if state is not None:
        return state.T(key, **params)
    # 技能副本是还没有进程级语言状态的旧版本：用 ae.py 自己记的语言兜底
    if _messages is None:
        module = i18n_module()
        _messages = module.Translator(_locale)
    return _messages(key, **params)


def join(items, item: str = "") -> str:
    """列表连接符：中文用顿号、英文用逗号与空格；只影响人读的那一层。

    item 可指定另一种分隔符（如分号），用于同一行里还要再分组的长列表。
    """
    return (item or T("cli.ae.listSeparator")).join(str(value) for value in items)


def locale_error_message(exc: Exception) -> str:
    """语言选择为空或非法时的一句话；此时没有可用语言，按默认中文说明。"""
    module = cli_language()
    if module is not None:
        return module.locale_error_message(exc, ERROR_KEYS, T)
    # 技能副本还没有公共实现：不区分空值与非法值，统一按非法值说明
    params = getattr(exc, "params", {}) or {}
    value = params.get("locale") if isinstance(params, dict) else None
    return T(ERROR_KEYS["invalid-locale"], name="" if value is None else str(value))


def cli_language():
    """技能本体的 CLI 语言公共实现；副本是还没有它的旧版本时返回 None（用内置兜底）。"""
    try:
        module = i18n_module()
    except ImportError:
        return None
    return module if hasattr(module, "LocalizedParser") else None


class MinimalLocalizedParser(argparse.ArgumentParser):
    """取不到公共实现时的最小本地化解析器：不区分类别，统一用兜底消息。

    接受与公共实现相同的 keys / translate 参数并忽略，调用点因此不必分叉；
    stderr 流向与退出码和公共实现一致。
    """

    def __init__(self, *args, keys=None, translate=None, **kwargs):
        super().__init__(*args, **kwargs)

    def error(self, message: str):
        self.print_usage(sys.stderr)
        print(T(ERROR_KEYS["generic"], detail=str(message).strip()), file=sys.stderr)
        sys.exit(2)


def localized_parser_class() -> type:
    """错误消息本地化的解析器；取不到公共实现时用内置最小实现。"""
    module = cli_language()
    return MinimalLocalizedParser if module is None else module.LocalizedParser


@dataclasses.dataclass
class CheckResult:
    """一个检查项的结果记录；字段名同时是 --json 的键名。"""

    code: str  # 检查项编号，如 "python-version"
    category: str  # 类别，如 "安装状态"
    level: str  # 通过 / 警告 / 失败
    message: str  # 说明
    fix_command: str = ""  # 修复命令，可空


@dataclasses.dataclass
class DoctorContext:
    """体检的输入状态：检查项函数的唯一参数。"""

    skill_copy: Path  # 技能副本目录
    repo: Optional[Path]  # 来源仓库根目录；找不到时为 None
    record: Optional[dict]  # 安装记录；读不到时为 None
    # 用户显式指定的 --target（技能目录的根）；None = 缺省位置。修复命令要复现同一位置时用它
    target: Optional[Path] = None
    # Chrome 探测函数（返回可执行文件路径或 None）；测试注入用，None 时用默认探测 find_chrome
    chrome_probe: Optional[Callable[[], Optional[str]]] = None
    # 运行状态检查的可注入点（默认 None = 本机真实来源；测试用来把范围限定在自建的台账、进程与端口）
    ledger_home: Optional[Path] = None  # 台账目录；默认 AE_HOME 或 ~/.annotation-everything
    process_lister: Optional[Callable[[], list]] = None  # () -> [(pid, 命令行)]；默认 ps 全机枚举
    port_probe: Optional[Callable[[int], Optional[dict]]] = None  # 端口探测；默认 probe_port
    cwd: Optional[Path] = None  # 运行位置；默认 Path.cwd()，与来源仓库是否可用无关


class CommandError(Exception):
    """命令的输入或本机元数据损坏；由统一入口报告并返回 2。"""


class ProcessEnumerationError(CommandError):
    """进程枚举失败或权限不足，无法确认本机运行中的服务。"""


def skill_copy_dir() -> Path:
    """缺省的技能副本位置：CLAUDE_SKILLS_DIR 可覆盖，默认 ~/.claude/skills。"""
    env_root = os.environ.get("CLAUDE_SKILLS_DIR")
    if env_root:
        _reject_unc_path(env_root)
    skills_root = env_root or Path.home() / ".claude" / "skills"
    return Path(skills_root).expanduser() / SKILL_NAME


def _reject_unc_path(raw) -> None:
    s = os.fspath(raw).strip().replace("\\", "/")
    if len(s) > 2 and s.startswith("//") and s[2] != "/":
        if len(s) >= 7 and s[:4] == "//?/" and s[4].isalpha() and s[5] == ":" and s[6] == "/":
            return
        raise CommandError(f"Unsupported UNC or device path: {raw}")


def resolve_copy_dir(target) -> Path:
    """技能副本的位置：--target 显式给出时用 <目录>/技能名，否则用缺省位置（skill_copy_dir）。"""
    if target is None:
        return skill_copy_dir()
    _reject_unc_path(target)
    return Path(target).expanduser() / SKILL_NAME


def _norm_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.path.normpath(str(path))))


def known_skill_roots(*, deduplicate: bool = True) -> list:
    """已登记宿主技能目录：[(名称, 目录), ...]。默认按路径去重，先出现的名称保留。

    名称解析时保留共享路径的所有名称；扫描时每个路径只查一次。
    不缓存：测试会在同一进程里改 HOME。不调用 link_target_dir，避免互相递归。
    """
    home = Path.home()
    found, seen = [], set()

    def add(name: str, path: Path) -> None:
        path = Path(path).expanduser()
        key = _norm_key(path)
        if deduplicate and key in seen:
            return
        seen.add(key)
        found.append((name, path))

    env_codex = os.environ.get("CODEX_HOME")
    if env_codex:
        _reject_unc_path(env_codex)
    add("codex", Path(env_codex or home / ".codex").expanduser() / "skills")
    claude = Path(os.environ.get("CLAUDE_SKILLS_DIR") or home / ".claude" / "skills").expanduser()
    add("claude-code", claude)
    add("claude-code", home / ".claude" / "skills")
    for name, parts in _SKILL_ROOTS:
        add(name, home.joinpath(*parts))
    if os.name == "nt":
        # 不用 APPDATA：那个变量可以指向主目录以外，新登记的目录不跟出去。
        add("reasonix", home / "AppData" / "Roaming" / "reasonix" / "skills")
    return found


def link_target_dir(agent: str) -> Optional[Path]:
    """已登记 Agent 的技能目录；未知名称返回 None。同名多条路径时取第一条。"""
    if agent not in LINK_AGENTS:
        return None
    for name, path in known_skill_roots(deduplicate=False):
        if name == agent:
            return path
    return None


def link_path(agent: str) -> Optional[Path]:
    """Agent 技能目录里软链接的位置。"""
    target_dir = link_target_dir(agent)
    return target_dir / SKILL_NAME if target_dir else None


def parse_link_agents(spec: str) -> list:
    """解析 --link 的逗号分隔列表：内置名称（codex 等）或「名称=路径」指定任意技能目录。

    返回 [(名称, 技能目录)]：去空白、按名称去重并保留出现顺序。内置名称的目录由
    link_target_dir() 决定，未知名称为 None（由调用方报错）；「名称=路径」展开 ~，
    相对路径按运行目录补全为绝对路径。写法不完整（缺名称或缺路径）时抛 CommandError。
    """
    links = []
    for part in (spec or "").split(","):
        token = part.strip()
        if not token:
            continue
        name, sep, raw = token.partition("=")
        name = name.strip()
        if sep:
            if not name or not raw.strip():
                raise CommandError(T("cli.ae.install.badLinkSpec", spec=token))
            _reject_unc_path(raw.strip())
            directory = Path(raw.strip()).expanduser()
            if not directory.is_absolute():
                directory = Path(os.path.abspath(str(directory)))
        else:
            directory = link_target_dir(name)
        if all(name != seen for seen, _dir in links):
            links.append((name, directory))
    return links


def _link_locations_overlap(a: Path, b: Path) -> bool:
    """比较写入位置的词法路径与解析父目录后的路径，不跟随末级链接。

    父链接可能在本次安装时被替换，因此原来的词法父子关系也必须保留。
    """
    a_locations = (Path(os.path.abspath(a)), a.parent.resolve() / a.name)
    b_locations = (Path(os.path.abspath(b)), b.parent.resolve() / b.name)
    return any(
        left == right or left in right.parents or right in left.parents for left in a_locations for right in b_locations
    )


def _link_overlap(link: Path, src: Path, dst: Path) -> Optional[Path]:
    """链接位置与技能副本或技能本体冲突时返回对方路径，否则 None。

    已存在的路径按 (设备, inode) 比较（软链接与大小写不敏感的文件系统绕不过），
    尚不存在的路径按绝对路径的父子关系比较。
    """
    # 比较链接所在位置，不跟随链接本身：已有的正常链接可以指向副本，
    # 但链接所在目录不能在本体或副本内部（即使它原来已经是软链接）。
    for other in (dst, src):
        if _link_locations_overlap(link, other):
            return other
        if not link.is_symlink() and paths_overlap(link, other):
            return other
    return None


def read_version(repo: Path) -> Optional[str]:
    """读来源仓库 serve.py 里的 VERSION 常量；读不到返回 None。"""
    try:
        text = (repo / SERVE_PY).read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    return match.group(1) if match else None


def _is_windows() -> bool:
    return os.name == "nt"


def _python_cli() -> str:
    return "python" if _is_windows() else "python3"


_PS_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_./:\\-]")


def _quote_cli(arg: str) -> str:
    """按当前平台 shell 习惯引用命令行参数：POSIX 用 shlex.quote，Windows 用 PowerShell/cmd 兼容写法。"""
    if not _is_windows():
        return shlex.quote(arg)
    if arg and not _PS_UNSAFE_RE.search(arg):
        return arg
    if not any(ch in arg for ch in ('"', "$", "`")) and not arg.endswith("\\"):
        return f'"{arg}"'
    return "'" + arg.replace("'", "''") + "'"


def _is_symlink_privilege_error(exc: OSError) -> bool:
    return _is_windows() and (getattr(exc, "winerror", None) == 1314 or isinstance(exc, PermissionError))


def read_commit(repo: Path) -> str:
    """读来源仓库当前提交号；不在 git 仓库里时为空字符串。"""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _file_identity(path: Path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _lineage_identities(path: Path) -> set:
    """路径自身与各级父目录中已存在者的 (设备, inode)；字面父链与解析软链接后的父链都算。"""
    found = set()
    for chain in (Path(os.path.abspath(path)), path.resolve()):
        found.update(_file_identity(p) for p in (chain, *chain.parents))
    found.discard(None)
    return found


def paths_overlap(a: Path, b: Path) -> bool:
    """两个路径指向同一目录或互为父子目录。

    按 (设备, inode) 比较而不比较路径字符串：不区分大小写的文件系统和软链接都绕不过去。
    """
    ia, ib = _file_identity(a), _file_identity(b)
    return (ia is not None and ia in _lineage_identities(b)) or (ib is not None and ib in _lineage_identities(a))


def copy_skill(src: Path, dst: Path) -> None:
    """把技能本体复制为技能副本：先清掉旧副本，保证重复运行结果一致。

    副本位置与本体重叠（如 CLAUDE_SKILLS_DIR 指进了仓库）时拒绝，避免清掉本体。
    """
    if paths_overlap(src, dst):
        raise CommandError(T("cli.ae.copy.overlap", copy=dst, source=src))

    def ignore(directory, names):
        kept = []
        at_root = Path(directory) == Path(src)
        for name in names:
            path = Path(directory) / name
            if at_root and name in EXCLUDED_TOP_LEVEL_DIRS:
                continue
            if path.is_dir() and name in EXCLUDED_DIRS:
                continue
            suffix = Path(name).suffix
            if name in EXCLUDED_NAMES or suffix in EXCLUDED_SUFFIXES:
                continue
            kept.append(name)
        return [name for name in names if name not in kept]

    if dst.exists():
        manifest = skill_module("content_manifest")
        if manifest.has_evals(dst):
            # 重装和 repair 会重建运行文件。对退出分发的样例，先单独核实归属和内容。
            tree = (read_record(dst) or {}).get("tree")
            if not isinstance(tree, dict) or not manifest.matches_installed_evals(dst, tree):
                raise CommandError(T("cli.ae.copy.unverifiedEvals", path=dst / "evals"))
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=ignore)


def write_record(dst: Path, repo: Path, links: Optional[list] = None) -> Path:
    """在技能副本根目录写安装记录；返回记录文件路径。"""
    record = {
        "repo": str(repo.resolve()),
        "commit": read_commit(repo),
        "version": read_version(repo) or "",
        "installed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "links": list(links or []),
        # 更新器用安装时的内容指纹识别副本内的后续手工修改。
        "tree": skill_module("content_manifest").snapshot(dst),
    }
    path = dst / RECORD_NAME
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def create_link(name: str, directory: Path, copy_dir: Path) -> dict:
    """在技能目录 directory 里建指向技能副本的软链接；返回写入安装记录的条目。

    位置上已有的链接（含悬空的、指向别处的）一律重建；非链接内容由调用方先拦截。
    """
    link = Path(directory) / SKILL_NAME
    if link.is_symlink():
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(str(copy_dir.resolve()), str(link), target_is_directory=True)
    return {"agent": name, "path": str(link)}


class LinkTransaction:
    """保留正确链接，替换前用重命名备份；失败回滚不依赖创建符号链接的权限。"""

    def __init__(self):
        self.changes = []
        self.committed = False

    def __enter__(self):
        return self

    def create(self, name: str, directory: Path, copy_dir: Path) -> dict:
        link = Path(directory) / SKILL_NAME
        if _link_targets_copy(link, copy_dir):
            return {"agent": name, "path": str(link)}
        backup_root = None
        if link.is_symlink():
            backup_root = Path(tempfile.mkdtemp(prefix=".ae-link-backup-", dir=link.parent))
            try:
                os.replace(link, backup_root / SKILL_NAME)
            except BaseException:
                backup_root.rmdir()
                raise
        self.changes.append((link, backup_root))
        return create_link(name, directory, copy_dir)

    def __exit__(self, exc_type, exc, tb):
        errors = []
        for link, backup_root in reversed(self.changes):
            try:
                if not self.committed:
                    if backup_root is not None:
                        # Windows 不允许用 MoveFileExW 覆盖现存的目录符号链接。
                        if link.is_symlink():
                            link.unlink()
                        os.replace(backup_root / SKILL_NAME, link)
                    else:
                        link.unlink(missing_ok=True)
                if backup_root is not None:
                    shutil.rmtree(backup_root)
            except OSError as error:
                # 恢复失败的备份留在原位置，继续恢复其他链接。
                errors.append(error)
        if errors:
            raise errors[0]


def _strip_win_device_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\"):
        return raw[4:]
    return raw


def _canon_link_target(raw: str) -> str:
    cleaned = _strip_win_device_prefix(raw)
    resolved = _strip_win_device_prefix(os.path.realpath(cleaned))
    norm = os.path.normpath(resolved)
    return os.path.normcase(norm) if _is_windows() else norm


def _link_targets_copy(link: Path, skill_copy: Path) -> bool:
    """链接是否为指向技能副本的软链接（兼容 Windows \\\\?\\ 前缀、大小写、短路径与悬空链接）。"""
    if not link.is_symlink():
        return False
    norm_fn = os.path.normcase if _is_windows() else (lambda s: s)
    expected = {
        _canon_link_target(str(skill_copy)),
        norm_fn(os.path.normpath(_strip_win_device_prefix(str(skill_copy)))),
    }
    if _canon_link_target(str(link)) in expected:
        return True
    try:
        raw_target = os.readlink(str(link))
    except OSError:
        return False
    stripped = _strip_win_device_prefix(raw_target)
    if not os.path.isabs(stripped):
        stripped = os.path.join(str(link.parent), stripped)
    return _canon_link_target(stripped) in expected or norm_fn(os.path.normpath(stripped)) in expected


def _link_agent_spec(name: str, directory: Path) -> str:
    if name in LINK_AGENTS and link_target_dir(name) == directory:
        return name
    return f"{name}={directory}"


def _privilege_error_message(repo: Optional[Path], specs: list, target: Optional[Path]) -> str:
    direct = install_fix(repo, target)
    retry = install_link_fix(repo, specs, target) if specs else direct
    return T("cli.ae.install.linkPrivilege", commands=direct, retry=retry)


def merged_links(previous: Optional[dict], copy_dir: Path, created: list) -> list:
    """合并历史记录与本次新建的链接：只保留仍是链接且指向技能副本的条目，按路径去重。"""
    entries = []
    if isinstance(previous, dict) and isinstance(previous.get("links"), list):
        entries.extend(entry for entry in previous["links"] if isinstance(entry, dict))
    entries.extend(created)
    merged, seen = [], set()
    for entry in entries:
        path = entry.get("path")
        if not isinstance(path, str) or path in seen:
            continue
        if _link_targets_copy(Path(path), copy_dir):
            merged.append({"agent": entry.get("agent", ""), "path": path})
            seen.add(path)
    return merged


def cmd_install(args) -> int:
    repo = Path(__file__).resolve().parent
    src = repo / SKILL_SRC
    if not src.is_dir():
        print(T("cli.ae.install.missingSource", path=src), file=sys.stderr)
        return 2
    agents = parse_link_agents(getattr(args, "link", "") or "")
    unknown = [name for name, directory in agents if directory is None]
    if unknown:
        print(T("cli.ae.install.unknownAgent", names=join(unknown), options=join(LINK_AGENTS)), file=sys.stderr)
        return 2
    dst = resolve_copy_dir(getattr(args, "target", None))
    # 先拦下所有冲突，再动手：链接位置与技能副本或本体重叠、已有同名非链接内容时不复制、不建链
    locations = [(name, directory / SKILL_NAME) for name, directory in agents]
    for name, link in locations:
        other = _link_overlap(link, src, dst)
        if other is None:
            # 先创建父链接会使后续子链接落进技能副本；反序创建也会被父链接替换。
            other = next(
                (
                    candidate
                    for _agent, candidate in locations
                    if candidate != link and _link_locations_overlap(link, candidate)
                ),
                None,
            )
        if other is not None:
            print(T("cli.ae.install.linkOverlap", agent=name, path=link, other=other), file=sys.stderr)
            return 2
        if link.exists() and not link.is_symlink():
            print(T("cli.ae.install.occupied", agent=name, path=link), file=sys.stderr)
            return 2
    try:
        previous = read_record(dst, getattr(args, "target", None))  # 在清掉旧副本前读出已记录的链接
    except CommandError:
        # 重装可以修复损坏记录；已知位置的链接仍通过扫描保留。
        previous = {"links": scan_links(dst)}
    if paths_overlap(src, dst):
        raise CommandError(T("cli.ae.copy.overlap", copy=dst, source=src))
    existed_before = dst.exists()
    backup_root: Optional[Path] = None
    backup: Optional[Path] = None
    with LinkTransaction() as link_changes:
        try:
            if existed_before and agents and dst.is_dir() and not dst.is_symlink():
                backup_root = Path(tempfile.mkdtemp(prefix=".ae-install-backup-", dir=dst.parent))
                backup = backup_root / SKILL_NAME
                shutil.copytree(dst, backup, symlinks=True)
            copy_skill(src, dst)
            created = []
            try:
                for name, directory in agents:
                    created.append(link_changes.create(name, directory, dst))
            except OSError as exc:
                if not _is_symlink_privilege_error(exc):
                    raise
                if backup is not None and backup.exists():
                    if dst.exists():
                        shutil.rmtree(dst)
                    os.replace(backup, dst)
                elif not existed_before:
                    shutil.rmtree(dst, ignore_errors=True)
                specs = [_link_agent_spec(name, directory) for name, directory in agents]
                print(_privilege_error_message(repo, specs, getattr(args, "target", None)), file=sys.stderr)
                return 2
            links = merged_links(previous, dst, created)
            write_record(dst, repo, links)
            link_changes.committed = True
        finally:
            if backup_root is not None:
                shutil.rmtree(backup_root, ignore_errors=True)
    print(T("cli.ae.install.done", path=dst))
    if created:
        print(T("cli.ae.install.links", list=join(f"{entry['agent']}（{entry['path']}）" for entry in created)))
    return 0


def _notes_processes(procs: list, extra_copy: Optional[Path] = None) -> list:
    """识别正在运行本仓库或技能副本 notes.py（如 wait）的进程。"""
    trusted = [
        Path(__file__).resolve().parent / SKILL_SRC / "scripts" / "notes.py",
        skill_copy_dir() / "scripts" / "notes.py",
    ]
    if extra_copy is not None:
        trusted.append(Path(extra_copy) / "scripts" / "notes.py")
    trusted_resolved = [p.resolve() for p in trusted]
    found = []
    for pid, cmdline in procs:
        tokens = command_tokens(cmdline)
        if not tokens:
            continue
        exe_name = tokens[0].rsplit("\\", 1)[-1].rsplit("/", 1)[-1].lower()
        if not re.fullmatch(r"(?:python(?:\d+(?:\.\d+)*)?|pypy\d*|py)(?:\.exe)?", exe_name):
            continue
        idx = 1
        while idx < len(tokens):
            tok = tokens[idx]
            if tok.startswith(("-c", "-m")) or tok == "-":
                idx = len(tokens)
                break
            if tok == "--":
                idx += 1
                break
            if tok in ("-W", "-X"):
                idx += 2
            elif tok.startswith("-"):
                idx += 1
            else:
                break
        if idx >= len(tokens):
            continue
        script = Path(tokens[idx])
        if not script.is_absolute():
            cwd = process_cwd(pid) if pid is not None else str(Path.cwd())
            if cwd is None:
                continue
            script = Path(cwd) / script
        try:
            resolved = script.resolve()
        except (OSError, ValueError):
            continue
        match = any(
            (os.path.normcase(str(resolved)) == os.path.normcase(str(path))) if _is_windows() else (resolved == path)
            for path in trusted_resolved
        )
        if match:
            found.append((pid, cmdline))
    return found


def _active_review_or_home_services(mod) -> list[str]:
    """检查台账里是否有运行中的审阅服务、等待者或总览首页（无法确认状态时抛 CommandError）。"""
    active = []
    home_dir = ledger_home()
    if (home_dir / mod.LEDGER_FILE).exists():
        entries = mod.entries()
    else:
        entries = {}
    for rid, entry in entries.items():
        review_dir = Path(entry["dir"])
        status_path = mod.status_file(review_dir)
        try:
            info = json.loads(status_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            info = None
        except (OSError, ValueError) as exc:
            raise CommandError(T("cli.ae.upgrade.serviceStateError", detail=exc)) from None
        if info is not None:
            if not isinstance(info, dict) or info.get("app") != APP:
                raise CommandError(T("cli.ae.upgrade.serviceStateError", detail=str(status_path)))
            pid = info.get("pid")
            if type(pid) is not int or pid <= 0:
                raise CommandError(T("cli.ae.upgrade.serviceStateError", detail=str(status_path)))
            if mod.pid_alive(pid):
                active.append(f"review {rid[:8]} (pid {pid})")
        if review_dir.is_dir():
            for mark in review_dir.glob(mod.WAIT_PREFIX + "*.json"):
                try:
                    w = json.loads(mark.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                wpid = w.get("pid") if isinstance(w, dict) else None
                if (
                    type(wpid) is int
                    and wpid > 0
                    and mark.name == mod.wait_file(review_dir, wpid).name
                    and mod.pid_alive(wpid)
                ):
                    active.append(f"waiter {rid[:8]} (pid {wpid})")
    overview_status = home_dir / mod.OVERVIEW_STATUS_FILE
    try:
        oinfo = json.loads(overview_status.read_text(encoding="utf-8"))
    except FileNotFoundError:
        oinfo = None
    except (OSError, ValueError) as exc:
        raise CommandError(T("cli.ae.upgrade.serviceStateError", detail=exc)) from None
    if oinfo is not None:
        if not isinstance(oinfo, dict) or oinfo.get("app") != APP:
            raise CommandError(T("cli.ae.upgrade.serviceStateError", detail=str(overview_status)))
        opid = oinfo.get("pid")
        if type(opid) is not int or opid <= 0:
            raise CommandError(T("cli.ae.upgrade.serviceStateError", detail=str(overview_status)))
        if mod.pid_alive(opid):
            active.append(f"overview-home (pid {opid})")
    return active


def cmd_upgrade(args) -> int:
    """可靠手动升级：前置核对运行中服务/等待者/总览与副本本地改动，再经暂存与可回滚备份替换。"""
    repo = Path(__file__).resolve().parent
    src = repo / SKILL_SRC
    if not src.is_dir():
        print(T("cli.ae.install.missingSource", path=src), file=sys.stderr)
        return 2
    target = getattr(args, "target", None)
    dst = resolve_copy_dir(target)
    ensure_not_skill_source(dst)
    if dst.is_symlink() or not dst.is_dir():
        print(T("cli.ae.upgrade.notInstalled", path=dst, command=install_fix(repo, target)), file=sys.stderr)
        return 1
    agents = parse_link_agents(getattr(args, "link", "") or "")
    unknown = [name for name, directory in agents if directory is None]
    if unknown:
        print(T("cli.ae.install.unknownAgent", names=join(unknown), options=join(LINK_AGENTS)), file=sys.stderr)
        return 2
    locations = [(name, directory / SKILL_NAME) for name, directory in agents]
    for name, link in locations:
        other = _link_overlap(link, src, dst)
        if other is None:
            other = next((cand for _a, cand in locations if cand != link and _link_locations_overlap(link, cand)), None)
        if other is not None:
            print(T("cli.ae.install.linkOverlap", agent=name, path=link, other=other), file=sys.stderr)
            return 2
        if link.exists() and not link.is_symlink():
            print(T("cli.ae.install.occupied", agent=name, path=link), file=sys.stderr)
            return 2

    force = bool(getattr(args, "force", False))
    try:
        record = read_record(dst, target)
    except CommandError as exc:
        if not force:
            print(str(exc), file=sys.stderr)
            return 1
        record = None
    if record is None and not force:
        print(T("cli.ae.upgrade.noRecord", path=dst, command=install_fix(repo, target)), file=sys.stderr)
        return 1
    manifest_mod = skill_module("content_manifest")
    if not force:
        expected = record.get("tree") if isinstance(record, dict) else None
        if not isinstance(expected, dict):
            print(T("cli.ae.upgrade.unverifiedCopy", path=dst, command=install_fix(repo, target)), file=sys.stderr)
            return 1
        if not manifest_mod.matches_installed_tree(dst, expected):
            print(T("cli.ae.upgrade.modified", path=dst), file=sys.stderr)
            return 1

    old_version = (record.get("version") if isinstance(record, dict) else None) or T("doctor.copyVersion.unknown")
    new_version = read_version(repo)

    def incomplete(missing):
        print(
            T(
                "cli.ae.upgrade.incomplete",
                path=dst,
                installed=old_version,
                version=new_version or T("doctor.copyVersion.unknown"),
                detail=join(missing) or "scripts/serve.py VERSION",
            ),
            file=sys.stderr,
        )
        return 1

    missing = manifest_mod.missing_required(src)
    if missing or not new_version:
        return incomplete(missing)
    fsutil_mod = skill_module("fsutil")
    ledger_mod = skill_ledger_module()
    lock_path = dst.parent / ".annotation-everything-update.lock"
    with contextlib.ExitStack() as lock_stack:
        try:
            lock_stack.enter_context(fsutil_mod.flocked(lock_path, exclusive=True, nonblocking=True, nofollow=True))
        except BlockingIOError:
            print(T("cli.ae.upgrade.running", detail="update-lock"), file=sys.stderr)
            return 1
        except OSError as exc:
            print(T("cli.ae.upgrade.cannotVerifyServices", detail=exc), file=sys.stderr)
            return 1
        try:
            active_items = _active_review_or_home_services(ledger_mod)
            procs = list_processes()
        except (ledger_mod.LedgerError, CommandError, OSError) as exc:
            print(T("cli.ae.upgrade.cannotVerifyServices", detail=exc), file=sys.stderr)
            return 1
        active_procs = (
            running_servers(lister=lambda: procs, extra_copy=dst)
            + running_home_servers(lister=lambda: procs, extra_copy=dst)
            + _notes_processes(procs, extra_copy=dst)
        )
        if active_items or active_procs:
            details = [*active_items, *(f"pid {pid}" for pid, _cmd in active_procs)]
            print(T("cli.ae.upgrade.running", detail=join(details)), file=sys.stderr)
            return 1

        link_changes = lock_stack.enter_context(LinkTransaction())
        stage_root = Path(tempfile.mkdtemp(prefix=".ae-upgrade-stage-", dir=dst.parent))
        backup_root = Path(tempfile.mkdtemp(prefix=".ae-upgrade-backup-", dir=dst.parent))
        stage = stage_root / SKILL_NAME
        backup = backup_root / SKILL_NAME
        keep_backup = False
        moved_old = False
        installed_new = False
        try:
            copy_skill(src, stage)
            existing_links = merged_links(record, dst, [])
            write_record(stage, repo, existing_links)
            missing = manifest_mod.missing_required(stage)
            if missing:
                return incomplete(missing)
            if not force and not manifest_mod.matches_installed_tree(dst, expected):
                print(T("cli.ae.upgrade.modified", path=dst), file=sys.stderr)
                return 1
            try:
                os.replace(dst, backup)
                moved_old = True
            except OSError as exc:
                print(T("cli.ae.upgrade.lockedPreserved", path=dst, detail=exc), file=sys.stderr)
                return 1
            try:
                os.replace(stage, dst)
            except BaseException as exc:
                try:
                    os.replace(backup, dst)
                except OSError as rb_exc:
                    keep_backup = True
                    print(
                        T(
                            "cli.ae.upgrade.recoveryNeeded",
                            backup=backup,
                            target=dst,
                            detail=f"{exc}; rollback: {rb_exc}",
                        ),
                        file=sys.stderr,
                    )
                    return 1
                print(T("cli.ae.upgrade.rolledBack", path=dst, detail=exc), file=sys.stderr)
                return 1
            created = []
            if agents:
                try:
                    for name, directory in agents:
                        created.append(link_changes.create(name, directory, dst))
                except OSError as exc:
                    if not _is_symlink_privilege_error(exc):
                        raise
                    try:
                        os.replace(dst, stage)
                        os.replace(backup, dst)
                    except OSError as rb_exc:
                        keep_backup = True
                        print(
                            T(
                                "cli.ae.upgrade.recoveryNeeded",
                                backup=backup,
                                target=dst,
                                detail=f"{exc}; rollback: {rb_exc}",
                            ),
                            file=sys.stderr,
                        )
                        return 2
                    specs = [_link_agent_spec(name, directory) for name, directory in agents]
                    print(_privilege_error_message(repo, specs, target), file=sys.stderr)
                    return 2
                write_record(dst, repo, merged_links(record, dst, created))
            if (
                not (dst / RECORD_NAME).is_file()
                or manifest_mod.missing_required(dst)
                or _digests(dst) != _digests(src)
                or read_version(repo) != new_version
            ):
                try:
                    if dst.exists():
                        os.replace(dst, stage)
                    os.replace(backup, dst)
                except OSError as rb_exc:
                    keep_backup = True
                    print(
                        T(
                            "cli.ae.upgrade.recoveryNeeded",
                            backup=backup,
                            target=dst,
                            detail=f"verification-failed; rollback: {rb_exc}",
                        ),
                        file=sys.stderr,
                    )
                    return 1
                print(T("cli.ae.upgrade.rolledBack", path=dst, detail="verification-failed"), file=sys.stderr)
                return 1
            installed_new = True
            link_changes.committed = True
            print(T("cli.ae.upgrade.done", installed=old_version, version=new_version, path=dst))
            if created:
                print(T("cli.ae.install.links", list=join(f"{entry['agent']}（{entry['path']}）" for entry in created)))
            return 0
        finally:
            if moved_old and not installed_new and not keep_backup and backup.exists():
                try:
                    if dst.exists():
                        os.replace(dst, stage)
                    os.replace(backup, dst)
                except OSError:
                    keep_backup = True
            shutil.rmtree(stage_root, ignore_errors=True)
            if not keep_backup:
                shutil.rmtree(backup_root, ignore_errors=True)


# ── 体检 ───────────────────────────────────────────────────────


def read_record(skill_copy: Path, target: Optional[Path] = None) -> Optional[dict]:
    """读安装记录：缺失时回退扫描，存在但不可读或结构损坏时报告命令错误。

    target 是用户显式指定的 --target（可为 None）：重建记录的修复命令要能复现同一位置。
    """
    path = skill_copy / RECORD_NAME
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CommandError(
            T("cli.ae.record.unreadable", path=path, detail=exc, command=install_fix(None, target))
        ) from None
    valid = isinstance(record, dict)
    if valid:
        valid = all(
            isinstance(record[key], str) for key in ("repo", "commit", "version", "installed_at") if key in record
        )
        links = record.get("links", [])
        valid = (
            valid
            and isinstance(links, list)
            and all(
                isinstance(entry, dict)
                and isinstance(entry.get("path"), str)
                and entry["path"]
                and isinstance(entry.get("agent", ""), str)
                for entry in links
            )
        )
    if not valid:
        raise CommandError(T("cli.ae.record.broken", path=path, command=install_fix(None, target)))
    return record


def resolve_repo(record: Optional[dict]) -> Optional[Path]:
    """定位来源仓库：以安装记录里的路径为准，找不到时回退到 ae.py 自身所在仓库。"""
    if record and record.get("repo"):
        candidate = Path(record["repo"])
        if (candidate / SKILL_SRC).is_dir():
            return candidate
    self_repo = Path(__file__).resolve().parent
    if (self_repo / SKILL_SRC).is_dir():
        return self_repo
    return None


def _target_flag(target: Optional[Path]) -> str:
    """修复命令里的 --target 片段：只在用户显式指定过位置时带上。"""
    return f" --target {_quote_cli(str(target))}" if target is not None else ""


def install_fix(repo: Optional[Path], target: Optional[Path] = None) -> str:
    script = repo / "ae.py" if repo else Path("ae.py")
    return f"{_python_cli()} {_quote_cli(str(script))} install{_target_flag(target)}"


def _excluded_rel(rel: Path) -> bool:
    """比对时忽略的相对路径：顶层评测目录、缓存文件与安装记录（后者只存在于副本）。"""
    if rel.parts and rel.parts[0] in EXCLUDED_TOP_LEVEL_DIRS:
        return True
    if EXCLUDED_DIRS.intersection(rel.parts[:-1]):
        return True
    return rel.name in EXCLUDED_NAMES or rel.suffix in EXCLUDED_SUFFIXES or rel.as_posix() == RECORD_NAME


def _digests(root: Path) -> dict:
    entries = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if _excluded_rel(rel):
            continue
        entries[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def check_python(ctx: DoctorContext) -> CheckResult:
    version = platform.python_version()
    if sys.version_info[:3] < MIN_PYTHON:
        return CheckResult(
            "python-version",
            CATEGORY_INSTALL,
            LEVEL_FAIL,
            T("doctor.python.low", version=version),
            tool_fix("python@3.12" if sys.platform == "darwin" else "python3.12"),
        )
    return CheckResult("python-version", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.python.ok", version=version))


def check_copy_present(ctx: DoctorContext) -> CheckResult:
    if (ctx.skill_copy / "SKILL.md").is_file():
        return CheckResult(
            "skill-copy-present", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.copyPresent.ok", path=ctx.skill_copy)
        )
    return CheckResult(
        "skill-copy-present",
        CATEGORY_INSTALL,
        LEVEL_FAIL,
        T("doctor.copyPresent.missing", path=ctx.skill_copy),
        install_fix(ctx.repo, ctx.target),
    )


def check_copy_source(ctx: DoctorContext) -> CheckResult:
    """更新器可能登记另一份正式版检出。其副本自洽，也不能说明已同步当前工作树。"""
    recorded = (ctx.record or {}).get("repo")
    source = Path(__file__).resolve().parent
    if recorded and (Path(recorded) / SKILL_SRC / "SKILL.md").is_file():
        if Path(recorded).resolve() == source:
            return CheckResult("skill-copy-source", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.copySource.ok"))
        reason = T("doctor.copySource.other")
    else:
        reason = T("doctor.copySource.missing")
    command = f"{_python_cli()} {_quote_cli(str(source / 'ae.py'))} doctor --json{_target_flag(ctx.target)}"
    return CheckResult(
        "skill-copy-source",
        CATEGORY_INSTALL,
        LEVEL_WARN,
        T("doctor.copySource.pending", reason=reason, command=command),
    )


def check_copy_sync(ctx: DoctorContext) -> CheckResult:
    if not (ctx.skill_copy / "SKILL.md").is_file():
        return CheckResult("skill-copy-sync", CATEGORY_INSTALL, LEVEL_WARN, T("doctor.copySync.skipCopy"))
    if ctx.repo is None:
        return CheckResult("skill-copy-sync", CATEGORY_INSTALL, LEVEL_WARN, T("doctor.copySync.skipRepo"))
    src, dst = ctx.repo / SKILL_SRC, ctx.skill_copy
    if _digests(src) == _digests(dst):
        return CheckResult("skill-copy-sync", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.copySync.ok"))
    return CheckResult(
        "skill-copy-sync",
        CATEGORY_INSTALL,
        LEVEL_FAIL,
        T("doctor.copySync.differs", path=src),
        install_fix(ctx.repo, ctx.target),
    )


def check_copy_version(ctx: DoctorContext) -> CheckResult:
    if ctx.record is None:
        return CheckResult("skill-copy-version", CATEGORY_INSTALL, LEVEL_WARN, T("doctor.copyVersion.skipRecord"))
    if ctx.repo is None:
        return CheckResult("skill-copy-version", CATEGORY_INSTALL, LEVEL_WARN, T("doctor.copyVersion.skipRepo"))
    repo_version = read_version(ctx.repo)
    if repo_version is None:
        return CheckResult("skill-copy-version", CATEGORY_INSTALL, LEVEL_WARN, T("doctor.copyVersion.skipVersion"))
    installed = ctx.record.get("version", "")
    if installed == repo_version:
        return CheckResult(
            "skill-copy-version", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.copyVersion.ok", version=repo_version)
        )
    return CheckResult(
        "skill-copy-version",
        CATEGORY_INSTALL,
        LEVEL_FAIL,
        T("doctor.copyVersion.differs", installed=installed or T("doctor.copyVersion.unknown"), repo=repo_version),
        install_fix(ctx.repo, ctx.target),
    )


# ── 链接体检 ───────────────────────────────────────────────────


def scan_links(skill_copy: Path) -> list:
    """回退扫描：在已登记的宿主技能目录里找指向技能副本的链接（含悬空的）。

    返回条目与安装记录 links 同构：{"agent": 名称, "path": 链接绝对路径}。
    记录缺失时才会走到这里；记录里的 links 是空列表时不回退。
    """
    found = []
    for agent, root in known_skill_roots():
        link = Path(root) / SKILL_NAME
        if _link_targets_copy(link, skill_copy):
            found.append({"agent": agent, "path": str(link)})
    return found


def _link_status(link: Path, skill_copy: Path) -> str:
    """单个链接的状态：正常 / 悬空 / 指向别处 / 已不是链接 / 已删除。"""
    if link.is_symlink():
        if not link.exists():
            return "悬空"
        if not _link_targets_copy(link, skill_copy):
            return "指向别处"
        return "正常"
    if link.exists():
        return "已不是链接"
    return "已删除"


def link_fix_spec(entry: dict) -> Optional[str]:
    """把链接条目还原成 --link 的写法：内置名称用裸名，其余用 名称=链接所在目录。

    agent 名称为空或缺路径的条目还原不出来，返回 None（修复命令里跳过，报告里仍列出）。
    """
    name = str(entry.get("agent") or "")
    path = entry.get("path")
    if not isinstance(path, str) or not path or not name:
        return None
    if name in LINK_AGENTS and link_path(name) == Path(path):
        return name
    return f"{name}={Path(path).parent}"


def install_link_fix(repo: Optional[Path], specs: list, target: Optional[Path] = None) -> str:
    script = repo / "ae.py" if repo else Path("ae.py")
    return (
        f"{_python_cli()} {_quote_cli(str(script))} install --link {_quote_cli(','.join(specs))}{_target_flag(target)}"
    )


def known_links(ctx: DoctorContext) -> list:
    """已知链接：优先取安装记录；记录缺失时回退扫描已登记的宿主目录。"""
    links = ctx.record.get("links") if isinstance(ctx.record, dict) else None
    if isinstance(links, list):
        return links
    return scan_links(ctx.skill_copy)


def _link_label(status: str) -> str:
    """链接状态的显示文案；状态值本身是内部判定，只换给人看的那一层。"""
    key = LINK_STATUS_KEYS.get(status)
    return T(key) if key else status


def check_links(ctx: DoctorContext) -> CheckResult:
    entries = [entry for entry in known_links(ctx) if isinstance(entry, dict) and isinstance(entry.get("path"), str)]
    if not entries:
        return CheckResult("skill-links", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.links.none"))
    ok, broken = [], []
    for entry in entries:
        status = _link_status(Path(entry["path"]), ctx.skill_copy)
        report = T(
            "doctor.linkItem",
            agent=entry.get("agent") or T("doctor.links.unknownAgent"),
            path=entry["path"],
            status=_link_label(status),
        )
        (ok if status == "正常" else broken).append(report)
    if not broken:
        return CheckResult(
            "skill-links",
            CATEGORY_INSTALL,
            LEVEL_PASS,
            T("doctor.links.ok", count=len(ok), list=join(ok, item=T("cli.ae.itemSeparator"))),
        )
    specs = []
    for entry in entries:
        if _link_status(Path(entry["path"]), ctx.skill_copy) == "正常":
            continue
        spec = link_fix_spec(entry)
        if spec is not None and spec not in specs:
            specs.append(spec)
    fix = install_link_fix(ctx.repo, specs, ctx.target) if specs else install_fix(ctx.repo, ctx.target)
    return CheckResult(
        "skill-links",
        CATEGORY_INSTALL,
        LEVEL_FAIL,
        T("doctor.links.broken", count=len(broken), list=join(broken + ok, item=T("cli.ae.itemSeparator"))),
        fix,
    )


def _is_real_dir(path: Path) -> bool:
    """实目录：先看是不是软链接。is_dir() 会跟随链接，不能单独用来判断。"""
    try:
        return (not path.is_symlink()) and path.is_dir()
    except OSError:
        return False


def _same_copy(path: Path, skill_copy: Path) -> bool:
    """正在检查的那一份正本。路径相同，或两者都不是软链接且解析到同一目录。"""
    if _norm_key(path) == _norm_key(skill_copy):
        return True
    try:
        if path.is_symlink() or Path(skill_copy).is_symlink():
            return False
        return path.resolve() == Path(skill_copy).resolve()
    except (OSError, RuntimeError):
        return False


def find_independent_copies(skill_copy: Path) -> list:
    """已登记目录里、不是正本、也不是指向正本的软链接的实目录副本。

    返回 [(名称, 路径), ...]。缺目录、普通文件和软链接都跳过；软链接交给链接检查。
    """
    found = []
    for name, root in known_skill_roots():
        path = Path(root) / SKILL_NAME
        if not _is_real_dir(path) or _same_copy(path, skill_copy):
            continue
        if paths_overlap(path, skill_copy):
            continue
        found.append((name, path))
    return found


def check_independent_copies(ctx: DoctorContext) -> CheckResult:
    """实目录副本只警告。修复命令同时给出换成软链接和就地升级，本检查不删目录。"""
    copies = find_independent_copies(ctx.skill_copy)
    if not copies:
        return CheckResult("independent-copies", CATEGORY_INSTALL, LEVEL_PASS, T("doctor.copies.none"))
    listing = join(
        (T("doctor.copies.item", agent=name, path=path) for name, path in copies), item=T("cli.ae.itemSeparator")
    )
    replace_cmd = repair_fix(ctx.repo, "--replace-with-links", target=ctx.target)
    upgrades = [install_fix(ctx.repo, path.parent) for _name, path in copies]
    upgrade_text = "\n".join(upgrades)
    return CheckResult(
        "independent-copies",
        CATEGORY_INSTALL,
        LEVEL_WARN,
        T("doctor.copies.warn", count=len(copies), list=listing, replace=replace_cmd, upgrades=upgrade_text),
        replace_cmd + "\n" + upgrade_text,
    )


# ── 体检：运行状态（审阅台账、专属端口、残留服务） ──────────────────
# 只读台账与进程/系统元数据：台账本身、审阅目录里的 review.json（只取审阅标识）与
# .annotation-server.json（pid/port/dir），绝不读批注或材料内容。

STATUS_FILE = ".annotation-server.json"  # 与技能本体 serve.py 的运行状态文件同名，只含 pid/port/dir 等元数据
HOST = "127.0.0.1"
# serve.py 的这些命令行选项各带一个值，解析目录参数时要连值一起跳过
SERVE_OPTIONS_WITH_VALUE = ("--port", "--claim-port", "--on-handoff", "--locale")
# 不起审阅服务的 serve.py 子命令；overview 起总览首页宿主（无审阅目录），由 serve_overview_home_cmdline 单独识别
SERVE_MAINTENANCE_COMMANDS = ("check", "status", "stop", "stop-status", "list", "forget", "prune", "overview")


def skill_ledger_module():
    """加载技能本体的 ledger.py：台账格式、专属端口池与失效判定的单一事实来源。"""
    return skill_module("ledger")


def load_ledger(ctx: DoctorContext):
    """读台账，返回 (entries, error)：error 为 None 即可读（文件不存在视为空台账）。"""
    try:
        mod = skill_ledger_module()
    except ImportError:
        return None, T("doctor.ledgerIncomplete", path=SKILL_SRC / "scripts" / "ledger.py")
    home = Path(ctx.ledger_home) if ctx.ledger_home is not None else mod.home()
    path = home / mod.LEDGER_FILE
    if not path.exists():
        return {}, None
    try:
        # 复用 ledger.py 的读取、非法条目过滤与报错语义，保证与 serve.py 看到的一致
        return mod._read(path)["reviews"], None
    except mod.LedgerError as e:
        return None, str(e)


def repair_fix(repo: Optional[Path], *flags: str, target: Optional[Path] = None) -> str:
    script = repo / "ae.py" if repo else Path("ae.py")
    return f"{_python_cli()} {_quote_cli(str(script))} repair " + " ".join(flags) + _target_flag(target)


def probe_port(port: int, timeout: float = 1.0):
    """探测端口上的进程是不是本工具的服务；返回 None 表示端口空闲。

    与技能本体 serve.py 的 probe() 行为一致：请求必须带 Host: 127.0.0.1:<端口> 头，
    否则本工具的正常服务也会按 Host 校验返回 421，被误判成外部占用。
    """
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            pass
    except OSError:
        return None
    try:
        conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
        conn.request("GET", "/api/health", headers={"Host": f"{HOST}:{port}"})
        response = conn.getresponse()
        data = json.loads(response.read() or b"{}") if response.status == 200 else {}
        conn.close()
        return data if isinstance(data, dict) and data.get("app") == APP else {"app": "other"}
    except (OSError, ValueError, http.client.HTTPException):
        return {"app": "other"}


def _windows_powershell() -> Optional[str]:
    for name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        found = shutil.which(name)
        if found:
            return found
    sysroot = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else None


def _windows_list_processes() -> list:
    shell = _windows_powershell()
    if not shell:
        raise ProcessEnumerationError(T("cli.ae.processEnumUnavailable"))
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$items = @(Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine); "
        "ConvertTo-Json -InputObject $items -Compress"
    )
    try:
        done = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProcessEnumerationError(T("cli.ae.processEnumFailed", detail=exc)) from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip() or f"exit {done.returncode}"
        raise ProcessEnumerationError(T("cli.ae.processEnumFailed", detail=detail))
    raw = done.stdout.strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ProcessEnumerationError(T("cli.ae.processEnumFailed", detail=exc)) from None
    rows = [parsed] if isinstance(parsed, dict) else parsed
    if not isinstance(rows, list):
        raise ProcessEnumerationError(T("cli.ae.processEnumFailed", detail="unexpected-json"))
    procs = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("ProcessId")
        if type(pid) is not int or pid <= 0:
            continue
        cmd = row.get("CommandLine")
        procs.append((pid, cmd if isinstance(cmd, str) else ""))
    return procs


def list_processes():
    """本机全部进程的 (pid, 命令行)；枚举失败或权限不足时显式抛 ProcessEnumerationError。"""
    if _is_windows():
        return _windows_list_processes()
    try:
        done = subprocess.run(
            ["ps", "-ww", "-eo", "pid=,command="],  # -ww 不按终端宽度截断；格式须合并成一个参数
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProcessEnumerationError(T("cli.ae.processEnumFailed", detail=exc)) from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip() or f"exit {done.returncode}"
        raise ProcessEnumerationError(T("cli.ae.processEnumFailed", detail=detail))
    procs = []
    for line in done.stdout.splitlines():
        head = line.strip().split(None, 1)
        if len(head) == 2 and head[0].isdigit():
            procs.append((int(head[0]), head[1]))
    return procs


def _split_windows_cmdline(cmdline: str) -> list:
    """按 Win32 CommandLineToArgvW 规则切分命令行，保留 Windows 反斜杠路径。"""
    tokens, current = [], []
    in_quotes, has_token = False, False
    i, n = 0, len(cmdline)
    while i < n:
        ch = cmdline[i]
        if ch in (" ", "\t") and not in_quotes:
            if has_token:
                tokens.append("".join(current))
                current, has_token = [], False
            i += 1
            continue
        has_token = True
        if ch == "\\":
            bs = 0
            while i < n and cmdline[i] == "\\":
                bs += 1
                i += 1
            if i < n and cmdline[i] == '"':
                current.append("\\" * (bs // 2))
                if bs % 2 == 1:
                    current.append('"')
                    i += 1
                else:
                    in_quotes = not in_quotes
                    i += 1
            else:
                current.append("\\" * bs)
        elif ch == '"':
            if in_quotes and i + 1 < n and cmdline[i + 1] == '"':
                current.append('"')
                i += 2
            else:
                in_quotes = not in_quotes
                i += 1
        else:
            current.append(ch)
            i += 1
    if has_token:
        tokens.append("".join(current))
    return tokens


def command_tokens(cmdline: str) -> list:
    if _is_windows():
        return _split_windows_cmdline(cmdline)
    try:
        return shlex.split(cmdline)
    except ValueError:
        return []


def serve_script_index(cmdline: str, pid: Optional[int] = None, extra_copy: Optional[Path] = None) -> Optional[int]:
    """只识别 Python 实际执行的本仓库或技能副本脚本；不匹配参数中的脚本名。

    extra_copy 是当前操作的技能副本（--target 指定时的自定义位置）：从它里面运行的
    serve.py 同样算本工具的进程，缺省只信任仓库本体与缺省位置的副本。
    """
    tokens = command_tokens(cmdline)
    if not tokens:
        return None
    exe_name = tokens[0].rsplit("\\", 1)[-1].rsplit("/", 1)[-1].lower()
    if not re.fullmatch(r"(?:python(?:\d+(?:\.\d+)*)?|pypy\d*|py)(?:\.exe)?", exe_name):
        return None
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token.startswith(("-c", "-m")) or token == "-":
            return None
        if token == "--":
            index += 1
            break
        if token in ("-W", "-X"):
            index += 2
        elif token.startswith("-"):
            index += 1
        else:
            break
    if index >= len(tokens):
        return None
    script = Path(tokens[index])
    if not script.is_absolute():
        cwd = process_cwd(pid) if pid is not None else str(Path.cwd())
        if cwd is None:
            return None
        script = Path(cwd) / script
    trusted = [Path(__file__).resolve().parent / SERVE_PY, skill_copy_dir() / "scripts" / "serve.py"]
    if extra_copy is not None:
        trusted.append(Path(extra_copy) / "scripts" / "serve.py")
    try:
        resolved = script.resolve()
        return (
            index
            if any(
                (os.path.normcase(str(resolved)) == os.path.normcase(str(path.resolve())))
                if _is_windows()
                else (resolved == path.resolve())
                for path in trusted
            )
            else None
        )
    except (OSError, ValueError):
        return None


def serve_overview_home_cmdline(cmdline: str, pid: Optional[int] = None, extra_copy: Optional[Path] = None) -> bool:
    """这是不是总览首页进程（serve.py overview）：核脚本、剥 --locale，再认 overview 子命令。

    overview 在 SERVE_MAINTENANCE_COMMANDS 里，serve_dir_argument 对它返回 None——体检的
    审阅服务计数与孤儿审阅修复因此天然跳过首页；卸载用本函数把首页单独识别出来。
    """
    index = serve_script_index(cmdline, pid, extra_copy)
    if index is None:
        return False
    args = command_tokens(cmdline)[index + 1 :]
    if args[:1] == ["--locale"]:
        args = args[2:]
    elif args[:1] and args[0].startswith("--locale="):
        args = args[1:]
    return bool(args) and args[0] == "overview"


def serve_dir_argument(cmdline: str, pid: Optional[int] = None, extra_copy: Optional[Path] = None) -> Optional[str]:
    """已核实脚本的审阅目录参数；排除维护子命令。

    子命令识别与 serve.py main() 一致：先剥掉开头的 --locale，再识别维护子命令或 serve。
    不是 serve.py 进程、或没有目录参数时返回 None。
    """
    index = serve_script_index(cmdline, pid, extra_copy)
    if index is None:
        return None
    args = command_tokens(cmdline)[index + 1 :]
    if args[:1] == ["--locale"]:
        args = args[2:]
    elif args[:1] and args[0].startswith("--locale="):
        args = args[1:]
    if args[:1] and args[0] in SERVE_MAINTENANCE_COMMANDS:
        return None
    if args[:1] == ["serve"]:
        args = args[1:]
    i = 0
    while i < len(args):
        token = args[i]
        if token in SERVE_OPTIONS_WITH_VALUE:
            i += 2
        elif token.startswith("-"):
            i += 1
        else:
            return token
    return None


def _win32_process_apis(*, include_ntdll: bool = False):
    """配置 Win32 kernel32/ntdll 进程与事件 API 的 argtypes/restype，避免 64 位句柄截断。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    if hasattr(kernel32, "IsWow64Process"):
        kernel32.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        kernel32.IsWow64Process.restype = wintypes.BOOL
    kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.SetEvent.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    if not include_ntdll:
        return ctypes, wintypes, kernel32
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    return ctypes, wintypes, kernel32, ntdll


def _windows_process_cwd(pid: int) -> Optional[str]:
    """通过 Win32 PEB 读取同架构/同权限进程的当前工作目录；受限或跨架构时返回 None。"""
    if pid <= 0:
        return None
    if pid == os.getpid():
        try:
            return os.getcwd()
        except OSError:
            return None
    import ctypes

    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    ctypes, wintypes, kernel32, ntdll = _win32_process_apis(include_ntdll=True)
    # PROCESS_QUERY_INFORMATION (0x0400) | PROCESS_VM_READ (0x0010)
    handle = kernel32.OpenProcess(0x0410, False, pid)
    if not handle:
        return None
    try:
        # 64 位进程检查 WoW64：32 位子进程 PEB 布局不同，不猜
        wow64 = wintypes.BOOL(False)
        if hasattr(kernel32, "IsWow64Process") and kernel32.IsWow64Process(handle, ctypes.byref(wow64)) and wow64.value:
            return None

        class _PBI(ctypes.Structure):
            _fields_ = [
                ("Reserved1", ctypes.c_void_p),
                ("PebBaseAddress", ctypes.c_void_p),
                ("Reserved2", ctypes.c_void_p * 2),
                ("UniqueProcessId", ctypes.c_void_p),
                ("Reserved3", ctypes.c_void_p),
            ]

        pbi = _PBI()
        ret_len = wintypes.ULONG()
        # ProcessBasicInformation = 0
        if (
            ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len))
            != 0
        ):
            return None
        if not pbi.PebBaseAddress:
            return None

        def read_ptr(addr: int) -> Optional[int]:
            val = ctypes.c_uint64()
            read = ctypes.c_size_t()
            if not kernel32.ReadProcessMemory(handle, ctypes.c_void_p(addr), ctypes.byref(val), 8, ctypes.byref(read)):
                return None
            return val.value

        params_addr = read_ptr(pbi.PebBaseAddress + 0x20)
        if not params_addr:
            return None

        class _UnicodeString(ctypes.Structure):
            _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_uint64)]

        us = _UnicodeString()
        read = ctypes.c_size_t()
        # RTL_USER_PROCESS_PARAMETERS.CurrentDirectory.DosPath 位于 x64 +0x38
        if not kernel32.ReadProcessMemory(
            handle, ctypes.c_void_p(params_addr + 0x38), ctypes.byref(us), ctypes.sizeof(us), ctypes.byref(read)
        ):
            return None
        if not us.Length or not us.Buffer or us.Length > 65534:
            return None
        buf = ctypes.create_string_buffer(us.Length)
        if not kernel32.ReadProcessMemory(handle, ctypes.c_void_p(us.Buffer), buf, us.Length, ctypes.byref(read)):
            return None
        cwd = buf.raw[: read.value].decode("utf-16-le", errors="replace").rstrip("\x00")
        return cwd or None
    except OSError:
        return None
    finally:
        kernel32.CloseHandle(handle)


def process_cwd(pid: int) -> Optional[str]:
    """进程的当前目录（解析相对的目录参数用）；拿不到返回 None。"""
    if _is_windows():
        return _windows_process_cwd(pid)
    if sys.platform == "darwin":
        try:
            done = subprocess.run(
                ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        for line in done.stdout.splitlines():
            if line.startswith("n"):
                return line[1:]
        return None
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


def _windows_listening_port_of(pid: int) -> Optional[int]:
    """只读 Windows TCP 监听表（iphlpapi.GetExtendedTcpTable），目录已删时仍可定位端口。"""
    if pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    try:
        iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
        # TCP_TABLE_OWNER_PID_LISTENER = 3, AF_INET = 2, AF_INET6 = 23
        get_table = iphlpapi.GetExtendedTcpTable
        get_table.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.BOOL,
            wintypes.ULONG,
            ctypes.c_int,
            wintypes.ULONG,
        ]
        get_table.restype = wintypes.DWORD

        class _TcpRow4(ctypes.Structure):
            _fields_ = [
                ("dwState", wintypes.DWORD),
                ("dwLocalAddr", wintypes.DWORD),
                ("dwLocalPort", wintypes.DWORD),
                ("dwRemoteAddr", wintypes.DWORD),
                ("dwRemotePort", wintypes.DWORD),
                ("dwOwningPid", wintypes.DWORD),
            ]

        class _TcpRow6(ctypes.Structure):
            _fields_ = [
                ("ucLocalAddr", ctypes.c_ubyte * 16),
                ("dwLocalScopeId", wintypes.DWORD),
                ("dwLocalPort", wintypes.DWORD),
                ("ucRemoteAddr", ctypes.c_ubyte * 16),
                ("dwRemoteScopeId", wintypes.DWORD),
                ("dwRemotePort", wintypes.DWORD),
                ("dwState", wintypes.DWORD),
                ("dwOwningPid", wintypes.DWORD),
            ]

        for family, row_cls in ((socket.AF_INET, _TcpRow4), (socket.AF_INET6, _TcpRow6)):
            size = wintypes.DWORD(0)
            rc = get_table(None, ctypes.byref(size), False, family, 3, 0)
            if rc not in (0, 122) or size.value < 4:  # ERROR_INSUFFICIENT_BUFFER = 122
                continue
            buf = ctypes.create_string_buffer(size.value)
            if get_table(buf, ctypes.byref(size), False, family, 3, 0) != 0:
                continue
            count = wintypes.DWORD.from_buffer_copy(buf.raw[:4]).value
            row_size = ctypes.sizeof(row_cls)
            base = ctypes.addressof(buf) + 4
            for idx in range(count):
                if 4 + (idx + 1) * row_size > size.value:
                    break
                row = row_cls.from_address(base + idx * row_size)
                if row.dwOwningPid == pid and row.dwState == 2:  # MIB_TCP_STATE_LISTEN = 2
                    port = socket.ntohs(row.dwLocalPort & 0xFFFF)
                    if 1 <= port <= 65535:
                        return port
    except (OSError, AttributeError, ValueError):
        pass
    try:
        done = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        for line in done.stdout.splitlines():
            parts = line.split()
            if (
                len(parts) >= 5
                and parts[0].upper() == "TCP"
                and parts[3].upper() == "LISTENING"
                and parts[4].isdigit()
                and int(parts[4]) == pid
                and ":" in parts[1]
            ):
                port = int(parts[1].rsplit(":", 1)[1])
                if 1 <= port <= 65535:
                    return port
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def listening_port_of(pid: int) -> Optional[int]:
    """只读进程的 TCP 监听元数据，目录已删时仍可获得实际端口。"""
    if _is_windows():
        return _windows_listening_port_of(pid)
    if sys.platform.startswith("linux"):
        try:
            inodes = {
                os.readlink(fd)[8:-1]
                for fd in Path(f"/proc/{pid}/fd").iterdir()
                if os.readlink(fd).startswith("socket:[")
            }
            for family in ("tcp", "tcp6"):
                for line in Path(f"/proc/{pid}/net/{family}").read_text().splitlines()[1:]:
                    fields = line.split()
                    if len(fields) > 9 and fields[3] == "0A" and fields[9] in inodes:
                        return int(fields[1].rsplit(":", 1)[1], 16)
        except (OSError, ValueError):
            pass
    try:
        done = subprocess.run(
            ["lsof", "-a", "-P", "-n", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        for line in done.stdout.splitlines():
            if line.startswith("n") and ":" in line:
                port = int(line.rsplit(":", 1)[1])
                if 1 <= port <= 65535:
                    return port
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def server_port_of(pid: int, review_dir: Optional[Path], cmdline: str = "") -> Optional[int]:
    """状态文件优先，其次实际监听端口，最后保留显式请求端口作为排障证据。"""
    try:
        info = json.loads((review_dir / STATUS_FILE).read_text(encoding="utf-8")) if review_dir else {}
    except (OSError, ValueError):
        info = {}
    port = info.get("port") if isinstance(info, dict) else None
    if (
        isinstance(info, dict)
        and info.get("pid") == pid
        and isinstance(port, int)
        and not isinstance(port, bool)
        and 1 <= port <= 65535
    ):
        return port
    port = listening_port_of(pid)
    if port is not None:
        return port
    tokens = command_tokens(cmdline)
    for index, token in enumerate(tokens):
        raw = (
            token.partition("=")[2]
            if token.startswith("--port=")
            else (tokens[index + 1] if token == "--port" and index + 1 < len(tokens) else "")
        )
        if raw.isdigit() and 1 <= int(raw) <= 65535:
            return int(raw)
    return None


def _resolve_dir_argument(arg: str, entries: dict, cwd: Optional[str]) -> Optional[Path]:
    """把 serve.py 命令行里的目录参数解析为审阅目录，顺序与 ledger.resolve_dir 一致：
    按进程 cwd 已存在的路径直接用；带路径分隔符、以 . 或 ~ 开头、不像审阅标识的按路径处理；
    其余当审阅标识（前缀）从台账查，查不到或有歧义返回 None（按「不在台账里」处理）。
    进程 cwd 未知（None）时相对路径原样返回。"""
    path = Path(arg).expanduser()
    if not path.is_absolute() and cwd:
        path = Path(cwd) / path
    key = arg.strip().lower()
    if (
        (path.is_absolute() and path.exists())
        or "/" in arg
        or os.sep in arg
        or arg.startswith((".", "~"))
        or not skill_ledger_module().RID_PREFIX.fullmatch(key)
    ):
        return path
    hits = [rid for rid in entries if rid.startswith(key)]
    if len(hits) != 1:
        return None
    return Path(entries[hits[0]]["dir"])


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def check_ledger_readable(ctx: DoctorContext) -> CheckResult:
    entries, error = load_ledger(ctx)
    if error is not None:
        home = Path(ctx.ledger_home) if ctx.ledger_home is not None else ledger_home()
        return CheckResult(
            "ledger-readable",
            CATEGORY_RUNTIME,
            LEVEL_FAIL,
            error,
            f"{_python_cli()} -m json.tool {_quote_cli(str(home / 'reviews.json'))}",
        )
    return CheckResult(
        "ledger-readable", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.ledgerReadable.ok", count=len(entries))
    )


def find_stale_entries(entries: dict) -> list:
    """台账里的失效记录 [(审阅标识, 端口)]：目录不在（missing）或标识对不上（mismatch）。"""
    mod = skill_ledger_module()
    return [(rid, e.get("port")) for rid, e in entries.items() if mod.entry_state(rid, e) != "ok"]


def check_ledger_stale(ctx: DoctorContext) -> CheckResult:
    entries, error = load_ledger(ctx)
    if error is not None:
        return CheckResult("ledger-stale", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.ledgerStale.skip"))
    stale = find_stale_entries(entries)
    if not stale:
        return CheckResult("ledger-stale", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.ledgerStale.ok"))
    detail = join(
        [T("doctor.staleItem" if port else "doctor.staleItemNoPort", rid=rid[:8], port=port) for rid, port in stale]
    )
    return CheckResult(
        "ledger-stale",
        CATEGORY_RUNTIME,
        LEVEL_WARN,
        T("doctor.ledgerStale.warn", count=len(stale), detail=detail),
        repair_fix(ctx.repo, "--forget-stale"),
    )


def check_port_pool(ctx: DoctorContext) -> CheckResult:
    """只探测台账里已分配给审阅的专属端口；池里未分配的端口被占用无害（分配时会跳过）。"""
    entries, error = load_ledger(ctx)
    if error is not None:
        return CheckResult("port-pool", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.portPool.skip"))
    assigned = sorted(
        {
            e["port"]
            for e in entries.values()
            if isinstance(e.get("port"), int) and not isinstance(e.get("port"), bool) and 1 <= e["port"] <= 65535
        }
    )
    if not assigned:
        return CheckResult("port-pool", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.portPool.none"))
    probe = ctx.port_probe if ctx.port_probe is not None else probe_port
    foreign = [port for port in assigned if (found := probe(port)) is not None and found.get("app") != APP]
    if foreign:
        fix = (
            "Get-NetTCPConnection -LocalPort " + ",".join(map(str, foreign))
            if _is_windows()
            else "lsof -nP -iTCP:" + ",".join(map(str, foreign)) + " -sTCP:LISTEN"
        )
        return CheckResult(
            "port-pool", CATEGORY_RUNTIME, LEVEL_FAIL, T("doctor.portPool.foreign", ports=join(foreign)), fix
        )
    return CheckResult("port-pool", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.portPool.ok", count=len(assigned)))


def served_review_dir(pid: int, probe) -> Optional[Path]:
    """服务自报的审阅目录：经进程的监听端口请求 /api/health，pid 对得上才采信。

    ps 输出不保留引号，含空格或缩写选项的命令行解析不可靠；能问到服务本身时以它为准。
    """
    port = listening_port_of(pid)
    info = probe(port) if port is not None else None
    if (
        isinstance(info, dict)
        and info.get("app") == APP
        and info.get("pid") == pid
        and isinstance(info.get("dir"), str)
        and info["dir"]
    ):
        return Path(info["dir"])
    return None


def find_orphan_servers(entries: dict, lister, probe=None, extra_copy: Optional[Path] = None) -> list:
    """枚举残留服务，返回 [(pid, 端口, 审阅目录)]：运行中的 serve.py，托管的审阅目录
    不在台账里或已不存在。端口/目录定位不到时为 None（如目录已删、标识查不到）。"""
    probe = probe if probe is not None else probe_port
    orphans = []
    for pid, cmdline in lister():
        arg = serve_dir_argument(cmdline, pid, extra_copy)
        if arg is None:
            continue
        review_dir = served_review_dir(pid, probe)
        if review_dir is None:
            cwd = None if Path(arg).expanduser().is_absolute() else process_cwd(pid)
            review_dir = _resolve_dir_argument(arg, entries, cwd)
        if (
            review_dir is None
            or not review_dir.is_dir()
            or not any(_same_dir(review_dir, Path(e["dir"])) for e in entries.values())
        ):
            port = server_port_of(pid, review_dir, cmdline)
            orphans.append((pid, port, review_dir))
    return orphans


def check_orphan_servers(ctx: DoctorContext) -> CheckResult:
    """残留服务：运行中的 serve.py，托管的审阅目录不在台账里或已不存在。"""
    entries, error = load_ledger(ctx)
    if error is not None:
        return CheckResult("orphan-servers", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.orphans.skip"))
    lister = ctx.process_lister if ctx.process_lister is not None else list_processes
    try:
        processes = lister()
    except ProcessEnumerationError as exc:
        return CheckResult("orphan-servers", CATEGORY_RUNTIME, LEVEL_FAIL, T("doctor.orphans.unverified", detail=exc))
    orphans = find_orphan_servers(entries, lambda: processes, ctx.port_probe, extra_copy=ctx.skill_copy)
    if orphans:
        detail = join(
            [
                T("doctor.orphanItem" if port else "doctor.orphanItemNoPort", pid=pid, port=port)
                for pid, port, _dir in orphans
            ],
            item=T("cli.ae.itemSeparator"),
        )
        return CheckResult(
            "orphan-servers",
            CATEGORY_RUNTIME,
            LEVEL_FAIL,
            T("doctor.orphans.found", count=len(orphans), detail=detail),
            repair_fix(ctx.repo, "--stop-orphans", target=ctx.target),
        )
    running = sum(1 for pid, cmdline in processes if serve_dir_argument(cmdline, pid, ctx.skill_copy) is not None)
    suffix = T("doctor.orphans.noneRunning", count=running) if running else ""
    return CheckResult("orphan-servers", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.orphans.none") + suffix)


def vault_fix(repo: Optional[Path], *subargs: str) -> str:
    script = repo / "ae.py" if repo else Path("ae.py")
    return " ".join([_python_cli(), _quote_cli(str(script)), "vault", *subargs])


def _leftover_mount_result(mount: Path, repo: Optional[Path]) -> CheckResult:
    """区分冲突挂载点、空的遗留挂载点与非空遗留目录/异常路径，给出安全的修复命令。"""
    is_mount = False
    with contextlib.suppress(OSError):
        is_mount = mount.is_mount()
    if is_mount:
        fix = f"hdiutil detach {_quote_cli(str(mount))}" if sys.platform == "darwin" else vault_fix(repo, "lock")
        return CheckResult("vault", CATEGORY_RUNTIME, LEVEL_FAIL, T("doctor.vault.mountConflict", path=mount), fix)
    if not mount.is_symlink() and mount.is_dir():
        try:
            empty = not any(mount.iterdir())
        except OSError:
            empty = False
        if empty:
            return CheckResult(
                "vault",
                CATEGORY_RUNTIME,
                LEVEL_FAIL,
                T("doctor.vault.staleMountEmpty", path=mount),
                f"rmdir {_quote_cli(str(mount))}",
            )
    return CheckResult(
        "vault",
        CATEGORY_RUNTIME,
        LEVEL_FAIL,
        T("doctor.vault.staleMountNonEmpty", path=mount),
        f"ls -la {_quote_cli(str(mount))}",
    )


def check_vault(ctx: DoctorContext) -> CheckResult:
    """检查保险箱平台支持、遗留挂载点与解锁态守护进程存活。只读，不创建目录。"""
    try:
        vault = skill_module("vault")
        vault_daemon = skill_module("vault_daemon")
    except ImportError:
        return CheckResult(
            "vault",
            CATEGORY_RUNTIME,
            LEVEL_PASS,
            T("doctor.vault.incomplete", path=SKILL_SRC / "scripts" / "vault.py"),
        )
    if not vault.supported():
        return CheckResult("vault", CATEGORY_RUNTIME, LEVEL_WARN, T("doctor.vault.unsupported"))
    home = Path(ctx.ledger_home).expanduser().resolve() if ctx.ledger_home is not None else ledger_home()
    image = home / vault.IMAGE_NAME
    mount = home / vault.MOUNT_NAME
    if not os.path.lexists(image) and not os.path.lexists(mount):
        return CheckResult("vault", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.vault.absent"))
    try:
        box = vault.Vault(home)
        status = box.status()
    except vault.VaultError as exc:
        if exc.code in ("mount-conflict", "unsafe-path") and os.path.lexists(mount):
            return _leftover_mount_result(mount, ctx.repo)
        if exc.code == "mount-conflict":
            return CheckResult(
                "vault",
                CATEGORY_RUNTIME,
                LEVEL_FAIL,
                T("doctor.vault.mountConflict", path=mount),
                vault_fix(ctx.repo, "status"),
            )
        return CheckResult(
            "vault",
            CATEGORY_RUNTIME,
            LEVEL_FAIL,
            T("doctor.vault.statusError", detail=exc.message()),
            vault_fix(ctx.repo, "status"),
        )
    if not status.unlocked:
        if os.path.lexists(mount):
            return _leftover_mount_result(mount, ctx.repo)
        return CheckResult("vault", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.vault.locked"))
    daemon = vault_daemon.status(home)
    if not daemon["running"]:
        return CheckResult(
            "vault",
            CATEGORY_RUNTIME,
            LEVEL_FAIL,
            T("doctor.vault.noDaemon"),
            vault_fix(ctx.repo, "lock"),
        )
    return CheckResult("vault", CATEGORY_RUNTIME, LEVEL_PASS, T("doctor.vault.unlocked", pid=daemon["pid"]))


# ── 可选工具（缺失只警告，不影响退出码） ────────────────────────


def tool_fix(package: str) -> str:
    """可选工具缺失时的安装提示：按平台给出包管理器命令或路径说明。"""
    if _is_windows():
        win_hints = {
            "python3.12": "winget install Python.Python.3.12",
            "libreoffice": "winget install TheDocumentFoundation.LibreOffice",
            "poppler": "winget install oschwartz10612.Poppler  # add poppler bin to PATH if needed",
            "poppler-utils": "winget install oschwartz10612.Poppler  # add poppler bin to PATH if needed",
            "fontconfig": "Optional on Windows (system font registry is used); install fontconfig on PATH if fc-list is needed",
        }
        return win_hints.get(package, f"winget install {package}")
    if sys.platform == "darwin":
        return f"brew install --cask {package}" if package == "libreoffice" else f"brew install {package}"
    return f"sudo apt install {package}"


def _find_pdffonts_tool() -> Optional[str]:
    try:
        mod = skill_module("check_pptx_fonts")
    except (ImportError, AttributeError):
        return shutil.which("pdffonts")
    found = mod.find_pdffonts()
    return found if (shutil.which(found) or Path(found).is_file()) else None


def _find_soffice_tool() -> Optional[str]:
    try:
        mod = skill_module("pptx_report")
    except (ImportError, AttributeError):
        return shutil.which("soffice")
    return mod.find_soffice()


def _find_pdftoppm_tool() -> Optional[str]:
    try:
        mod = skill_module("pptx_report")
    except (ImportError, AttributeError):
        return shutil.which("pdftoppm")
    return mod.find_rasterizer()


def check_fc_list(ctx: DoctorContext) -> CheckResult:
    if shutil.which("fc-list"):
        return CheckResult("fc-list", CATEGORY_TOOLS, LEVEL_PASS, T("doctor.fcList.ok"))
    msg_key = "doctor.fcList.winWarn" if _is_windows() else "doctor.fcList.warn"
    return CheckResult("fc-list", CATEGORY_TOOLS, LEVEL_WARN, T(msg_key), tool_fix("fontconfig"))


def check_pdffonts(ctx: DoctorContext) -> CheckResult:
    if _find_pdffonts_tool():
        return CheckResult("pdffonts", CATEGORY_TOOLS, LEVEL_PASS, T("doctor.pdffonts.ok"))
    package = "poppler" if sys.platform == "darwin" or _is_windows() else "poppler-utils"
    return CheckResult("pdffonts", CATEGORY_TOOLS, LEVEL_WARN, T("doctor.pdffonts.warn"), tool_fix(package))


def check_libreoffice(ctx: DoctorContext) -> CheckResult:
    found = _find_soffice_tool()
    if found:
        return CheckResult("libreoffice", CATEGORY_TOOLS, LEVEL_PASS, T("doctor.libreoffice.ok", path=found))
    return CheckResult("libreoffice", CATEGORY_TOOLS, LEVEL_WARN, T("doctor.libreoffice.warn"), tool_fix("libreoffice"))


def check_pdftoppm(ctx: DoctorContext) -> CheckResult:
    found = _find_pdftoppm_tool()
    if found:
        return CheckResult("pdftoppm", CATEGORY_TOOLS, LEVEL_PASS, T("doctor.pdftoppm.ok", path=found))
    package = "poppler" if sys.platform == "darwin" or _is_windows() else "poppler-utils"
    return CheckResult("pdftoppm", CATEGORY_TOOLS, LEVEL_WARN, T("doctor.pdftoppm.warn"), tool_fix(package))


# ── 开发环境（仅在仓库内运行时执行，见 REPO_CHECKS） ─────────────


def git_config(repo: Path, key: str) -> Optional[str]:
    """读仓库的 git 配置；git 不可用或未设置时返回 None。"""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", key],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = done.stdout.strip() if done.returncode == 0 else ""
    return value or None


def check_git_hooks(ctx: DoctorContext) -> CheckResult:
    expected = ctx.repo / "tools" / "git-hooks"
    configured = git_config(ctx.repo, "core.hooksPath")
    if configured is not None:
        hooks = Path(configured).expanduser()
        if not hooks.is_absolute():
            hooks = ctx.repo / hooks
        if Path(os.path.normpath(hooks)) == Path(os.path.normpath(expected)) and expected.is_dir():
            return CheckResult("git-hooks", CATEGORY_DEV, LEVEL_PASS, T("doctor.gitHooks.ok"))
    fix = (
        f"git -C {_quote_cli(str(ctx.repo))} config core.hooksPath tools/git-hooks"
        if _is_windows()
        else f"sh {ctx.repo / 'tools' / 'setup-dev.sh'}"
    )
    return CheckResult("git-hooks", CATEGORY_DEV, LEVEL_WARN, T("doctor.gitHooks.warn"), fix)


def find_chrome() -> Optional[str]:
    """定位端到端测试用的 Chrome/Edge：Windows 探测 Chrome 与 Edge，POSIX 探测 Chrome。"""
    if _is_windows():
        for name in ("chrome", "chrome.exe", "msedge", "msedge.exe"):
            found = shutil.which(name)
            if found:
                return found
        roots = [
            Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData") if os.environ.get(k)
        ]
        suffixes = (
            Path("Google") / "Chrome" / "Application" / "chrome.exe",
            Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
        )
        for root in roots:
            for suffix in suffixes:
                candidate = root / suffix
                if candidate.is_file():
                    return str(candidate)
        return None
    if sys.platform == "darwin":
        candidates = (
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path.home() / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome",
        )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return None
    if sys.platform.startswith("linux"):
        for name in ("google-chrome", "google-chrome-stable"):
            found = shutil.which(name)
            if found:
                return found
        chrome = Path("/opt/google/chrome/chrome")
        return str(chrome) if chrome.is_file() else None
    return None


def check_chrome(ctx: DoctorContext) -> CheckResult:
    probe = ctx.chrome_probe if ctx.chrome_probe is not None else find_chrome
    found = probe()
    if found:
        return CheckResult("e2e-chrome", CATEGORY_DEV, LEVEL_PASS, T("doctor.chrome.ok", path=found))
    return CheckResult("e2e-chrome", CATEGORY_DEV, LEVEL_WARN, T("doctor.chrome.warn"))


# 全部检查项：doctor 按此顺序执行；后续工单在元组里追加新检查项函数
CHECKS = (
    check_python,
    check_copy_present,
    check_copy_source,
    check_copy_sync,
    check_copy_version,
    check_links,
    check_independent_copies,
    check_ledger_readable,
    check_ledger_stale,
    check_port_pool,
    check_orphan_servers,
    check_vault,
    check_fc_list,
    check_pdffonts,
    check_libreoffice,
    check_pdftoppm,
)

# 仅在当前工作目录位于来源仓库内时运行；能定位来源仓库不等于正在仓库内运行。
REPO_CHECKS = (check_git_hooks, check_chrome)


def run_doctor(ctx: DoctorContext):
    cwd = (ctx.cwd or Path.cwd()).resolve()
    repo = ctx.repo.resolve() if ctx.repo is not None else None
    inside_repo = repo is not None and (cwd == repo or repo in cwd.parents)
    checks = CHECKS + REPO_CHECKS if inside_repo else CHECKS
    return [check(ctx) for check in checks]


def summarize(results):
    counts = {LEVEL_PASS: 0, LEVEL_WARN: 0, LEVEL_FAIL: 0}
    for result in results:
        counts[result.level] += 1
    # 键名本身就是语言无关的判定值，旧消费者照旧读取
    return {"pass": counts[LEVEL_PASS], "warn": counts[LEVEL_WARN], "fail": counts[LEVEL_FAIL]}


def result_payload(result: CheckResult) -> dict:
    """--json 里一个检查项：既有中文字段原样保留，另加语言无关的判定字段。

    category / level 是旧消费者在读的判定字段，恒为中文、不随 locale 改值；
    status / category_id 让新消费者不必比较本地化标签就能判断状态。
    """
    payload = dataclasses.asdict(result)
    payload["status"] = LEVEL_STATUS[result.level]
    payload["category_id"] = CATEGORY_IDS[result.category]
    return payload


def print_doctor(results) -> None:
    """文字输出：按类别分组，失败项附修复命令。类别与级别只在这一层按语言显示。"""
    categories = []
    for result in results:
        if result.category not in categories:
            categories.append(result.category)
    for category in categories:
        print(T("doctor.cat." + CATEGORY_IDS[category]))
        for result in (r for r in results if r.category == category):
            print(
                T(
                    "doctor.item",
                    level=T("doctor.level." + LEVEL_STATUS[result.level]),
                    code=result.code,
                    message=result.message,
                )
            )
            if result.fix_command:
                print(T("doctor.fix", command=result.fix_command))
    print(T("doctor.summary", **summarize(results)))


def cmd_doctor(args) -> int:
    target = getattr(args, "target", None)
    skill_copy = resolve_copy_dir(target)
    record = read_record(skill_copy, target)
    repo = resolve_repo(record)
    results = run_doctor(DoctorContext(skill_copy=skill_copy, repo=repo, record=record, target=target))
    if args.as_json:
        # 结构化输出只走 stdout：正常结果与错误都是合法 JSON，终端提示一律去 stderr
        print(
            json.dumps(
                {
                    "schema": DOCTOR_SCHEMA,
                    "locale": current_locale(),
                    "results": [result_payload(r) for r in results],
                    "summary": summarize(results),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print_doctor(results)
    return 1 if any(r.level == LEVEL_FAIL for r in results) else 0


# ── 修复 ───────────────────────────────────────────────────────
# 修复计划由体检结果（同一组检查项）生成，执行前先打印；安全项自动修（重新同步技能副本、
# 修复悬空链接、启用 git 钩子）；删除台账失效记录、结束残留服务、把实目录换成软链接
# 是破坏性操作，必须加显式参数。

# 三个「技能副本」检查项合并为一个重新同步动作
REPAIR_COPY_CODES = ("skill-copy-present", "skill-copy-sync", "skill-copy-version")
# 计划项类别 → 覆盖的检查项编号（用于计算「不能自动修复」的剩余问题）
REPAIR_KIND_CODES = {
    "resync-copy": REPAIR_COPY_CODES,
    "fix-links": ("skill-links",),
    "git-hooks": ("git-hooks",),
    "forget-stale": ("ledger-stale",),
    "stop-orphans": ("orphan-servers",),
    "replace-copies": ("independent-copies",),
}


@dataclasses.dataclass
class PlanItem:
    """修复计划里的一项；flag 非空表示破坏性操作，需要对应显式参数才执行。"""

    kind: str  # 动作类别：resync-copy / fix-links / git-hooks / forget-stale / stop-orphans / replace-copies
    problem: str  # 问题描述（取体检项的说明）
    action: str  # 修复动作（给用户看）
    flag: str = ""  # 需要的显式参数；空 = 安全项，自动执行


def plan_from_results(results) -> list:
    """由体检结果生成修复计划：只收 ae.py 能修的项，其余问题见体检输出。"""
    by_code = {r.code: r for r in results}
    plan = []
    copy_broken = next(
        (by_code[code] for code in REPAIR_COPY_CODES if code in by_code and by_code[code].level == LEVEL_FAIL), None
    )
    if copy_broken is not None:
        plan.append(PlanItem("resync-copy", copy_broken.message, T("cli.ae.plan.resync")))
    r = by_code.get("skill-links")
    if r is not None and r.level == LEVEL_FAIL:
        plan.append(PlanItem("fix-links", r.message, T("cli.ae.plan.links")))
    r = by_code.get("git-hooks")
    if r is not None and r.level in (LEVEL_WARN, LEVEL_FAIL):
        plan.append(PlanItem("git-hooks", r.message, T("cli.ae.plan.hooks")))
    r = by_code.get("ledger-stale")
    if r is not None and r.level in (LEVEL_WARN, LEVEL_FAIL):
        plan.append(PlanItem("forget-stale", r.message, T("cli.ae.plan.forgetStale"), "--forget-stale"))
    r = by_code.get("orphan-servers")
    if r is not None and r.level == LEVEL_FAIL:
        plan.append(PlanItem("stop-orphans", r.message, T("cli.ae.plan.stopOrphans"), "--stop-orphans"))
    r = by_code.get("independent-copies")
    if r is not None and r.level == LEVEL_WARN:
        plan.append(PlanItem("replace-copies", r.message, T("cli.ae.plan.replaceCopies"), "--replace-with-links"))
    return plan


def recreate_link(link: Path, copy_dir: Path) -> None:
    """把链接位置重建为指向技能副本的软链接（悬空、指向别处、已删除统一走这里）。"""
    if link.is_symlink():
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(str(copy_dir.resolve()), str(link), target_is_directory=True)


def repair_links(ctx: DoctorContext) -> tuple:
    """修复指向技能副本的链接；返回（已重建的链接条目, 无法修复的说明）。"""
    if not ctx.skill_copy.is_dir():
        return [], [T("cli.ae.repair.copyMissing", path=ctx.skill_copy)]
    created, stuck = [], []
    for entry in known_links(ctx):
        if not (isinstance(entry, dict) and isinstance(entry.get("path"), str)):
            continue
        link = Path(entry["path"])
        if _link_status(link, ctx.skill_copy) == "正常":
            continue
        if link.exists() and not link.is_symlink():
            # 位置被非链接内容占用：与 install 同样不覆盖，留给用户手工处理
            stuck.append(
                T(
                    "cli.ae.repair.linkOccupied",
                    agent=entry.get("agent") or T("doctor.links.unknownAgent"),
                    path=entry["path"],
                )
            )
            continue
        try:
            recreate_link(link, ctx.skill_copy)
        except OSError as exc:
            if _is_symlink_privilege_error(exc):
                spec = link_fix_spec(entry)
                stuck.append(_privilege_error_message(ctx.repo, [spec] if spec else [], ctx.target))
                continue
            raise
        created.append({"agent": entry.get("agent", ""), "path": entry["path"]})
    return created, stuck


def forget_stale_entries(entries: dict) -> list:
    """删除台账里的失效记录并释放专属端口（用技能本体 ledger.py 的 forget 官方 API）。

    动手前按当前台账复核：条目已不在、或已恢复有效（如外接盘重新挂上）时跳过，不误删。
    返回 [(审阅标识, 端口, 说明)]，说明为 None 表示已删除。
    """
    mod = skill_ledger_module()
    done = []
    for rid, port in find_stale_entries(entries):
        try:
            current = mod.entries()
        except (mod.LedgerError, OSError) as e:
            done.append((rid, port, T("doctor.forgetUnreadable", detail=e)))
            continue
        entry = current.get(rid)
        if entry is None:
            done.append((rid, port, T("doctor.forgetSkipGone")))
        elif mod.entry_state(rid, entry) == "ok":
            done.append((rid, port, T("doctor.forgetSkipRecovered")))
        else:
            try:
                mod.forget(rid)
                done.append((rid, port, None))
            except (mod.LedgerError, OSError) as e:
                done.append((rid, port, T("doctor.forgetFailed", detail=e)))
    return done


def stop_orphan_servers(entries: dict, lister, extra_copy: Optional[Path] = None) -> list:
    """结束残留服务：先按残留定义筛选，再用共享 stop_servers（SIGTERM 优雅停止，等不到 SIGKILL）。
    返回 [(pid, 端口, 说明)]，说明为 None 表示已停止。"""
    processes = lister()
    orphans = find_orphan_servers(entries, lambda: processes, extra_copy=extra_copy)
    if not orphans:
        return []
    pids = {pid for pid, _, _ in orphans}
    stuck = {
        pid
        for pid, _command in stop_servers(
            [(pid, command) for pid, command in processes if pid in pids], extra_copy=extra_copy
        )
    }
    return [(pid, port, None if pid not in stuck else T("doctor.stopRefused")) for pid, port, _dir in orphans]


_BACKUP_PREFIX = ".ae-replace-backup-"
_RESTORE_OCCUPIED = object()


def _is_privilege(exc: BaseException) -> bool:
    """没有建立软链接的权限。不提权。Windows 的 1314 是缺少创建符号链接的特权。"""
    if not isinstance(exc, OSError):
        return False
    if isinstance(exc, PermissionError) or exc.errno in (errno.EPERM, errno.EACCES):
        return True
    return getattr(exc, "winerror", None) == 1314


def _backup_path(path: Path) -> Optional[Path]:
    parent = path.parent
    for _ in range(16):
        candidate = parent / f"{_BACKUP_PREFIX}{secrets.token_hex(4)}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
    return None


def _restore_replaced_dir(backup: Path, path: Path):
    """把备份移回原位。成功返回 None。原位已有实目录时返回 _RESTORE_OCCUPIED。

    其他失败返回系统错误原文。只删除本次可能留下的软链接，不动实目录。
    """
    try:
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            return _RESTORE_OCCUPIED
        os.replace(str(backup), str(path))
    except OSError as exc:
        return str(exc)
    return None


def replace_independent_copy(path: Path, copy_dir: Path, repo: Optional[Path]) -> Optional[str]:
    """把实目录换成指向正本的软链接。成功返回 None；失败时原目录仍在，返回说明。

    先改名到旁边的备份，链接建成后再删备份。链接失败则把备份移回，不提权。
    """
    path = Path(path)
    copy_dir = Path(copy_dir)
    upgrade = install_fix(repo, path.parent)
    if not _is_real_dir(path):
        return T("cli.ae.repair.copyReplaceNotDir", path=path)
    if _same_copy(path, copy_dir) or paths_overlap(path, copy_dir):
        return T("cli.ae.repair.copyReplaceSame", path=path)
    sources = [Path(__file__).resolve().parent / SKILL_SRC]
    if repo is not None:
        sources.append(repo / SKILL_SRC)
    for source in sources:
        if paths_overlap(path, source):
            return T("cli.ae.repair.copyReplaceSource", path=path, source=source)
    try:
        usable = copy_dir.is_dir()
    except OSError:
        usable = False
    if not usable:
        return T("cli.ae.repair.copyReplaceNoCopy", path=path, command=install_fix(repo, None))
    backup = _backup_path(path)
    if backup is None:
        return T("cli.ae.repair.copyReplaceNoBackup", path=path)
    try:
        os.replace(str(path), str(backup))
    except OSError as exc:
        return T("cli.ae.repair.copyReplaceKept", path=path, detail=exc)
    try:
        os.symlink(str(copy_dir.resolve()), str(path), target_is_directory=True)
    except OSError as exc:
        restored = _restore_replaced_dir(backup, path)
        if restored is _RESTORE_OCCUPIED:
            return T("cli.ae.repair.copyReplaceRestoreBlocked", path=path, backup=backup, command=upgrade)
        if restored is not None:
            return T(
                "cli.ae.repair.copyReplaceRestoreFailed", path=path, backup=backup, detail=restored, command=upgrade
            )
        if _is_privilege(exc):
            return T("cli.ae.repair.linkPrivilege", path=path, command=upgrade)
        return T("cli.ae.repair.copyReplaceKept", path=path, detail=exc)
    try:
        shutil.rmtree(backup)
    except OSError:
        # 链接已经建成。备份删不掉时留下，不把已成功的替换说成失败。
        pass
    return None


def _kept_link_entries(existing: list, skill_copy: Path, created: list) -> list:
    """保留原记录的每一条，只追加新建且仍指向正本的链接。按路径去重。

    不用 merged_links：那条只留健康软链接，会把「已不是链接」的记录删掉，
    下次体检就不再报这条失败。
    """
    kept, seen = [], set()
    for entry in existing:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path or path in seen:
            continue
        kept.append(entry)
        seen.add(path)
    target = os.path.realpath(str(skill_copy))
    for entry in created:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path or path in seen:
            continue
        try:
            healthy = Path(path).is_symlink() and os.path.realpath(path) == target
        except OSError:
            healthy = False
        if not healthy:
            continue
        agent = entry.get("agent", "")
        kept.append({"agent": agent if isinstance(agent, str) else "", "path": path})
        seen.add(path)
    return kept


def _remember_created_links(skill_copy: Path, created: list) -> None:
    """把新建的链接补进安装记录，不改 tree、version 等其余字段。没有记录文件时不新建。"""
    record_path = skill_copy / RECORD_NAME
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(record, dict):
        return
    existing = record.get("links")
    if not isinstance(existing, list):
        existing = scan_links(skill_copy)
    record["links"] = _kept_link_entries(existing, skill_copy, created)
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def execute_plan(
    plan: list,
    ctx: DoctorContext,
    forget_stale: bool = False,
    stop_orphans: bool = False,
    replace_with_links: bool = False,
) -> tuple:
    """执行修复计划：破坏性项必须给出对应参数才动手。返回（报告行列表, 是否执行了动作）。"""
    lines, acted = [], False
    flag_given = {
        "--forget-stale": forget_stale,
        "--stop-orphans": stop_orphans,
        "--replace-with-links": replace_with_links,
    }
    resynced = False
    for item in plan:
        if item.flag and not flag_given.get(item.flag):
            continue
        acted = True
        if item.kind == "resync-copy":
            src = ctx.repo / SKILL_SRC if ctx.repo is not None else None
            if src is None or not src.is_dir():
                lines.append(T("cli.ae.repair.noSource", path=src if src is not None else T("cli.ae.repair.noRepo")))
                continue
            copy_skill(src, ctx.skill_copy)
            resynced = True
            lines.append(T("cli.ae.repair.resynced", path=ctx.skill_copy))
            # 副本回来了：悬空链接多半自愈，其余重建；随后按 install 的合并语义补写安装记录
            created, stuck = repair_links(ctx)
            previous = ctx.record if isinstance(ctx.record, dict) else {"links": scan_links(ctx.skill_copy)}
            write_record(ctx.skill_copy, ctx.repo, merged_links(previous, ctx.skill_copy, created))
            lines.extend(_link_report(created, stuck))
        elif item.kind == "fix-links":
            if resynced:
                continue  # 重新同步时已一并修过链接
            created, stuck = repair_links(ctx)
            lines.extend(_link_report(created, stuck))
        elif item.kind == "git-hooks":
            lines.extend(_enable_git_hooks(ctx.repo))
        elif item.kind == "forget-stale":
            entries, error = load_ledger(ctx)
            if error is not None:
                lines.append(T("cli.ae.repair.noForget", detail=error))
                continue
            for rid, port, note in forget_stale_entries(entries):
                lines.append(
                    T("cli.ae.repair.forgetNote", rid=rid[:8], port=_port_text(port), note=note)
                    if note is not None
                    else T("cli.ae.repair.forgot", rid=rid[:8], port=_port_text(port))
                )
        elif item.kind == "stop-orphans":
            entries, error = load_ledger(ctx)
            if error is not None:
                lines.append(T("cli.ae.repair.noStop", detail=error))
                continue
            lister = ctx.process_lister if ctx.process_lister is not None else list_processes
            try:
                stopped = stop_orphan_servers(entries, lister, extra_copy=ctx.skill_copy)
            except ProcessEnumerationError as exc:
                lines.append(T("cli.ae.repair.noStop", detail=exc))
                continue
            for pid, port, note in stopped:
                detail = T("cli.ae.repair.portDetail", port=port) if port else ""
                lines.append(
                    T("cli.ae.repair.stopped", pid=pid, detail=detail)
                    if note is None
                    else T("cli.ae.repair.stopNote", pid=pid, detail=detail, note=note)
                )
        elif item.kind == "replace-copies":
            try:
                usable = ctx.skill_copy.is_dir()
            except OSError:
                usable = False
            if not usable:
                lines.append(
                    T("cli.ae.repair.copyReplaceNoCopy", path=ctx.skill_copy, command=install_fix(ctx.repo, ctx.target))
                )
                continue
            created = []
            for name, occupied in find_independent_copies(ctx.skill_copy):
                detail = replace_independent_copy(occupied, ctx.skill_copy, ctx.repo)
                if detail is None:
                    lines.append(T("cli.ae.repair.copyReplaced", path=occupied))
                    created.append({"agent": name, "path": str(occupied)})
                else:
                    lines.append(detail)
            if created:
                _remember_created_links(ctx.skill_copy, created)
    return lines, acted


def _port_text(port) -> str:
    return T("cli.ae.repair.port", port=port) if port else T("cli.ae.repair.noPort")


def _link_report(created: list, stuck: list) -> list:
    lines = [
        T("cli.ae.repair.linkRebuilt", agent=entry.get("agent") or entry["path"], path=entry["path"])
        for entry in created
    ]
    lines.extend(T("cli.ae.repair.linkStuck", detail=note) for note in stuck)
    return lines


def _enable_git_hooks(repo: Optional[Path]) -> list:
    """启用 git 钩子：POSIX 执行 tools/setup-dev.sh，Windows 直接写 core.hooksPath（不依赖 bash）。"""
    script = repo / "tools" / "setup-dev.sh" if repo is not None else None
    if script is None or not script.is_file():
        return [T("cli.ae.repair.hooksNoScript", path=script)]
    if _is_windows():
        hooks_dir = repo / "tools" / "git-hooks"
        if not hooks_dir.is_dir():
            return [T("cli.ae.repair.hooksNoScript", path=hooks_dir)]
        try:
            done = subprocess.run(
                ["git", "-C", str(repo), "config", "core.hooksPath", "tools/git-hooks"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            return [T("cli.ae.repair.hooksFailed", detail=e)]
        if done.returncode == 0:
            return [T("cli.ae.repair.hooksDone")]
        return [T("cli.ae.repair.hooksFailed", detail=(done.stderr or done.stdout).strip())]
    try:
        # 脚本带 bash 语法（set -o pipefail），显式用 bash 执行
        done = subprocess.run(
            ["bash", str(script)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return [T("cli.ae.repair.hooksFailed", detail=e)]
    if done.returncode == 0:
        return [T("cli.ae.repair.hooksDone")]
    return [T("cli.ae.repair.hooksFailed", detail=(done.stderr or done.stdout).strip())]


def print_plan(
    plan: list,
    forget_stale: bool = False,
    stop_orphans: bool = False,
    dry_run: bool = False,
    replace_with_links: bool = False,
) -> None:
    print(T("cli.ae.repair.planTitle"))
    if not plan:
        print(T("cli.ae.repair.nothing"))
        return
    given = {"--forget-stale": forget_stale, "--stop-orphans": stop_orphans, "--replace-with-links": replace_with_links}
    for index, item in enumerate(plan, 1):
        if item.flag and not given.get(item.flag):
            note = T("cli.ae.repair.destructive", flag=item.flag)
        elif dry_run:
            note = T("cli.ae.repair.dryRun")
        else:
            note = ""
        print(T("cli.ae.repair.itemProblem", index=index, problem=item.problem))
        print(T("cli.ae.repair.itemAction", action=item.action, note=note))


def _print_unrepairable(results, plan) -> None:
    covered = {code for item in plan for code in REPAIR_KIND_CODES.get(item.kind, ())}
    rest = [r.code for r in results if r.level != LEVEL_PASS and r.code not in covered]
    if rest:
        print(T("cli.ae.repair.unrepairable", count=len(rest), codes=join(rest)))


def _fresh_context(target: Optional[Path] = None) -> DoctorContext:
    skill_copy = resolve_copy_dir(target)
    record = read_record(skill_copy, target)
    return DoctorContext(skill_copy=skill_copy, repo=resolve_repo(record), record=record, target=target)


def cmd_repair(args) -> int:
    ctx = _fresh_context(getattr(args, "target", None))
    results = run_doctor(ctx)
    plan = plan_from_results(results)
    # 旧更新器可能已安装同版本运行文件，同时仍分发了样例。这种迁移不算运行文件漂移。
    if ctx.repo and not any(item.kind == "resync-copy" for item in plan):
        if skill_module("content_manifest").has_evals(ctx.skill_copy):
            plan.insert(0, PlanItem("resync-copy", T("cli.ae.plan.retireEvals"), T("cli.ae.plan.resync")))
    print_plan(
        plan,
        forget_stale=args.forget_stale,
        stop_orphans=args.stop_orphans,
        dry_run=args.dry_run,
        replace_with_links=args.replace_with_links,
    )
    _print_unrepairable(results, plan)
    if args.dry_run:
        return 1 if any(r.level == LEVEL_FAIL for r in results) else 0
    lines, acted = execute_plan(
        plan,
        ctx,
        forget_stale=args.forget_stale,
        stop_orphans=args.stop_orphans,
        replace_with_links=args.replace_with_links,
    )
    if lines:
        print(T("cli.ae.repair.execTitle"))
        for line in lines:
            print(f"  - {line}")
    after = run_doctor(_fresh_context(getattr(args, "target", None))) if acted else results
    print(T("cli.ae.repair.afterTitle"))
    print_doctor(after)
    return 1 if any(r.level == LEVEL_FAIL for r in after) else 0


# ── 运行中的服务（卸载用；进程枚举与识别复用运行状态体检的设施） ──


def running_servers(lister: Optional[Callable[[], list]] = None, extra_copy: Optional[Path] = None) -> list:
    """正在运行的 serve.py 进程：[(pid, 命令行), ...]，与台账比对无关。

    只接受 Python 正在执行的本仓库或技能副本脚本，排除提及脚本名的其他程序。
    lister 返回 [(pid, 命令行), ...]，测试可注入；默认用 list_processes 枚举。
    extra_copy 是当前操作的技能副本（--target 时的自定义位置），从它运行的 serve.py 也算。
    """
    if lister is None:
        lister = list_processes
    return [(pid, command) for pid, command in lister() if serve_dir_argument(command, pid, extra_copy) is not None]


def running_home_servers(lister: Optional[Callable[[], list]] = None, extra_copy: Optional[Path] = None) -> list:
    """正在运行的总览首页进程：[(pid, 命令行), ...]。识别规则与 running_servers 同源（同一脚本信任清单）。"""
    if lister is None:
        lister = list_processes
    return [(pid, command) for pid, command in lister() if serve_overview_home_cmdline(command, pid, extra_copy)]


def _process_stopped(pid: int) -> bool:
    """进程是否已停止（查不到，或只剩僵尸）；无法查询时不宣称已停止。"""
    if pid <= 0:
        return True
    if _is_windows():
        ctypes, wintypes, kernel32 = _win32_process_apis()
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            # ERROR_INVALID_PARAMETER (87) 表示进程不存在；ERROR_ACCESS_DENIED (5) 表示存在但无权限
            return ctypes.get_last_error() == 87
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value != 259  # STILL_ACTIVE = 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        done = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if done.returncode != 0:
        return True
    state = done.stdout.strip().upper()
    return not state or state.startswith("Z")


def _read_process_cmdline(pid: int) -> Optional[str]:
    """读取单个 PID 的当前命令行；不可读、权限不足或进程不存在时返回 None。"""
    if pid <= 0:
        return None
    if _is_windows():
        shell = _windows_powershell()
        if not shell:
            return None
        script = (
            "$ErrorActionPreference = 'Stop'; "
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}'; "
            "if ($null -eq $p) { '' } else { $p.CommandLine }"
        )
        try:
            done = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive", "-Command", script],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0:
            return None
        cmd = done.stdout.strip()
        return cmd or None
    try:
        done = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    cmd = done.stdout.strip()
    return cmd or None


def server_identity(pid: Optional[int], command: str, extra_copy: Optional[Path] = None) -> Optional[tuple]:
    index = serve_script_index(command, pid, extra_copy)
    if index is None:
        return None
    # 首页进程没有审阅目录参数：按 overview 子命令识别，才能纳入卸载的身份核对与停止
    if serve_dir_argument(command, pid, extra_copy) is None and not serve_overview_home_cmdline(
        command, pid, extra_copy
    ):
        return None
    tokens = command_tokens(command)
    script = Path(tokens[index])
    if not script.is_absolute():
        cwd = process_cwd(pid) if pid is not None else str(Path.cwd())
        if cwd is None:
            return None
        script = Path(cwd) / script
    resolved = str(script.resolve())
    if _is_windows():
        resolved = os.path.normcase(resolved)
    return (resolved, *tokens[index + 1 :])


def same_server_process(pid: int, command: str, extra_copy: Optional[Path] = None) -> bool:
    """每次发信号前重新读命令行，拒绝已换身份或无法核实的 PID。"""
    expected = server_identity(pid, command, extra_copy)
    if expected is None or pid <= 0 or pid == os.getpid():
        return False
    current = _read_process_cmdline(pid)
    if not current:
        return False
    return server_identity(pid, current, extra_copy) == expected


def _win_signal_stop_event(pid: int) -> bool:
    _ctypes, _wintypes, kernel32 = _win32_process_apis()
    # EVENT_MODIFY_STATE = 0x0002
    handle = kernel32.OpenEventW(0x0002, False, f"Local\\ae-stop-{int(pid)}")
    if not handle:
        return False
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def _win_terminate_process(pid: int) -> bool:
    _ctypes, _wintypes, kernel32 = _win32_process_apis()
    # PROCESS_TERMINATE = 0x0001
    handle = kernel32.OpenProcess(0x0001, False, int(pid))
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def stop_servers(servers: list, wait_seconds: float = 5.0, extra_copy: Optional[Path] = None) -> list:
    """结束 serve.py 进程：先优雅停止（POSIX SIGTERM / Windows 命名停止事件），超时再核验身份后强制终止。

    extra_copy 是当前操作的技能副本（--target 时的自定义位置），身份核实同样信任它。
    返回未能确认停止的 [(pid, 命令行), ...]。
    """
    remaining, refused = [], []
    for pid, command in servers:
        if _process_stopped(pid):
            continue
        if not same_server_process(pid, command, extra_copy):
            refused.append((pid, command))
            continue
        if _is_windows():
            _win_signal_stop_event(pid)
            remaining.append((pid, command))
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                remaining.append((pid, command))
            except OSError:
                if not _process_stopped(pid):
                    refused.append((pid, command))
    deadline = time.monotonic() + wait_seconds
    while remaining and time.monotonic() < deadline:
        time.sleep(0.1)
        remaining = [(pid, command) for pid, command in remaining if not _process_stopped(pid)]
    for pid, command in remaining:  # 等了还活着：再次核实身份，才可强杀
        if not same_server_process(pid, command, extra_copy):
            refused.append((pid, command))
            continue
        if _is_windows():
            _win_terminate_process(pid)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    if remaining:
        time.sleep(0.2)
        remaining = [(pid, command) for pid, command in remaining if not _process_stopped(pid)]
    return list(dict.fromkeys(refused + remaining))


# ── 卸载 ───────────────────────────────────────────────────────


def ledger_home() -> Path:
    """审阅台账目录：与 skill/annotation-everything/scripts/ledger.py 的 home() 同一约定。"""
    env = os.environ.get("AE_HOME")
    if env:
        _reject_unc_path(env)
        return Path(env).expanduser().resolve()
    return Path.home() / ".annotation-everything"


def ledger_review_dirs(home_dir: Path) -> list:
    """purge 前严格读取所有目录证据；损坏条目不能按空台账处理。"""
    try:
        doc = json.loads((home_dir / "reviews.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise CommandError(T("cli.ae.purge.unreadable", detail=exc)) from None
    reviews = doc.get("reviews") if isinstance(doc, dict) else None
    if not isinstance(reviews, dict):
        raise CommandError(T("cli.ae.purge.badStructure"))
    dirs = []
    for entry in reviews.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("dir"), str) or not entry["dir"]:
            raise CommandError(T("cli.ae.purge.incomplete"))
        dirs.append(entry["dir"])
    return dirs


def purge_guard(home_dir: Path) -> Optional[str]:
    """--purge 的安全检查：返回拒绝原因字符串，None 表示可以删除。"""
    if not home_dir.exists():
        return None
    resolved = home_dir.resolve()
    if resolved == Path.home().resolve() or resolved == Path(resolved.root):
        return T("cli.ae.purge.homeAbnormal", path=home_dir)
    if skill_module("vault").has_artifacts(resolved):
        return T("cli.ae.purge.vault")
    try:
        review_dirs = ledger_review_dirs(home_dir)
    except CommandError as exc:
        return str(exc)
    for review_dir in review_dirs:
        try:
            entry = Path(review_dir).expanduser().resolve()
        except (OSError, ValueError):
            return T("cli.ae.purge.unresolved")
        if entry == resolved or resolved in entry.parents or entry in resolved.parents:
            return T("cli.ae.purge.insideHome", dir=review_dir)
    for child in home_dir.iterdir():
        if child.name == VIDEO_RENDERS_DIR and child.is_dir() and not child.is_symlink():
            for entry in child.iterdir():
                if not is_video_render_file(entry.name) or entry.is_symlink() or not entry.is_file():
                    return T("cli.ae.purge.foreign", name=f"{child.name}/{entry.name}")
            continue
        if not is_ledger_file(child.name) or child.is_symlink() or not child.is_file():
            return T("cli.ae.purge.foreign", name=child.name)
    return None


VIDEO_RENDERS_DIR = "video-renders"


def is_video_render_file(name: str) -> bool:
    """台账 video-renders 子目录里的已知文件：SHA-256 命名的渲染来源凭据与写入临时文件。"""
    if name.startswith(".render-") and name.endswith(".tmp"):
        return True
    if len(name) == 69 and name.endswith(".json"):
        stem = name[:-5]
        return all(ch in "0123456789abcdef" for ch in stem)
    return False


def is_ledger_file(name: str) -> bool:
    """台账目录里的已知文件：审阅台账与锁、总览首页的保留端口/运行状态/页面/日志/启动锁，
    以及写入中断时留下的临时文件（名单与技能本体 ledger.py 的首页文件常量同步维护）。"""
    return (
        name
        in (
            "reviews.json",
            ".reviews.lock",
            ".vault.lock",
            "vault-config.json",
            ".vault-daemon.json",
            ".vault-daemon.lock",
            "overview-home.json",
            ".overview-home-status.json",
            ".overview-home.html",
            "overview-home.log",
            ".overview-home-start.lock",
        )
        or (name.startswith(".reviews-") and name.endswith(".tmp"))
        or (name.startswith(".overview-home-") and name.endswith(".tmp"))
        or (name.startswith(".vault-config-") and name.endswith(".tmp"))
        or (name.startswith(".vault-daemon-") and name.endswith(".tmp"))
    )


def purge_ledger(home_dir: Path) -> None:
    """只删除已知台账文件与 video-renders 凭据目录里的已知凭据；新出现的未知目录或文件由 rmdir 拒绝，绝不递归删除。"""
    for child in home_dir.iterdir():
        if child.name == VIDEO_RENDERS_DIR and child.is_dir() and not child.is_symlink():
            for entry in child.iterdir():
                if is_video_render_file(entry.name) and entry.is_file() and not entry.is_symlink():
                    entry.unlink()
            child.rmdir()
        elif is_ledger_file(child.name) and child.is_file() and not child.is_symlink():
            child.unlink()
    home_dir.rmdir()


def remove_links(entries: list, skill_copy: Path) -> list:
    """删除安装记录列出（或扫描发现）的、指向技能副本的链接。

    只删软链接：指向别处的不动，已变成普通文件/目录或已消失的不动。
    返回 [(路径, 处理说明), ...] 供输出。
    """
    report = []
    for entry in entries:
        link = Path(entry["path"])
        if link.is_symlink():
            if _link_targets_copy(link, skill_copy):
                link.unlink()
                report.append((str(link), T("cli.ae.uninstall.linkRemoved")))
            else:
                report.append((str(link), T("cli.ae.uninstall.linkElsewhere")))
        else:
            report.append((str(link), T("cli.ae.uninstall.linkGone")))
    return report


def ensure_not_skill_source(skill_copy: Path) -> None:
    """技能副本（非软链接）与本仓库的技能本体重叠时拒绝删除。"""
    source = Path(__file__).resolve().parent / SKILL_SRC
    if not skill_copy.is_symlink() and skill_copy.exists() and paths_overlap(source, skill_copy):
        raise CommandError(T("cli.ae.uninstall.overlap", copy=skill_copy, source=source))


def remove_skill_copy(skill_copy: Path) -> str:
    """删除技能副本；返回给用户看的说明。"""
    if skill_copy.is_symlink():
        skill_copy.unlink()
        return T("cli.ae.uninstall.copySymlink", path=skill_copy)
    if skill_copy.exists():
        ensure_not_skill_source(skill_copy)
        shutil.rmtree(skill_copy)
        return T("cli.ae.uninstall.copyRemoved", path=skill_copy)
    return T("cli.ae.uninstall.copyAbsent", path=skill_copy)


def cmd_uninstall(args) -> int:
    skill_copy = resolve_copy_dir(getattr(args, "target", None))
    record = read_record(skill_copy, getattr(args, "target", None))
    # 已知链接：记录优先，缺失时回退扫描已登记的宿主目录（含悬空链接）
    links = [
        entry
        for entry in known_links(DoctorContext(skill_copy=skill_copy, repo=None, record=record))
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    ]
    ensure_not_skill_source(skill_copy)  # 动手前拦下，避免删了链接才报错
    installed = skill_copy.is_symlink() or skill_copy.exists()
    if not installed and not links:
        print(T("cli.ae.uninstall.notInstalled", path=skill_copy))
        if not args.purge:
            return 0
    if args.purge:  # 先做安全检查，再停服务、删任何东西
        problem = purge_guard(ledger_home())
        if problem:
            print(problem, file=sys.stderr)
            return 2
    try:
        servers = running_servers(extra_copy=skill_copy) + running_home_servers(extra_copy=skill_copy)
    except ProcessEnumerationError as exc:
        print(T("cli.ae.uninstall.unverified", detail=exc), file=sys.stderr)
        return 1
    if servers:
        print(T("cli.ae.uninstall.running"))
        for pid, command in servers:
            print(T("cli.ae.uninstall.runningItem", pid=pid, command=command))
        if not args.stop_servers:
            print(T("cli.ae.uninstall.refuseRunning"), file=sys.stderr)
            return 1
        stuck = stop_servers(servers, extra_copy=skill_copy)
        if stuck:
            print(T("cli.ae.uninstall.stuck", count=len(stuck)), file=sys.stderr)
            for pid, command in stuck:
                print(T("cli.ae.uninstall.runningItem", pid=pid, command=command), file=sys.stderr)
            return 1
        print(T("cli.ae.uninstall.stopped"))
    for path, action in remove_links(links, skill_copy):
        print(T("cli.ae.uninstall.linkLine", action=action, path=path))
    print(remove_skill_copy(skill_copy))
    if args.purge:
        home_dir = ledger_home()
        if home_dir.exists():
            purge_ledger(home_dir)
            print(T("cli.ae.uninstall.ledgerPurged", path=home_dir))
        else:
            print(T("cli.ae.uninstall.ledgerAbsent", path=home_dir))
    else:
        print(T("cli.ae.uninstall.ledgerKept", path=ledger_home()))
    return 0


def _vault_confirm(prompt: str, phrase: str) -> None:
    error = skill_module("vault").VaultError
    try:
        with open("/dev/tty", "r", encoding="utf-8") as terminal:
            if not terminal.isatty():
                raise error("terminal-required")
            print(prompt, file=sys.stderr, end="", flush=True)
            answer = terminal.readline()
    except (OSError, UnicodeError):
        raise error("terminal-required") from None
    if answer.removesuffix("\n") != phrase:
        raise error("cancelled")


def _vault_password(prompt_key: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(T(prompt_key))
        except (EOFError, OSError, UnicodeError, getpass.GetPassWarning):
            raise skill_module("vault").VaultError("terminal-required") from None


def _vault_new_password() -> str:
    password = _vault_password("cli.ae.vault.prompt.newPassword")
    if password != _vault_password("cli.ae.vault.prompt.repeatPassword"):
        raise skill_module("vault").VaultError("password-mismatch")
    return password


def _vault_create(box) -> None:
    vault = skill_module("vault")
    if box.status().exists:
        raise vault.VaultError("already-exists")
    for key in vault.NOTICE_KEYS:
        print(T(key), file=sys.stderr)
    print(T("vault.notice.doc", url=T("vault.notice.docUrl")), file=sys.stderr)
    _vault_confirm(T("cli.ae.vault.prompt.create"), "yes")
    box.create(_vault_new_password())
    print(T("cli.ae.vault.created"))


def _format_vault_duration(seconds) -> str:
    if isinstance(seconds, int) and seconds % 60 == 0:
        return T("cli.ae.vault.duration.minutes", count=seconds // 60)
    return T("cli.ae.vault.duration.seconds", seconds=seconds)


def _vault_list_paths(message_key: str, paths, stream=None) -> None:
    if paths:
        print(T(message_key), *(f"  {path}" for path in paths), sep="\n", file=stream or sys.stderr)


def _vault_list_interrupted(box) -> None:
    """上次移动没清理完的明文目录。记录在保险箱内，只在解锁后给审阅人看，不进机器可读输出。"""
    with contextlib.suppress(OSError, skill_module("ledger").LedgerError):
        _vault_list_paths("cli.ae.vault.interrupted", skill_module("vault_move").interrupted(box.mount), sys.stdout)


def _vault_move_in(key: str) -> None:
    moved = skill_module("vault_move").move_in(key)
    print(T("cli.ae.vault.moved.in", name=moved.name, rid=moved.review_id[:8], path=moved.directory, port=moved.port))
    if moved.originals:
        print(T("cli.ae.vault.moved.originals"))
        for path in moved.originals:
            print(f"  {path}")
    if moved.previous_port is not None:
        print(T("cli.ae.vault.moved.browser", url=f"http://127.0.0.1:{moved.previous_port}/"))
    _vault_list_paths("cli.ae.vault.moved.leftover", moved.leftovers)
    _vault_list_paths("viewer.overview.move.changed", moved.changed)


def _vault_move_out(key: str, target: str) -> None:
    vault_move = skill_module("vault_move")
    rid, name, directory = vault_move.check_move_out(key, target)
    _vault_confirm(T("cli.ae.vault.prompt.moveOut", name=name, path=directory), "yes")
    _vault_confirm(T("cli.ae.vault.prompt.moveOutAgain", rid=rid[:8]), rid[:8])
    moved = vault_move.move_out(rid, directory)
    print(T("cli.ae.vault.moved.out", name=moved.name, rid=rid[:8], path=moved.directory, port=moved.port))
    _vault_list_paths("cli.ae.vault.moved.kept", moved.leftovers)
    _vault_list_paths("viewer.overview.move.changed", moved.changed)


def cmd_vault(args) -> int:
    vault = skill_module("vault")
    vault_daemon = skill_module("vault_daemon")
    try:
        box = vault.Vault(ledger_home())
        if args.vault_command == "create":
            _vault_create(box)
        elif args.vault_command == "unlock":
            status = box.status()
            if not status.exists:
                raise vault.VaultError("absent")
            if status.unlocked:
                raise vault.VaultError("already-unlocked")
            print(T(box.unlock(_vault_password("cli.ae.vault.prompt.unlock")).message_key()))
            _vault_list_interrupted(box)
        elif args.vault_command == "lock":
            result = skill_module("vault_reviews").lock(box)
            print(T(result.message_key()))
        elif args.vault_command == "passwd":
            box.require_locked()
            old = _vault_password("cli.ae.vault.prompt.currentPassword")
            box.change_password(old, _vault_new_password())
            print(T("cli.ae.vault.passwordChanged"))
        elif args.vault_command == "destroy":
            with box.operation_lock():
                box.require_locked()
                phrase = vault.DESTROY_PHRASE
                _vault_confirm(T("cli.ae.vault.prompt.destroy", phrase=phrase), phrase)
                box.destroy()
            vault_daemon.stop(box.home)
            print(T("cli.ae.vault.destroyed"))
        elif args.vault_command == "move-in":
            _vault_move_in(args.review)
        elif args.vault_command == "move-out":
            _vault_move_out(args.review, args.to)
        elif args.vault_command == "config":
            if args.idle_timeout is not None:
                minutes = vault_daemon.parse_idle_timeout_minutes(args.idle_timeout)
                vault_daemon.set_idle_timeout_minutes(minutes, home=box.home)
                summary = vault_daemon.config_summary(box.home)
                if args.as_json:
                    print(json.dumps(summary))
                else:
                    print(
                        T(
                            "cli.ae.vault.config.saved",
                            duration=_format_vault_duration(summary["idleTimeoutSeconds"]),
                        )
                    )
            else:
                summary = vault_daemon.config_summary(box.home)
                if args.as_json:
                    print(json.dumps(summary))
                else:
                    print(
                        T(
                            "cli.ae.vault.config.current",
                            duration=_format_vault_duration(summary["idleTimeoutSeconds"]),
                        )
                    )
        else:
            status = box.status()
            payload = vault_daemon.vault_status_payload(status, box.home)
            if args.as_json:
                print(json.dumps(payload))
            else:
                print(T(status.message_key()))
                print(
                    T(
                        "cli.ae.vault.config.current",
                        duration=_format_vault_duration(payload["idleTimeoutSeconds"]),
                    )
                )
                if status.unlocked:
                    daemon = payload["daemon"]
                    if daemon["running"]:
                        print(T("cli.ae.vault.daemon.running", pid=daemon["pid"]))
                    else:
                        print(T("cli.ae.vault.daemon.stopped"))
                    _vault_list_interrupted(box)
    except KeyboardInterrupt:
        print(T("vault.err.cancelled"), file=sys.stderr)
        return 1
    except vault.VaultError as exc:
        print(exc.message(), file=sys.stderr)
        for review in exc.reviews:
            for component, code in review["reasons"].items():
                component_key = f"viewer.stop.component.{component}"
                component_label = T(component_key)
                if component_label == component_key:
                    component_label = component
                reason_key = f"viewer.stop.reason.{code}"
                reason = T(reason_key)
                if reason == reason_key:
                    reason = T("viewer.stop.reason.unknown", code=code)
                print(
                    T("vault.review.stopFailure", name=review["name"], component=component_label, reason=reason),
                    file=sys.stderr,
                )
        return 1
    return 0


def _add_help(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-h", "--help", action="help", default=argparse.SUPPRESS, help=T("cli.ae.opt.help"))


def _add_locale(parser: argparse.ArgumentParser, *, root: bool = False) -> None:
    # 子命令上的 --locale 用 SUPPRESS 默认值：没写时不覆盖写在根命令上的选择
    parser.add_argument(
        "--locale", metavar="LANG", default=None if root else argparse.SUPPRESS, help=T("cli.ae.opt.locale")
    )


def _add_target(parser: argparse.ArgumentParser) -> None:
    # 四个子命令共用同一个 --target：install 决定装哪里，其余命令定位已装好的副本
    parser.add_argument("--target", type=Path, default=None, metavar="DIR", help=T("cli.ae.opt.target"))


def build_parser() -> argparse.ArgumentParser:
    parser = localized_parser_class()(
        prog="ae.py", description=T("cli.ae.appDesc"), add_help=False, keys=ERROR_KEYS, translate=T
    )
    _add_help(parser)
    _add_locale(parser, root=True)
    sub = parser.add_subparsers(dest="command", metavar="子命令" if current_locale() == "zh-CN" else "COMMAND")
    p_install = sub.add_parser("install", add_help=False, help=T("cli.ae.cmd.install"))
    _add_help(p_install)
    _add_locale(p_install)
    _add_target(p_install)
    p_install.add_argument("--link", default="", metavar="AGENTS", help=T("cli.ae.cmd.install.link"))
    p_install.set_defaults(handler=cmd_install)
    p_upgrade = sub.add_parser("upgrade", add_help=False, help=T("cli.ae.cmd.upgrade"))
    _add_help(p_upgrade)
    _add_locale(p_upgrade)
    _add_target(p_upgrade)
    p_upgrade.add_argument("--link", default="", metavar="AGENTS", help=T("cli.ae.cmd.install.link"))
    p_upgrade.add_argument("--force", action="store_true", help=T("cli.ae.cmd.upgrade.force"))
    p_upgrade.set_defaults(handler=cmd_upgrade)
    p_doctor = sub.add_parser("doctor", add_help=False, help=T("cli.ae.cmd.doctor"))
    _add_help(p_doctor)
    _add_locale(p_doctor)
    _add_target(p_doctor)
    p_doctor.add_argument("--json", action="store_true", dest="as_json", help=T("cli.ae.cmd.doctor.json"))
    p_doctor.set_defaults(handler=cmd_doctor)
    p_repair = sub.add_parser("repair", add_help=False, help=T("cli.ae.cmd.repair"))
    _add_help(p_repair)
    _add_locale(p_repair)
    _add_target(p_repair)
    p_repair.add_argument("--dry-run", action="store_true", dest="dry_run", help=T("cli.ae.cmd.repair.dryRun"))
    p_repair.add_argument(
        "--forget-stale", action="store_true", dest="forget_stale", help=T("cli.ae.cmd.repair.forgetStale")
    )
    p_repair.add_argument(
        "--stop-orphans", action="store_true", dest="stop_orphans", help=T("cli.ae.cmd.repair.stopOrphans")
    )
    p_repair.add_argument(
        "--replace-with-links",
        action="store_true",
        dest="replace_with_links",
        help=T("cli.ae.cmd.repair.replaceCopies"),
    )
    p_repair.set_defaults(handler=cmd_repair)
    p_uninstall = sub.add_parser("uninstall", add_help=False, help=T("cli.ae.cmd.uninstall"))
    _add_help(p_uninstall)
    _add_locale(p_uninstall)
    _add_target(p_uninstall)
    p_uninstall.add_argument("--purge", action="store_true", help=T("cli.ae.cmd.uninstall.purge"))
    p_uninstall.add_argument("--stop-servers", action="store_true", help=T("cli.ae.cmd.uninstall.stopServers"))
    p_uninstall.set_defaults(handler=cmd_uninstall)
    vault_errors = {
        **ERROR_KEYS,
        "invalid-choice": "cli.ae.vault.err.unknownCommand",
        "missing-argument": "cli.ae.vault.err.missingCommand",
    }
    p_vault = sub.add_parser("vault", add_help=False, help=T("cli.ae.cmd.vault"), keys=vault_errors)
    _add_help(p_vault)
    _add_locale(p_vault)
    vault_commands = p_vault.add_subparsers(dest="vault_command", required=True)
    for name in ("create", "unlock", "lock", "passwd", "destroy"):
        command = vault_commands.add_parser(name, add_help=False, help=T(f"cli.ae.cmd.vault.{name}"))
        _add_help(command)
        _add_locale(command)
        command.set_defaults(handler=cmd_vault)
    move_errors = {**ERROR_KEYS, "missing-argument": "cli.ae.vault.err.missingMoveArgument"}
    for name in ("move-in", "move-out"):
        command = vault_commands.add_parser(name, add_help=False, help=T(f"cli.ae.cmd.vault.{name}"), keys=move_errors)
        _add_help(command)
        _add_locale(command)
        command.add_argument("review", help=T("cli.ae.cmd.vault.review"))
        if name == "move-out":
            command.add_argument("--to", required=True, metavar="DIR", help=T("cli.ae.cmd.vault.to"))
        command.set_defaults(handler=cmd_vault)
    p_status = vault_commands.add_parser("status", add_help=False, help=T("cli.ae.cmd.vault.status"))
    _add_help(p_status)
    _add_locale(p_status)
    p_status.add_argument("--json", action="store_true", dest="as_json", help=T("cli.ae.cmd.vault.json"))
    p_status.set_defaults(handler=cmd_vault)
    p_config = vault_commands.add_parser("config", add_help=False, help=T("cli.ae.cmd.vault.config"))
    _add_help(p_config)
    _add_locale(p_config)
    p_config.add_argument(
        "--idle-timeout",
        type=str,
        default=None,
        metavar="MINUTES",
        help=T("cli.ae.cmd.vault.idleTimeout"),
    )
    p_config.add_argument("--json", action="store_true", dest="as_json", help=T("cli.ae.cmd.vault.configJson"))
    p_config.set_defaults(handler=cmd_vault)
    return parser


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        module = i18n_module()
        set_locale(module.cli_locale(module.explicit_locale(argv)))
    except ImportError:
        print(
            f"找不到技能本体（{SKILL_SRC / 'scripts' / 'i18n.py'}），加载不了界面语言；"
            "请确认 ae.py 与 skill/ 目录在一起，或重新安装",
            file=sys.stderr,
        )
        return 2
    except module.LocaleError as exc:
        set_locale(module.DEFAULT_LOCALE)
        print(locale_error_message(exc), file=sys.stderr)
        return 2
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "command", None) is None:
        # 不用 required=True：缺子命令也走本地化说明，退出码与 argparse 一致（2）
        parser.print_usage(sys.stderr)
        print(T("cli.ae.err.missingCommand"), file=sys.stderr)
        return 2
    try:
        return args.handler(args)
    except Exception as exc:
        message = T("cli.ae.fail", type=type(exc).__name__, detail=exc)
        if getattr(args, "as_json", False):
            print(json.dumps({"error": message}, ensure_ascii=False))
        print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

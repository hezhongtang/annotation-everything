#!/usr/bin/env python3
"""annotation-everything 本地批注服务：只监听本机，托管对照页，批注每次增删改即落盘。

用法：
  python3 serve.py <审阅目录或审阅标识>       # 启动（用这份审阅的专属端口），自动打开浏览器，Ctrl+C 停止
  python3 serve.py <审阅目录> --port 9000 --no-open --debug   # --port 只是本次临时换端口
  python3 serve.py <审阅目录> --claim-port 8800              # 把专属端口改成 8800 再启动
  python3 serve.py <审阅目录> --on-handoff "命令 参数"   # 可选：用户点「交给 Agent」时运行这条命令
  python3 serve.py status <审阅目录>          # 查看服务是否在跑、实际端口、拒绝/错误计数（给 Claude 排障用）
  python3 serve.py stop <审阅目录或标识> [--timeout 秒]  # 停止整份审阅；--status 只查询持久状态
  python3 serve.py list [--under 目录] [--json]   # 审阅台账：本机有哪些审阅、端口、状态、待接收的提交、有没有代理在等
  python3 serve.py forget <标识前缀>            # 从台账移除一份审阅，释放它的专属端口（不动审阅目录）
  python3 serve.py prune --stale [--list] [--under 目录 | --all]  # 批量预览或清理失效台账条目
  python3 serve.py overview [--under 目录]     # 无审阅目录的总览首页：独立地址（台账保留端口），列出并代操作本机审阅
  python3 serve.py check                      # 自检：回环绑定、伪造 Host/Origin 被拒、落盘与重启恢复

安全做法：
- 只绑 127.0.0.1；不发任何 CORS 头；不联网、无遥测；
- 每个请求校验 Host 必须是 127.0.0.1:端口 或 localhost:端口（防 DNS 重绑定）；
- 写操作要求 Origin 与本服务同源（缺 Origin 也拒绝）且 Content-Type 为 application/json，
  拒绝 Sec-Fetch-Site 为 cross-site / same-site 的请求；
- 页面 CSP 只放行页面自身那段脚本（按 sha256），注入的脚本和内联事件不会执行；
- 只提供 index.html 与 /api/*，其他路径一律 404；
- 日志里来自请求的字段（路径、Host、Origin）只保留安全字符并截断；`status` 只汇总计数，不回显请求内容。

「交给 Agent」：页面 POST /api/handoff 记一次提交（handoff.json）。代理用 notes.py wait 等待或轮询该文件；
可选的 --on-handoff 钩子在每次新提交（AE_EVENT=handoff）和请求复核（AE_EVENT=review）时运行一条命令（不经 shell），
提交内容以 JSON 从标准输入传入（含 stage / target / allowSubagents / fullCheck / userMessage），另有环境变量 AE_EVENT / AE_REVIEW_DIR /
AE_HANDOFF_SEQ / AE_URL；运行中又来的事件排队依次补跑；命令输出丢弃，退出码记入 server.log。

专属端口：每份审阅第一次启动时在审阅台账（~/.annotation-everything/，AE_HOME 可改）里分到一个端口，此后一直用它，
停了也不让给别的审阅——浏览器暂存按地址（127.0.0.1:端口）隔离，地址不变，旧标签页和暂存才接得上。
本目录的服务已在跑就直接复用；专属端口被别的程序占用（或传了 --port）时本次临时顺延（跳过别人的专属端口，最多 20 个）
并警告，实际端口写进审阅目录的 .annotation-server.json。

语言：`--locale auto|zh-CN|en`（写在子命令前后都认）优先于环境变量 AE_LOCALE，再优先于审阅里的 locale；
三者都没有则中文，只有 auto 才读 LC_ALL / LC_MESSAGES / LANG。拒绝与错误的原因代码、HTTP 状态和退出码
不随语言变，只换给人看的说明；来源路径、命令与系统原始错误保持原文。
"""

from __future__ import annotations

import argparse
import contextlib
import html
import http.client
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analysis_store  # noqa: E402
import fsutil  # noqa: E402
import i18n  # noqa: E402
import ledger  # noqa: E402
import notes_store as store  # noqa: E402
import review_overview  # noqa: E402
import review_save  # noqa: E402
import review_stop  # noqa: E402
import vault  # noqa: E402
import vault_reviews  # noqa: E402
import video_review  # noqa: E402
import video_source  # noqa: E402
import wakeup  # noqa: E402
import listener  # noqa: E402

APP = "annotation-everything"
VERSION = "0.12.1"
# 服务支持的功能；页面据此判断背后的服务是不是旧版（旧服务会静默丢掉框选、重新标注等新字段）
FEATURES = [
    "notes",
    "handoff",
    "marks",
    "batches",
    "stages",
    "always",
    "full-check",
    "agent-delivery",
    "stop-service",
    "stop-review",
    "stop-review-status",
    "stop-save-protection",
    "resume-review",
    "receiver-binding",
    "overview",
    "overview-stop",
    "overview-prune",
    "overview-vault",
    "analysis",
    "finalize-all",
    "docx",
    "pptx",
    "video",
    "selective-handoff",
    "inline-handoff",  # 文档批注栏追加保留原批次要求，重试按提交标识回执
    "video-handoff-snapshot",
    "video-source",
    "video-receipt",
    "video-compare",
    "video-relocate",
    "video-relocate-revision",
    "video-decisions",
    "video-evidence-revision",
    "video-feedback-revision",
    "video-decode-feedback",
    "video-release-repair",
]

# Read one byte without buffering the hook's JSON input. EOF before registration exits
# without running the hook. POSIX exec preserves the registered PID and stdin; Windows
# CRT execvp spawns asynchronously, so the wrapper waits on the child synchronously instead.
_HOOK_EXEC = """
import os
import signal
import subprocess
import sys
if os.read(0, 1) == b"1":
    if os.name == "nt":
        child = subprocess.Popen(sys.argv[1:], stdin=0, stdout=1, stderr=2)
        try:
            def _stop(*_a):
                child.terminate()
            for _name in ("SIGTERM", "SIGBREAK", "SIGINT"):
                _sig = getattr(signal, _name, None)
                if _sig is not None:
                    signal.signal(_sig, _stop)
            raise SystemExit(child.wait())
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
    os.execvp(sys.argv[1], sys.argv[1:])
"""

# 界面语言只有进程级一个来源（见 i18n.set_locale）：main() 与 serve() 按共同契约解析后
# 设置一次，服务与台账等各模块共同遵循；未设置前保持中文（旧调用行为不变）

# 本入口的 CLI 消息 key 表：argparse 报错类别与语言选择问题 → 消息 key
ERROR_KEYS = {
    i18n.CLI_ERROR_INVALID_CHOICE: "serve.err.unknownChoice",
    i18n.CLI_ERROR_MISSING_VALUE: "serve.err.missingValue",
    i18n.CLI_ERROR_UNKNOWN_ARGUMENT: "serve.err.unknownArgument",
    i18n.CLI_ERROR_MISSING_ARGUMENT: "serve.err.missingArgument",
    i18n.CLI_ERROR_GENERIC: "serve.err.generic",
    i18n.CLI_ERROR_EMPTY_LOCALE: "serve.err.emptyLocale",
    i18n.CLI_ERROR_INVALID_LOCALE: "serve.err.invalidLocale",
}


def T(key: str, **params: object) -> str:
    """按当前语言取一条消息；缺译时回退另一种语言（见 locales/README.md 的契约）。"""
    return i18n.T(key, **params)


def set_locale(locale: str) -> None:
    """薄转发：定进程级界面语言。台账等模块的错误因此也用同一种语言，不会中英混排。"""
    i18n.set_locale(locale)


def stored_locale(review_dir) -> object:
    """审阅里保存的语言选择（review.json 的 locale）；读不到返回 None。"""
    if review_dir is None:
        return None
    try:
        manifest = json.loads((Path(review_dir) / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = manifest.get("locale") if isinstance(manifest, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def cli_locale(explicit: object, review_dir=None) -> str:
    """按共同契约解析命令行语言：--locale > AE_LOCALE > 审阅 locale > 默认中文。"""
    return i18n.cli_locale(explicit, stored=stored_locale(review_dir))


class StaleServer(Exception):
    """本目录已有旧版本的服务在跑：复用它会让新页面的改动被静默丢掉。"""


DEFAULT_PORT = 8765
PORT_TRIES = 20
STATUS_FILE = ledger.STATUS_FILE  # 运行状态文件名只在台账模块定义一次；这里是给既有调用方的名字
LOG_FILE = "server.log"
MANIFEST = "review.json"
MAX_BODY = 2 * 1024 * 1024
MAX_RANGE_DIGITS = 20  # 足以表示 64 位文件偏移量
HOST = "127.0.0.1"
MOVE_ROLLBACK_WAIT = 30.0  # 总览首页退出时，等进行中的移动回滚的上限（秒）
VAULT_UNLOCK_BACKOFF_BASE = 1.0
VAULT_UNLOCK_BACKOFF_CAP = 30.0
NOTE_PATH = re.compile(r"^/api/notes/([A-Za-z0-9_-]{1,64})$")
NOTE_VIDEO_RELOCATE_PATH = re.compile(r"^/api/notes/([A-Za-z0-9_-]{1,64})/video-relocate$")
NOTE_VIDEO_DECISION_PATH = re.compile(r"^/api/notes/([A-Za-z0-9_-]{1,64})/video-decision$")
VIDEO_MEDIA_PATH = re.compile(r"^/api/video/([0-9a-f]{16})/versions/(V[1-9][0-9]*)/media$")
VIDEO_VERSION_PATH = re.compile(r"^/api/video/versions/(V[1-9][0-9]*)$")
SAFE_CHARS = re.compile(r"[^A-Za-z0-9._:/?=&%+@-]")
# 总览首页宿主：页面、运行状态、日志与启动锁都在台账目录，不写进任何审阅目录（文件名只在 ledger 定义一次）
HOST_KIND_OVERVIEW = ledger.HOST_KIND_OVERVIEW  # /api/health 的宿主种类；审阅宿主不带宿主种类字段（行为不变）
VAULT_PORT_OWNER = "vault"
OVERVIEW_PAGE_FILE = ledger.OVERVIEW_PAGE_FILE  # 仅总览视图的首页页面（由 build_overview_home 生成）
OVERVIEW_LOG_FILE = ledger.OVERVIEW_LOG_FILE  # 首页服务日志
OVERVIEW_STATUS_FILE = ledger.OVERVIEW_STATUS_FILE  # 首页运行状态（pid/端口/宿主标识），退出时删除
OVERVIEW_START_LOCK_FILE = ledger.OVERVIEW_START_LOCK_FILE  # 并发首次启动的串行化锁（台账目录）


_PRIVATE_META = '<meta name="ae-private" content="1">'
_VAULT_VIEWER = '<meta name="ae-vault-viewer" content="1">'
_HEAD_TAG = re.compile(r"<head\b[^>]*>", re.I)
_TITLE_TAG = re.compile(r"<title>(.*?)</title>", re.I | re.S)


def private_page(html_text: str, locale: str) -> str:
    """确保隐私审阅的对照页带隐私标记且标题不泄露真实审阅名。"""
    # 旧版页面脚本不会识别隐私标记，仍会写入浏览器存储并允许 file:// 查看。
    if _VAULT_VIEWER not in html_text[:4096].split("<title>", 1)[0]:
        raise vault.VaultError("private-rebuild-required")
    if _PRIVATE_META not in html_text:
        generator = '<meta name="generator" content="annotation-everything">'
        if generator in html_text:
            html_text = html_text.replace(generator, generator + "\n" + _PRIVATE_META, 1)
        elif _HEAD_TAG.search(html_text):
            html_text = _HEAD_TAG.sub(lambda m: m.group(0) + "\n" + _PRIVATE_META, html_text, count=1)
        else:
            html_text = _PRIVATE_META + "\n" + html_text
    allowed = {i18n.Translator(lang)("viewer.private.title") for lang in i18n.SUPPORTED}
    expected = html.escape(i18n.Translator(locale)("viewer.private.title"))
    matched = _TITLE_TAG.search(html_text)
    if matched and html.unescape(matched.group(1)).strip() not in allowed:
        html_text = _TITLE_TAG.sub(lambda _: f"<title>{expected}</title>", html_text, count=1)
    return html_text


def public_page(html_text: str, title: str) -> str:
    """移出保险箱后还原对照页：去掉隐私标记，标题换回审阅自己的标题。"""
    html_text = html_text.replace("\n" + _PRIVATE_META, "").replace(_PRIVATE_META, "")
    return _TITLE_TAG.sub(lambda _: f"<title>{html.escape(title)}</title>", html_text, count=1)


def csp_for(html_text: str) -> str:
    """只放行页面里的内联脚本（按内容 sha256），其余脚本、内联事件一律不执行。"""
    hashes = fsutil.script_hashes(html_text)
    return (
        f"default-src 'none'; script-src {hashes or chr(39) + 'none' + chr(39)}; style-src 'unsafe-inline'; "
        "img-src data: blob:; font-src data:; media-src 'self' data: blob:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'"
    )


def clean(value: Any, limit: int = 60) -> str:
    """把来自请求的字段变成安全的日志片段：只留常见 URL 字符，其余换成 ?，并截断。"""
    if value is None:
        return "-"
    s = SAFE_CHARS.sub("?", str(value))
    return s if len(s) <= limit else s[:limit] + "…"


class Reject(Exception):
    """拒绝请求。code 是固定的原因代码，msg 是给页面看的说明（不含请求内容）。"""

    def __init__(self, status: int, code: str, msg: str, *, params: dict[str, Any] | None = None):
        super().__init__(msg)
        self.status, self.code, self.msg = status, code, msg
        self.params = params


def _vault_unlock_backoff_base() -> float:
    """真实后端固定使用默认退避基数；仅在显式 fake 测试后端下允许覆盖基数。"""
    if os.environ.get("AE_VAULT_BACKEND") == "fake" and os.environ.get("AE_HOME"):
        raw = os.environ.get("AE_VAULT_UNLOCK_BACKOFF_BASE")
        if raw:
            try:
                value = float(raw)
                if value > 0:
                    return value
            except ValueError:
                pass
    return VAULT_UNLOCK_BACKOFF_BASE


class _VaultUnlockThrottle:
    """连续解锁失败的指数退避限流（仅驻留内存，不落盘，不记录口令）。"""

    def __init__(
        self, *, base: float | None = None, cap: float = VAULT_UNLOCK_BACKOFF_CAP, clock: Any = time.monotonic
    ):
        self._base = _vault_unlock_backoff_base() if base is None else base
        self._cap = max(self._base, cap)
        self._clock = clock
        self._failures = 0
        self._blocked_until = 0.0

    def remaining(self) -> float:
        return max(0.0, self._blocked_until - self._clock())

    def record_failure(self) -> float:
        self._failures += 1
        delay = min(self._cap, self._base * (2 ** (self._failures - 1)))
        self._blocked_until = self._clock() + delay
        return delay

    def reset(self) -> None:
        self._failures = 0
        self._blocked_until = 0.0


class _MoveOutConfirmations:
    """移出保险箱的两步确认：第一步发放凭据，第二步凭它执行。凭据绑定审阅和目标目录，用一次即作废。"""

    LIFETIME = 300.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, Path, float]] = {}

    def issue(self, rid: str, target: Path) -> str:
        now, token = time.monotonic(), secrets.token_urlsafe(24)
        with self._lock:
            self._pending = {key: item for key, item in self._pending.items() if item[2] > now}
            self._pending[token] = (rid, target, now + self.LIFETIME)
        return token

    def redeem(self, token: str, rid: str, target: Path) -> bool:
        with self._lock:
            item = self._pending.pop(token, None)
        return item is not None and item[:2] == (rid, target) and item[2] > time.monotonic()


class _MoveGate:
    """总览首页正在执行的移动。退出时先让它停下并回滚，再结束进程，免得留下半份明文。"""

    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._changed = threading.Condition()
        self._running = 0

    @contextlib.contextmanager
    def running(self) -> Iterator[threading.Event]:
        with self._changed:
            if self._cancel.is_set():
                raise vault.VaultError("cancelled")
            self._running += 1
        try:
            yield self._cancel
        finally:
            with self._changed:
                self._running -= 1
                self._changed.notify_all()

    def close(self, timeout: float) -> bool:
        self._cancel.set()
        with self._changed:
            return self._changed.wait_for(lambda: not self._running, timeout)


class _RequestReads:
    """一次请求里每个审阅文件只读一次：接收方绑定、批次记录、批注、技能目录。

    读失败也记住结果，同一请求里再要就按当时的异常重放，让公开状态、身份信息和批次摘要各自
    按自己原有的降级结果处理——复用读取结果不改变任何响应。
    """

    def __init__(self, server: "ReviewServer"):
        self.server = server
        self._done: dict[str, Any] = {}

    def _once(self, name: str, read: Any) -> Any:
        """读一次并记住；失败时返回当时的异常（不抛），交给消费方按原有降级结果处理。"""
        if name not in self._done:
            try:
                self._done[name] = read()
            except Exception as exc:  # 记住失败：同一请求里重放同一异常
                self._done[name] = exc
        return self._done[name]

    def _read_notes(self) -> dict[str, Any]:
        return store.load(self.server.review_dir)

    def binding(self) -> Any:
        """接收方绑定；manifest 取服务已有的缓存（按 mtime 判断，命中不开文件）。"""
        return self._once(
            "binding", lambda: wakeup.load_binding(self.server.review_dir, manifest=self.server.manifest())
        )

    def handoff(self) -> Any:
        """批次记录。"""
        return self._once("handoff", lambda: store.handoff_load(self.server.review_dir))

    def notes_doc(self) -> dict[str, Any]:
        """批注文档；读失败就抛（与 store.load 自己读时一样）。"""
        got = self._once("notes", self._read_notes)
        if isinstance(got, Exception):
            raise got
        return got

    def notes_list(self) -> Any:
        """批注列表；读失败时返回当时的异常（消费方按同一降级结果处理）。"""
        got = self._once("notes", self._read_notes)
        return got["notes"] if isinstance(got, dict) else got

    def skills(self) -> dict[str, Any]:
        """技能目录。"""
        return self._once("skills", lambda: store.skills_doc(self.server.review_dir))

    def waiting(self) -> Any:
        """这个绑定的监听状态（wakeup.waiting_state：监听锁与等待标记）；还没到读它那一步时返回 None。

        None 的语义是「这次快照还没读等待标记」：没有绑定（或读取失败）、有批次在处理中、
        codex-desktop 都先返回 None。receiver_status 只在未确认的等待型认领上把 None 当成
        「还没读」并自己读一次；已确认的处理中、未配置和桌面事件不会把 None 当成没在等待。
        """

        def read():
            binding, handoff = self.binding(), self.handoff()
            if isinstance(binding, Exception) or isinstance(handoff, Exception) or not binding:
                return None
            if any(b.get("status") in ("claimed", "reviewing") for b in handoff.get("items") or []):
                return None
            if binding.get("adapter") == "codex-desktop":
                return None
            return wakeup.waiting_state(self.server.review_dir, binding)

        return self._once("waiting", read)


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        review_dir: Path | None,
        port: int,
        debug: bool = False,
        log_to_file: bool = True,
        on_handoff: list[str] | None = None,
        hook_cwd: str | None = None,
        locale: str | None = None,
        *,
        home_id: str | None = None,
        overview_under: Path | None = None,
    ):
        self.home_id = home_id  # 非 None：总览首页宿主（无审阅目录）；None：审阅宿主，行为与从前一致
        self.overview_under = Path(overview_under).expanduser().resolve() if overview_under else None
        self.review_dir = review_dir
        self.is_private = (
            review_dir is not None and home_id is None and vault_reviews.review_root(review_dir) is not None
        )
        self.debug = debug
        if home_id is not None:
            # 首页宿主没有审阅：不读接收方绑定、不建保存保护登记；钩子参数只随配置记录，由 #159 的代启动继承。
            self.agent_binding = None
            self.on_handoff = list(on_handoff) if on_handoff else None
        else:
            # Capture identity and route from one atomic metadata read without changing an untouched review.
            self.agent_binding = wakeup.load_binding(review_dir)
            self.on_handoff = wakeup.hook_command(review_dir, on_handoff, binding=self.agent_binding)
        self.hook_cwd = hook_cwd or os.getcwd()
        # 诊断说明用的语言；None 时保持中文（旧调用行为不变）
        self.locale = locale or i18n.DEFAULT_LOCALE
        self._hook_lock = threading.Lock()
        self._hook_running = False
        self._hook_queue: list[dict[str, Any]] = []  # 钩子运行中又来的事件：按到达顺序排队，同一批同一事件只留最新
        self._writes = threading.Condition()
        self._active_writes = 0
        self.browser_saves = None if home_id is not None else review_save.BrowserSaves(review_dir)
        self._close_lock = threading.Lock()
        self.closing = False
        self.stop_id: str | None = None
        self.shutdown_complete: threading.Event | None = None
        self._stop_replies = threading.Condition()
        self._stop_reply_count = 0
        self.log_to_file = log_to_file
        self._log_lock = threading.Lock()
        self._vault_unlock_lock = threading.Lock()
        self._vault_throttle = _VaultUnlockThrottle()
        self._move_out_confirmations = _MoveOutConfirmations()
        self._moves = _MoveGate()
        self._cache: dict[str, tuple[tuple[int, int, int], Any]] = {}
        super().__init__((HOST, port), Handler)
        self.port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}

    def log(self, level: str, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{level}] {msg}"
        with self._log_lock:
            print(line, file=sys.stderr, flush=True)
            if self.log_to_file:
                # 首页宿主的日志在台账目录；审阅宿主的照旧在审阅目录
                target = (
                    (ledger.home() / OVERVIEW_LOG_FILE) if self.home_id is not None else (self.review_dir / LOG_FILE)
                )
                try:
                    store.append_private(target, line)
                except OSError:
                    pass

    def _cached(self, name: str, build: Any) -> Any:
        f = (ledger.home() / OVERVIEW_PAGE_FILE) if self.home_id is not None else (self.review_dir / name)
        try:
            st = f.stat()
        except OSError:
            return build(None)
        stamp = (st.st_mtime_ns, st.st_ino, st.st_size)
        hit = self._cache.get(name)
        if hit and hit[0] == stamp:
            return hit[1]
        val = build(f)
        self._cache[name] = (stamp, val)
        return val

    def run_hook(self, item: dict[str, Any], merged: bool, event: str = "handoff") -> None:
        """「交给 Agent」钩子：后台运行用户配置的命令，提交内容经标准输入传 JSON，不经 shell。

        只在新的提交时触发（合并进还没被接收的提交不再触发）；同一时间只跑一个，运行中又来新提交就等它结束后补跑一次。
        """
        if not self.on_handoff or (merged and not self.agent_binding):
            return
        if not self._hook_binding_ok():
            return
        url = f"http://127.0.0.1:{self.port}/"
        user_message = store.handoff_user_message(item)
        message = store.full_check_message(user_message) if item.get("fullCheck") is True else user_message
        payload = {
            "event": event,
            "app": APP,
            "reviewId": self.review_id(),
            "reviewDir": str(self.review_dir),
            "bindingId": (self.agent_binding or {}).get("bindingId"),
            "url": url,
            "seq": item.get("seq"),
            "message": message,
            "userMessage": user_message,
            "stage": "review" if event == "review" else "draft",
            "target": item.get("target", "final"),
            "allowSubagents": bool(item.get("allowSubagents")),
            "fullCheck": bool(item.get("fullCheck")),
            "reviewMessage": item.get("reviewMessage", ""),
            "openCount": item.get("openCount"),
            "pages": item.get("pages"),
            "notesFile": str(self.review_dir / store.NOTES_FILE),
            "handoffFile": str(self.review_dir / store.HANDOFF_FILE),
            "notesCli": str(Path(__file__).resolve().with_name("notes.py")),
        }
        self._enqueue_hook(payload, event, item.get("seq"))

    def run_analysis_hook(self, round_no: int) -> None:
        """分析轮次入队：与改稿批次同一个 hook 命令，事件类型为 analysis（轮次号放在 seq 位置）。

        等待命令要显式声明 --events analysis 才领得到，旧版等待进程不受影响。"""
        if not self.on_handoff or not self.agent_binding:
            return
        if not self._hook_binding_ok():
            return
        payload = {
            "event": "analysis",
            "app": APP,
            "reviewId": self.review_id(),
            "reviewDir": str(self.review_dir),
            "bindingId": (self.agent_binding or {}).get("bindingId"),
            "url": f"http://127.0.0.1:{self.port}/",
            "seq": round_no,
            "notesFile": str(self.review_dir / store.NOTES_FILE),
            "notesCli": str(Path(__file__).resolve().with_name("notes.py")),
        }
        self._enqueue_hook(payload, "analysis", round_no)

    def _hook_binding_ok(self) -> bool:
        """钩子触发前核对接收方还是触发时那一个（中途换绑就不再投递）。"""
        try:
            current = wakeup.load_binding(self.review_dir)
        except (OSError, ValueError, KeyError):
            self.log("error", "code=receiver-invalid")
            return False
        if (current or {}).get("bindingId") != (self.agent_binding or {}).get("bindingId"):
            self.log("error", "code=receiver-restart")
            return False
        return True

    def _enqueue_hook(self, payload: dict[str, Any], event: str, seq: int | None) -> None:
        env = {
            **os.environ,
            "AE_EVENT": event,
            "AE_REVIEW_DIR": str(self.review_dir),
            "AE_HANDOFF_SEQ": str(seq),
            "AE_URL": payload["url"],
        }
        job = {"payload": payload, "env": env, "seq": seq, "event": event}
        with self._hook_lock:
            if not review_stop.accepts_work(self.review_dir):
                return
            if self._hook_running:
                self._hook_queue = [
                    j for j in self._hook_queue if (j["event"], j["seq"]) != (job["event"], job["seq"])
                ] + [job]
                return
            self._hook_running = True
        threading.Thread(target=self._hook_worker, args=(job,), daemon=True).start()

    def recover_deliveries(self) -> None:
        """Recover pending submissions once at startup; no periodic agent polling."""
        if self.agent_binding:
            for item in store.handoff_load(self.review_dir)["items"]:
                if item.get("status") in ("pending", "review"):
                    self.run_hook(item, False, "review" if item["status"] == "review" else "handoff")
            for round_ in analysis_store.queue(self.review_dir):
                self.run_analysis_hook(round_["seq"])

    def _hook_worker(self, job: dict[str, Any]) -> None:
        while job is not None:
            if not review_stop.accepts_work(self.review_dir):
                self.log("info", f"hook seq={job['seq']} skipped=review-stopped")
            else:
                proc = None
                try:
                    payload = b"1" + json.dumps(job["payload"], ensure_ascii=False).encode("utf-8")
                    command = [sys.executable, "-I", "-S", "-c", _HOOK_EXEC, *self.on_handoff]
                    proc = subprocess.Popen(
                        command,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        cwd=self.hook_cwd,
                        env=job["env"],
                        start_new_session=True,
                    )
                    try:
                        review_stop.hook_started(self.review_dir, proc.pid, job["seq"], job["event"])
                        try:
                            proc.communicate(payload)
                        finally:
                            try:
                                review_stop.hook_finished(self.review_dir, proc.pid)
                            except (OSError, ValueError) as e:
                                self.log("error", f"code=hook-tracking-failed seq={job['seq']} {type(e).__name__}: {e}")
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                            try:
                                proc.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                proc.kill()
                                proc.wait()
                    if proc.returncode == 0:
                        self.log("info", f"hook seq={job['seq']} exit=0")
                    else:
                        self.log("error", f"code=hook-failed seq={job['seq']} exit={proc.returncode}")
                except (OSError, ValueError) as e:
                    self.log("error", f"code=hook-failed seq={job['seq']} {type(e).__name__}: {e}")
            with self._hook_lock:
                job = self._hook_queue.pop(0) if self._hook_queue else None
                if job is None:
                    self._hook_running = False

    def wait_for_hooks(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._hook_lock:
                if not self._hook_running and not self._hook_queue:
                    return True
            left = review_stop.remaining(deadline)
            if not left:
                return False
            time.sleep(min(0.02, left))

    @contextlib.contextmanager
    def write_request(self, *, origin=None, page_id=None, token=None):
        # Admission and draining share this condition. The persisted gate also applies to CLI work.
        with self._writes:
            if not review_stop.accepts_work(self.review_dir) and not self.browser_saves.allows_write(
                origin, page_id, token
            ):
                raise Reject(409, "review-stopped", i18n.Translator(self.locale)("serve.err.reviewStopped"))
            self._active_writes += 1
        try:
            yield
        finally:
            with self._writes:
                self._active_writes -= 1
                self._writes.notify_all()

    def wait_for_writes(self, timeout: float) -> bool:
        with self._writes:
            return self._writes.wait_for(lambda: self._active_writes == 0, timeout)

    def browser_save_protocol_available(self) -> bool:
        # Older generated pages run their own save preflight for a local stop.
        # An external caller cannot use that browser's preflight.
        index = self.index()
        return not (
            index
            and b'const APP="annotation-everything", FILE=' in index[0]
            and b'"/api/server/save-protection"' not in index[0]
        )

    def commit_stop(self, stop_id: str) -> bool:
        with self._close_lock:
            if self.closing:
                return False
            self.stop_id = stop_id
            return True

    def begin_close(self) -> str | None:
        with self._close_lock:
            self.closing = True
            return self.stop_id

    @contextlib.contextmanager
    def stop_reply(self):
        with self._stop_replies:
            self._stop_reply_count += 1
        try:
            yield
        finally:
            with self._stop_replies:
                self._stop_reply_count -= 1
                self._stop_replies.notify_all()

    def wait_for_stop_replies(self) -> None:
        # The listener is closed. Give already accepted requests time to send the final state.
        with self._stop_replies:
            self._stop_replies.wait_for(lambda: self._stop_reply_count == 0, timeout=1.0)

    def manifest(self) -> dict[str, Any]:
        if self.home_id is not None:
            return {}  # 首页宿主没有审阅清单；页面与路由都不注入审阅标识

        def read(f: Path | None) -> dict[str, Any]:
            try:
                m = json.loads(f.read_text(encoding="utf-8")) if f else {}
                return m if isinstance(m, dict) else {}
            except (OSError, ValueError):
                return {}

        return self._cached(MANIFEST, read)

    def review_id(self) -> str | None:
        return self.manifest().get("reviewId")

    def review_name(self) -> str:
        return ledger.review_name(self.manifest())

    def index(self) -> tuple[bytes, str] | None:
        def read(f: Path | None) -> tuple[bytes, str] | None:
            if f is None:
                return None
            raw = f.read_bytes()
            text = raw.decode("utf-8", errors="replace")
            if self.is_private:
                try:
                    text = private_page(text, self.locale)
                except vault.VaultError:
                    return None
                raw = text.encode("utf-8")
            return raw, csp_for(text)

        return self._cached("index.html", read)


class Handler(BaseHTTPRequestHandler):
    server: ReviewServer
    server_version = f"{APP}/{VERSION}"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 15  # 慢速或不发完请求体的连接 15 秒后断开
    _reads: "_RequestReads | None" = None

    # ---------- 通用 ----------
    def _log_path(self) -> str:
        raw = self.path or ""
        path_only = raw.split("?", 1)[0]
        if path_only.startswith("/api/vault/") or self.server.home_id is not None:
            return clean(path_only)
        return clean(raw)

    def log_message(self, fmt: str, *args: Any) -> None:  # 默认访问日志
        if self.server.debug:
            self.server.log("debug", f"{self.command} {self._log_path()} {clean(args[1] if len(args) > 1 else '')}")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: Any, *, extra: dict[str, str] | None = None) -> None:
        if (
            self.server.review_dir is not None
            and isinstance(obj, dict)
            and obj.keys() & {"note", "notes", "doc", "handoff", "latest"}
        ):
            video = self.server.manifest().get("video")
            if isinstance(video, dict):
                handoff = self._request_reads().handoff()
                obj = video_review.public_review_response(
                    obj, video, handoff if isinstance(handoff, dict) else {}, self.server.locale
                )
        self._send(
            code,
            json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            extra=extra,
        )

    def _reject(self, e: Reject) -> None:
        self.server.log(
            "reject",
            f"code={e.code} status={e.status} method={clean(self.command, 12)} "
            f"path={self._log_path()} host={clean(self.headers.get('Host'))} "
            f"origin={clean(self.headers.get('Origin'))} site={clean(self.headers.get('Sec-Fetch-Site'), 20)}",
        )
        self.close_connection = True
        self._json(
            e.status,
            {"error": e.msg, "code": e.code, "app": APP, **({"params": e.params} if e.params is not None else {})},
        )

    def _t(self, key: str, **params: object) -> str:
        """拒绝说明用的消息：按服务启动时定的语言取，原因代码与状态不走这里。"""
        return i18n.Translator(self.server.locale)(key, **params)

    def _check_host(self) -> None:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.server.allowed_hosts:
            raise Reject(421, "bad-host", self._t("serve.err.badHost"))

    def _check_api_origin(self, mutating: bool) -> None:
        site = self.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            raise Reject(403, "cross-site", self._t("serve.err.crossSite"))
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() not in self.server.allowed_origins:
            raise Reject(403, "bad-origin", self._t("serve.err.badOrigin"))
        if mutating and origin is None:
            raise Reject(403, "no-origin", self._t("serve.err.noOrigin"))

    def _check_json_content_type(self) -> None:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise Reject(415, "bad-content-type", self._t("serve.err.badContentType"))

    def _body(self) -> Any:
        self._check_json_content_type()
        if self.headers.get("Transfer-Encoding"):
            raise Reject(411, "chunked", self._t("serve.err.chunked"))
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as e:
            raise Reject(400, "bad-length", self._t("serve.err.badLength")) from e
        if length < 0:
            raise Reject(400, "bad-length", self._t("serve.err.badLength"))
        if length > MAX_BODY:
            raise Reject(413, "too-large", self._t("serve.err.tooLarge"))
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw.decode("utf-8") or "null")
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise Reject(400, "bad-json", self._t("serve.err.badJson")) from e

    def _dispatch(self) -> None:
        self._reads = None  # 长连接复用同一个 handler：每个请求重新读一次审阅文件
        try:
            self._check_host()
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/"):
                mutating = self.command not in ("GET", "HEAD")
                self._check_api_origin(mutating=mutating)
                if mutating and self.server.home_id is None and "X-AE-Host" in self.headers:
                    raise Reject(409, "host-mismatch", self._t("serve.err.hostMismatch"))
                if self.server.home_id is not None:
                    # 首页宿主没有审阅写路径：不进保存保护写门闩，审阅专属路由在 _api_home 里显式拒绝。
                    self._api(path)
                    return
                # Overview actions address the review named in their body. Archiving changes
                # an atomic metadata marker and is also available for already stopped reviews.
                if mutating and path not in (
                    "/api/server/stop",
                    "/api/server/resume",
                    "/api/server/save-protection",
                    "/api/overview/start",
                    "/api/overview/archive",
                    "/api/overview/stop",
                ):
                    save = path in ("/api/notes", "/api/notes/import") or NOTE_PATH.fullmatch(path)
                    token = self.headers.get("X-AE-Save-Token") if save else None
                    if token is not None:
                        self._check_json_content_type()
                    with self.server.write_request(
                        origin=(self.headers.get("Origin") or "").lower(),
                        page_id=self.headers.get("X-AE-Page") if save else None,
                        token=token,
                    ):
                        self._api(path)
                else:
                    self._api(path)
            elif self.command in ("GET", "HEAD") and path in ("/", "/index.html"):
                self._index()
            elif self.command in ("GET", "HEAD") and path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                raise Reject(404, "not-found", self._t("serve.err.notFound"))
        except Reject as e:
            self._reject(e)
        except store.VideoCommitError as e:
            self._json(
                409,
                {"app": APP, "code": e.code, "error": e.detail(self._t), "params": {"confirmation": e.confirmation}},
            )
        except (store.NoteError, UnicodeEncodeError) as e:  # 由请求内容引起的错误一律 4xx，页面不会反复重试
            detail: dict[str, Any] = {
                "error": str(e) if isinstance(e, store.NoteError) else self._t("serve.err.badCharacters"),
                "code": "bad-note",
                "app": APP,
            }
            if isinstance(e, store.HandoffError):
                detail["code"] = e.code
                detail["error"] = self._handoff_error_text(e)
                if e.params:
                    detail["params"] = e.params
            elif isinstance(e, store.TextLimitError):
                params = {"field": e.field, "limit": e.limit}
                detail.update(error=self._t("serve.err.textTooLong", **params), reason="text-too-long", params=params)
            self._json(400, detail)
        except store.NotFound:
            self._json(404, {"error": self._t("serve.err.noNote"), "code": "no-note", "app": APP})
        except Exception as e:  # 服务端错误也写日志，方便排障；总览首页日志不记异常原文（防泄露隐私路径或口令）
            detail = type(e).__name__ if self.server.home_id is not None else f"{type(e).__name__}: {e}"
            self.server.log(
                "error",
                f"code=server-error method={clean(self.command, 12)} path={self._log_path()} {detail}",
            )
            # 只说明类型与恢复动作，不回显异常内容（可能含请求数据）
            self._json(
                500,
                {"error": self._t("serve.err.serverError", type=type(e).__name__), "code": "server-error", "app": APP},
            )

    do_GET = do_HEAD = do_POST = do_PATCH = do_DELETE = do_PUT = _dispatch

    def do_OPTIONS(self) -> None:  # 不支持预检：跨源写请求在浏览器侧即失败
        try:
            self._check_host()
            raise Reject(405, "preflight", self._t("serve.err.preflight"))
        except Reject as e:
            self._reject(e)

    # ---------- 页面 ----------
    def _index(self) -> None:
        got = self.server.index()
        if got is None:
            if self.server.is_private:
                raise Reject(409, "private-rebuild-required", self._t("vault.err.private-rebuild-required"))
            raise Reject(404, "no-index", self._t("serve.err.noIndex"))
        body, csp = got
        self._send(200, body, "text/html; charset=utf-8", {"Content-Security-Policy": csp})

    # ---------- API ----------
    def _request_reads(self) -> "_RequestReads":
        """本次请求的审阅文件读取：每个文件只读一次。"""
        if self._reads is None:
            self._reads = _RequestReads(self.server)
        return self._reads

    def _receiver(self, active_binding) -> dict[str, Any]:
        reads = self._request_reads()
        return wakeup.receiver_status(
            self.server.review_dir,
            active_binding,
            binding=reads.binding(),
            handoff=reads.handoff(),
            waiting=reads.waiting(),
        )

    def _public_status(self) -> dict[str, Any]:
        reads = self._request_reads()
        return wakeup.public_status(
            self.server.review_dir, binding=reads.binding(), handoff=reads.handoff(), waiting=reads.waiting()
        )

    def _handoff_state(self, *, full: bool) -> dict[str, Any]:
        reads = self._request_reads()
        return store.handoff_state(
            self.server.review_dir,
            full=full,
            handoff=reads.handoff(),
            notes=reads.notes_list(),
            manifest=self.server.manifest(),
        )

    def _notes_doc(self) -> dict[str, Any]:
        return self._request_reads().notes_doc()

    def _ident(self) -> dict[str, Any]:
        # name：审阅名。别的审阅的旧标签页连到这个端口时，据此告诉用户「这里现在是哪一份」（无 CORS 头，只有同源页面读得到）
        ident: dict[str, Any] = {
            "app": APP,
            "reviewId": self.server.review_id(),
            "name": self.server.review_name(),
            "archived": review_overview.is_archived(self.server.review_dir),
            "version": VERSION,
            "features": FEATURES,
            "receiver": self._receiver(self.server.agent_binding),
        }
        if self.server.is_private:
            ident["private"] = True
        return ident

    def _stop_status(self) -> None:
        d = self.server.review_dir
        wait_id = parse_qs(self.path.partition("?")[2]).get("wait", [None])[0]
        closed = self.server.shutdown_complete
        if not wait_id or closed is None:
            self._json(200, {"app": APP, "reviewId": self.server.review_id(), "stop": review_stop.public_status(d)})
            return
        # Status watchers use the existing connection to receive the final state after
        # shutdown closes the listener. A disconnected or slow observer cannot delay exit.
        self.close_connection = True
        deadline = time.monotonic() + 12
        with self.server.stop_reply():
            state = review_stop.public_status(d)
            while state["stopId"] == wait_id and state["state"] == "stopping":
                remaining = review_stop.remaining(deadline)
                if not remaining:
                    break
                ended = closed.wait(min(0.15, remaining))
                state = review_stop.public_status(d)
                if ended:
                    break
            try:
                self._json(200, {"app": APP, "reviewId": self.server.review_id(), "stop": state})
            except ConnectionError:
                pass

    def _stop_response(self, result: dict[str, Any], *, closing=False, legacy=False) -> None:
        ident = self._ident() if legacy else {"app": APP, "reviewId": self.server.review_id()}
        self._json(
            200,
            {
                **ident,
                "stopping": closing,
                "state": result["state"],
                "stop": result if legacy else review_stop.public_snapshot(result),
            },
        )
        self.wfile.flush()

    def _stop_review(self, body: dict[str, Any]) -> None:
        try:
            timeout = review_stop.validate_timeout(body.get("timeout", 10.0))
        except ValueError:
            raise Reject(400, "bad-request", self._t("serve.err.badStopTimeout")) from None
        accept_unconfirmed = _save_choice(body, "acceptUnconfirmed", self._t)
        expected = body.get("expectedStop")
        if expected is not None and (
            not isinstance(expected, dict)
            or set(expected) != {"stopId", "attempts"}
            or expected["stopId"] is not None
            and not isinstance(expected["stopId"], str)
            or type(expected["attempts"]) is not int
            or expected["attempts"] < 0
        ):
            raise Reject(400, "bad-request", self._t("serve.err.badStopState"))
        closed = self.server.shutdown_complete
        wait_for_exit = body.get("waitForExit") is True and closed is not None
        deadline = time.monotonic() + timeout
        d = self.server.review_dir
        try:
            with (
                self.server.stop_reply() if wait_for_exit else contextlib.nullcontext(),
                review_stop.stop_attempt(d, deadline=deadline) as owns_attempt,
            ):
                if not owns_attempt:
                    self._stop_response(review_stop.load(d), legacy=not wait_for_exit)
                    return
                if self.server.closing or self.server.stop_id is not None:
                    if wait_for_exit and self.server.stop_id is not None:
                        self._stop_response(review_stop.load(d))
                        return
                    raise review_stop.OperationBusy
                current = review_stop.load(d)
                if expected is not None:
                    stop_id = current["stopId"]
                    if expected != {"stopId": stop_id, "attempts": current.get("attempts", 0) if stop_id else 0}:
                        self._stop_response(current, legacy=not wait_for_exit)
                        return
                effective_accept = None
                if isinstance(accept_unconfirmed, dict):
                    if _matches_save_choice(current, accept_unconfirmed):
                        effective_accept = accept_unconfirmed
                elif accept_unconfirmed is not None:
                    save = current["components"]["save"]
                    if (
                        current["state"] == "incomplete"
                        and save.get("error") == "save-protection-unconfirmed"
                        and save.get("unconfirmed") == accept_unconfirmed
                        and save.get("unseen") == accept_unconfirmed
                    ):
                        effective_accept = accept_unconfirmed
                self.server.log("info", "review stop requested")
                review_stop.begin(d, http={"pid": os.getpid(), "port": self.server.port})
                result = review_stop.coordinate(
                    d,
                    server=self.server,
                    deadline=deadline,
                    browser_protocol_required=body.get("requirePageSave") is True,
                    accept_unconfirmed=effective_accept,
                )
                ready = review_stop.ready_for_http(result) and self.server.commit_stop(result["stopId"])
                if ready and wait_for_exit:
                    self.close_connection = True
                    self.server.shutdown()
                    closed.wait()
                    result = review_stop.load(d)
                try:
                    self._stop_response(result, closing=ready and not wait_for_exit, legacy=not wait_for_exit)
                except ConnectionError:
                    if not ready:
                        raise
                finally:
                    if ready and not wait_for_exit:
                        self.server.shutdown()
                        if closed is not None:
                            # Keep the operation lock until the serving thread has closed the port and
                            # recorded this stopId. A concurrent start will then probe the new reality.
                            closed.wait()
        except review_stop.OperationBusy:
            raise Reject(409, "review-stop-busy", self._t("serve.err.reviewLifecycleBusy")) from None

    def _resume_review(self) -> None:
        d = self.server.review_dir
        try:
            with review_stop.operation(d, deadline=time.monotonic() + 5):
                if self.server.closing or self.server.stop_id is not None:
                    raise review_stop.OperationBusy
                if not review_stop.accepts_work(d):
                    if not self.server._hook_binding_ok():
                        raise Reject(409, "receiver-restart", self._t("serve.err.receiverRestart"))
                    review_stop.start(d)
                    self.server.recover_deliveries()
        except review_stop.OperationBusy:
            raise Reject(409, "review-stop-busy", self._t("serve.err.reviewLifecycleBusy")) from None
        self._json(200, {"app": APP, "reviewId": self.server.review_id()})

    def _check_receiver(self, body: dict[str, Any], *, required: bool = False) -> None:
        # Called inside the batch lock: stop gating, transfer and submission share one authorization point.
        if not review_stop.accepts_work(self.server.review_dir):
            raise Reject(409, "review-stopped", self._t("serve.err.reviewStopped"))
        try:
            binding = wakeup.load_binding(self.server.review_dir)
        except (OSError, ValueError, KeyError):
            raise Reject(409, "receiver-invalid", self._t("serve.err.receiverInvalid"))
        current = (binding or {}).get("bindingId")
        if required and not current:
            raise Reject(409, "receiver-required", self._t("viewer.hand.videoReceiver"))
        if current != (self.server.agent_binding or {}).get("bindingId"):
            raise Reject(409, "receiver-restart", self._t("serve.err.receiverRestart"))
        if body.get("receiverBindingId") != current:
            raise Reject(409, "receiver-mismatch", self._t("serve.err.receiverMismatch"))

    def _analysis_round(self, body: dict[str, Any]) -> int:
        round_no = body.get("round")
        if not isinstance(round_no, int) or isinstance(round_no, bool):
            raise Reject(400, "bad-request", self._t("serve.err.noRound"))
        return round_no

    def _handoff_error_text(self, error: store.HandoffError) -> str:
        if self.server.locale == "en" and error.code in i18n.HANDOFF_ERROR_KEYS:
            try:
                params = dict(error.params)
                if error.code == "receipt-batch-mismatch" and isinstance(params.get("batches"), list):
                    params["batches"] = self._t("cli.hand.itemSep").join(str(n) for n in params["batches"])
                elif error.code == "incomplete-video-receipt" and isinstance(params.get("ids"), list):
                    params["ids"] = self._t("cli.hand.itemSep").join(str(x) for x in params["ids"])
                return self._t(i18n.HANDOFF_ERROR_KEYS[error.code], **params)
            except (KeyError, i18n.MissingMessageError):
                pass
        return str(error)

    def _analysis_error_text(self, error: store.HandoffError) -> str:
        messages = {
            "focus-required": "serve.life.focusRequired",
            "page-not-found": "serve.life.pageMissing",
            "analysis-closed": "serve.life.analysisClosed",
            "analysis-invalid-input": "serve.life.invalidInput",
            "structure-target-changed": "serve.life.structureChanged",
        }
        protection_codes = (
            "analysis-locked",
            "bad-option",
            "draft-basis-changed",
            "note-not-changed",
            "bad-updates",
            "updates-required",
            "update-not-pending",
            "update-source-changed",
            "round-not-answerable",
        )
        if error.code in protection_codes:
            return self._t("cli.analysis.protect.error." + error.code)
        if error.code in ("checkpoint-not-found", "line-not-found", "analysis-pending-rounds"):
            return self._t("cli.analysis.history.error." + error.code)
        if error.code in (
            "assumption-not-found",
            "bad-dead-ends",
            "dead-end-option",
            "dead-end-line",
            "dead-end-obsolete",
        ):
            params = dict(error.params)
            if error.code in ("dead-end-option", "dead-end-line"):
                params["assumptions"] = " / ".join(params.get("assumptions", [])) or self._t(
                    "cli.analysis.resolution.noAssumptions"
                )
            return self._t("cli.analysis.resolution.error." + error.code, **params)
        return self._t(messages[error.code]) if error.code in messages else str(error)

    def _analysis_state(self, d: Path, aid: str) -> dict[str, Any]:
        state = analysis_store.load(d, aid)
        state["linkedNotes"] = analysis_store.linked_notes(d, aid)
        return state

    def _analysis_write(self, d: Path, body: dict[str, Any], op: str) -> Any:
        """审阅人侧的分析写操作：校验入参，存储拒绝映射成 4xx，
        原因代码随响应给页面（与存储层 HandoffError 的 code 一致）。"""
        aid = body.get("analysis")
        if not isinstance(aid, str) or not aid:
            raise Reject(400, "bad-request", self._t("serve.err.noAnalysis"))
        try:
            if op == "answer":
                key, value = body.get("key"), body.get("value")
                if not isinstance(key, str) or not isinstance(value, dict):
                    raise Reject(400, "bad-request", self._t("serve.err.noAnswer"))
                return analysis_store.answer(d, aid, self._analysis_round(body), key, value, by="page")
            if op == "submit":
                return analysis_store.submit_round(
                    d, aid, self._analysis_round(body), by="page", authorize=lambda: self._check_receiver(body)
                )
            if op == "convert":
                node = body.get("node")
                if not isinstance(node, str) or not node:
                    raise Reject(400, "bad-request", self._t("serve.err.noNode"))
                return analysis_store.convert(d, aid, node, text=str(body.get("text") or ""), by="page")
            if op == "confirm":
                draft = body.get("draft")
                if not isinstance(draft, str) or not draft:
                    raise Reject(400, "bad-request", self._t("serve.err.noDraft"))
                return analysis_store.confirm_convert(d, aid, draft, by="page")
            if op == "release":
                return analysis_store.release_source(d, aid, by="page")
            if op == "activate":
                return analysis_store.activate(d, aid, by="page")
            if op == "pause":
                return analysis_store.pause(d, aid, by="page")
            if op == "refute":
                assumption = body.get("assumption")
                if not isinstance(assumption, str) or not assumption:
                    raise Reject(400, "bad-request", self._t("cli.analysis.resolution.error.assumption-not-found"))
                return analysis_store.refute_assumption(
                    d, aid, assumption, by="page", authorize=lambda: self._check_receiver(body)
                )
            if op in ("seal", "fork", "switch-line", "close", "reopen"):
                operations = {
                    "seal": analysis_store.seal_checkpoint,
                    "fork": analysis_store.fork_line,
                    "switch-line": analysis_store.switch_line,
                    "close": analysis_store.close_analysis,
                    "reopen": analysis_store.reopen_analysis,
                }
                args = []
                if op in ("seal", "fork"):
                    checkpoint = body.get("checkpoint")
                    if (op == "fork" and checkpoint is None) or (
                        checkpoint is not None and (not isinstance(checkpoint, str) or not checkpoint)
                    ):
                        raise Reject(400, "bad-request", self._t("cli.analysis.history.error.checkpoint-not-found"))
                    args.append(checkpoint)
                if op == "switch-line":
                    line = body.get("line")
                    if not isinstance(line, str) or not line:
                        raise Reject(400, "bad-request", self._t("cli.analysis.history.error.line-not-found"))
                    args.append(line)
                return operations[op](d, aid, *args, by="page", authorize=lambda: self._check_receiver(body))
            if op == "redecide":
                node, option = body.get("node"), body.get("option")
                if not isinstance(node, str) or not node:
                    raise Reject(400, "bad-request", self._t("cli.analysis.protect.noQuestion"))
                if not isinstance(option, str) or not option:
                    raise Reject(400, "bad-request", self._t("cli.analysis.protect.noOption"))
                return analysis_store.redecide(
                    d, aid, node, option, by="page", authorize=lambda: self._check_receiver(body)
                )
            if op in ("update-note", "keep-note", "delete-note"):
                note_id = body.get("noteId")
                if not isinstance(note_id, str) or not note_id:
                    raise Reject(400, "bad-request", self._t("cli.analysis.protect.noNote"))
                operation = {
                    "update-note": analysis_store.request_update,
                    "keep-note": analysis_store.keep_note,
                    "delete-note": analysis_store.delete_note,
                }[op]
                operation(d, aid, note_id, by="page", authorize=lambda: self._check_receiver(body))
                return analysis_store.load(d, aid)
        except store.NotFound:
            raise Reject(404, "no-round", self._t("serve.err.noRound"))
        except store.HandoffError as e:
            params = (
                {"reason": e.params["reason"], "assumptions": e.params["assumptions"]}
                if e.code in ("dead-end-option", "dead-end-line")
                else None
            )
            raise Reject(400, e.code, self._analysis_error_text(e), params=params)
        raise Reject(400, "bad-request", self._t("serve.err.noAnalysis"))  # 未覆盖的 op，不可达

    def _range_reject(self, size: int) -> None:
        body = json.dumps(
            {"error": self._t("serve.err.badRange"), "code": "bad-range", "app": APP}, ensure_ascii=False
        ).encode("utf-8")
        self._send(416, body, "application/json; charset=utf-8", {"Content-Range": f"bytes */{size}"})

    def _video_media(self, review_id: str, version_id: str) -> None:
        manifest = self.server.manifest()
        if manifest.get("reviewId") != review_id:
            raise Reject(404, "no-video", self._t("serve.err.noApi"))
        try:
            path = video_review.media_path(self.server.review_dir, manifest, version_id)
            media = path.open("rb")
        except (OSError, video_review.VideoError):
            raise Reject(404, "no-video", self._t("serve.err.noApi")) from None
        with media:
            size = media.seek(0, os.SEEK_END)
            start, end, status = 0, size - 1, 200
            value = self.headers.get("Range")
            if value is not None:
                matched = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", value.strip())
                if matched is None or not any(matched.groups()):
                    self._range_reject(size)
                    return
                first, last = matched.groups()
                if max(len(first), len(last)) > MAX_RANGE_DIGITS:
                    self._range_reject(size)
                    return
                if not first:
                    suffix = int(last)
                    if suffix <= 0:
                        self._range_reject(size)
                        return
                    start = max(0, size - suffix)
                else:
                    start = int(first)
                    if last:
                        end = int(last)
                if start >= size or end < start:
                    self._range_reject(size)
                    return
                end = min(end, size - 1)
                status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            media.seek(start)
            remaining = length
            while remaining:
                chunk = media.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ConnectionError("registered video changed during response")
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _update_video_source(self, change: Any) -> dict[str, Any]:
        """在台账元数据锁内改写 review.json 的 video.sourceProject，返回更新后的清单。

        只在视频审阅上可用；其他格式（含旧审阅）在 change 前就拒绝，不碰清单。"""
        with ledger.metadata_lock(self.server.review_dir, exclusive=True):
            manifest_path = self.server.review_dir / MANIFEST
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise Reject(400, "no-video", self._t("serve.err.noApi")) from None
            if not isinstance(manifest, dict) or not isinstance(manifest.get("video"), dict):
                raise Reject(400, "no-video", self._t("serve.err.noApi"))
            try:
                updated = change(manifest)
            except video_source.SourceError as error:
                raise Reject(
                    400,
                    "bad-source-project",
                    self._t("serve.err.sourceProject", reason=error.localized(self.server.locale)),
                ) from None
            fsutil.atomic_write(
                manifest_path,
                json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
                prefix="." + MANIFEST + "-",
            )
            return updated

    def _public_video_extra(self, manifest: dict[str, Any]) -> dict[str, Any]:
        if isinstance(manifest.get("video"), dict):
            try:
                return {"video": video_review.public_manifest(manifest, locale=self.server.locale)}
            except video_review.VideoError:
                pass
        return {}

    def _link_source_project(self, body: dict[str, Any]) -> None:
        if self.server.is_private:
            raise Reject(403, "private-source-project", self._t("vault.err.private-source-project"))
        entry = body.get("entry")
        payload = {"engine": body.get("engine"), "root": body.get("root"), "entry": entry}
        for key in ("media", "filename", "candidates"):
            if body.get(key) is not None:
                payload[key] = body[key]
        manifest = self._update_video_source(
            lambda m: {**m, "video": video_source.local_project_link(m["video"], by="page", **payload)}
        )
        sp = video_source.public(manifest["video"]) or {}
        self.server.log("info", f"video source-project status={sp.get('status')} engine={clean(sp.get('engine'))}")
        self._json(200, {"sourceProject": sp, **self._ident()})

    def _confirm_source_project(self, body: dict[str, Any]) -> None:
        if self.server.is_private:
            raise Reject(403, "private-source-project", self._t("vault.err.private-source-project"))
        choice = body.get("choice")
        revision = body.get("proposalRevision")
        if not isinstance(revision, str) or not revision or (choice is not None and not isinstance(choice, str)):
            raise Reject(400, "bad-request", self._t("serve.err.sourceProjectBody"))

        def confirm(manifest):
            proposal = video_source.public(manifest["video"])
            if not proposal or revision != proposal.get("proposalRevision"):
                raise Reject(409, "stale-source-project", self._t("serve.err.staleSourceProject"))
            return {**manifest, "video": video_source.confirm(manifest["video"], choice=choice, by="page")}

        manifest = self._update_video_source(confirm)
        sp = video_source.public(manifest["video"]) or {}
        self.server.log("info", f"video source-project confirmed engine={clean(sp.get('engine'))}")
        self._json(200, {"sourceProject": sp, **self._ident()})

    def _api(self, path: str) -> None:
        cmd = "GET" if self.command == "HEAD" else self.command
        if self.server.home_id is not None:
            self._api_home(path, cmd)
            return
        d, m = self.server.review_dir, NOTE_PATH.match(path)
        relocate_match = NOTE_VIDEO_RELOCATE_PATH.fullmatch(path)
        decision_match = NOTE_VIDEO_DECISION_PATH.fullmatch(path)
        video_media = VIDEO_MEDIA_PATH.fullmatch(path)
        video_version = VIDEO_VERSION_PATH.fullmatch(path)
        # 页面带上自己的审阅标识：端口上换成了另一份审阅的服务时，先拒绝，绝不写进别人的 notes.json
        claimed = self.headers.get("X-AE-Review")
        if claimed is not None and path != "/api/health":
            rid = self.server.review_id()
            if not rid or claimed != rid:
                raise Reject(409, "review-mismatch", self._t("serve.err.reviewMismatch"))
        if path == "/api/health" and cmd == "GET":
            self._json(
                200,
                {
                    **self._ident(),
                    "dir": str(d),
                    "pid": os.getpid(),
                    "port": self.server.port,
                    "hook": bool(self.server.on_handoff),
                    "customHook": bool(self.server.on_handoff and self.server.agent_binding is None),
                    "agentDelivery": self._public_status(),
                },
            )
        elif path == "/api/video/versions" and cmd == "GET":
            try:
                video = video_review.public_manifest(self.server.manifest(), locale=self.server.locale)
            except video_review.VideoError:
                raise Reject(404, "no-video", self._t("serve.err.noApi")) from None
            self._json(200, {"video": video, **self._ident()})
        elif video_version is not None and cmd == "GET":
            try:
                video = video_review.public_manifest(self.server.manifest(), locale=self.server.locale)
                version = next(item for item in video["versions"] if item["versionId"] == video_version.group(1))
            except (StopIteration, video_review.VideoError):
                raise Reject(404, "no-video", self._t("serve.err.noApi")) from None
            self._json(200, {"videoVersion": version, **self._ident()})
        elif video_media is not None and cmd == "GET":
            self._video_media(*video_media.groups())
        elif path == "/api/video/playback-failure" and cmd == "POST":
            body = self._expect_obj(self._body())
            if (
                not claimed
                or not isinstance(body.get("batch"), int)
                or isinstance(body["batch"], bool)
                or body["batch"] < 1
                or not isinstance(body.get("versionId"), str)
                or not video_review.VERSION_ID.fullmatch(body["versionId"])
                or not store.valid_id(body.get("noteId"))
                or not isinstance(body.get("expectedEvidence"), str)
                or type(body.get("mediaError")) is not int
                or body["mediaError"] not in (3, 4)
            ):
                raise Reject(400, "bad-request", self._t("serve.err.noApi"))
            store.video_decode_failed(
                d,
                note_id=body["noteId"],
                version_id=body["versionId"],
                seq=body["batch"],
                expected_evidence=body["expectedEvidence"],
                review_id=claimed,
                reason=self._t("viewer.video.playbackUnavailable") + f" (MediaError {body['mediaError']})",
            )
            self._json(
                200,
                {
                    "doc": {
                        **self._notes_doc(),
                        **self._ident(),
                        "video": video_review.public_manifest(self.server.manifest(), locale=self.server.locale),
                    },
                    "handoff": self._handoff_state(full=False),
                },
            )
        elif path == "/api/video/release-repair" and cmd == "POST":
            body = self._expect_obj(self._body())
            seq, version = body.get("batch"), body.get("versionId")
            if (
                not claimed
                or type(seq) is not int
                or seq < 1
                or not isinstance(version, str)
                or not video_review.VERSION_ID.fullmatch(version)
            ):
                raise Reject(400, "bad-request", self._t("serve.err.noApi"))
            store.release_video_repair(d, seq=seq, version_id=version, review_id=claimed)
            self._json(200, {"handoff": self._handoff_state(full=False), **self._ident()})
        elif path == "/api/video/source-project" and cmd == "GET":
            if self.server.is_private:
                self._json(
                    200,
                    {
                        "sourceProject": None,
                        "disabled": True,
                        "reason": "private-source-project",
                        **self._ident(),
                    },
                )
            else:
                video = self.server.manifest().get("video")
                self._json(
                    200,
                    {
                        "sourceProject": video_source.public(video) if isinstance(video, dict) else None,
                        **self._ident(),
                    },
                )
        elif path == "/api/video/source-project" and cmd == "POST":
            body = self._expect_obj(self._body())
            self._link_source_project(body)
        elif path == "/api/video/source-project/confirm" and cmd == "POST":
            body = self._expect_obj(self._body())
            self._confirm_source_project(body)
        elif path == "/api/video/recover" and cmd == "POST":
            body = self._expect_obj(self._body())
            if (
                not claimed
                or set(body) - {"preserve"}
                or ("preserve" in body and not isinstance(body["preserve"], str))
            ):
                raise Reject(400, "bad-request", self._t("serve.err.noApi"))
            backup = store.recover_video_writes(d, claimed, body.get("preserve"))
            self._json(200, {"preserved": backup, **self._ident()})
        elif path == "/api/notes" and cmd == "GET":
            doc = self._notes_doc()
            if store.video_recovery_pending(d, self.server.manifest(), self._request_reads().handoff()):
                doc["videoRecoveryPending"] = True
            idx = d / "index.html"
            doc["indexMtime"] = idx.stat().st_mtime if idx.exists() else None  # 页面据此提示「已重建，请刷新」
            doc["handoff"] = self._handoff_state(full=False)  # 轮询只带最新一批；处理记录全量走 GET /api/handoff
            doc["agentDelivery"] = self._public_status()
            skills = self._request_reads().skills()
            doc["skillCatalog"] = store.skills_catalog(d, doc=skills)
            doc["alwaysSkills"] = store.always_skills(d, doc=skills)
            if self.server.review_id() and "stop-review-status" in FEATURES:
                try:
                    doc["stop"] = review_stop.public_status(d, manifest=self.server.manifest())
                except (OSError, ValueError):
                    pass  # Keep annotations readable if lifecycle state cannot be read.
            doc.update(self._public_video_extra(self.server.manifest()))
            self._json(200, {**doc, **self._ident()})
        elif path == "/api/handoff" and cmd == "GET":
            self._json(200, {**self._handoff_state(full=True), **self._ident()})
        elif path == "/api/server/save-protection" and cmd == "POST":
            if not claimed:
                raise Reject(409, "review-mismatch", self._t("serve.err.reviewMismatch"))
            self._save_protection(claimed)
        elif path == "/api/server/stop" and cmd == "GET":
            if not claimed or claimed != self.server.review_id():
                raise Reject(409, "review-mismatch", self._t("serve.err.reviewMismatch"))
            self._stop_status()
        elif path in ("/api/server/stop", "/api/server/resume") and cmd == "POST":
            body = self._expect_obj(self._body())
            # 启停必须明确指向当前审阅；旧停止入口也进入完整生命周期。
            if not claimed or claimed != self.server.review_id():
                raise Reject(409, "review-mismatch", self._t("serve.err.reviewMismatch"))
            if path == "/api/server/stop":
                self._stop_review(body)
            else:
                self._resume_review()
        elif path == "/api/handoff" and cmd == "POST":
            body = self._expect_obj(self._body())
            if "fullCheck" in body and not isinstance(body["fullCheck"], bool):
                raise Reject(400, "bad-request", self._t("serve.err.fullCheck"))
            if "userMessage" in body and not isinstance(body["userMessage"], str):
                raise Reject(400, "bad-request", self._t("serve.err.userMessage"))
            note_ids = body.get("noteIds")
            if note_ids is not None and (
                not isinstance(note_ids, list) or not all(isinstance(x, str) and x for x in note_ids)
            ):
                raise Reject(400, "bad-note-ids", self._t("serve.err.noteIds"))
            submit_id = body.get("submitId")
            if submit_id is not None and (not isinstance(submit_id, str) or not 1 <= len(submit_id) <= 64):
                raise Reject(400, "bad-submit-id", self._t("serve.err.submitId"))

            def validate_submission(manifest):
                video = manifest.get("video")
                if isinstance(video, dict):
                    if not video_source.linked(video):
                        raise Reject(400, "video-source-required", self._t("serve.err.videoSourceRequired"))
                    if not note_ids or not submit_id:
                        raise Reject(400, "video-selection-required", self._t("viewer.hand.oldSelect"))
                    if "sourceProject" in body and body["sourceProject"] != video_source.agent_brief(video):
                        raise Reject(409, "video-source-changed", self._t("viewer.hand.sourceChanged"))

            message = (
                body["userMessage"]
                if body.get("fullCheck") is True and "userMessage" in body
                else str(body.get("message") or "")
            )
            is_video = isinstance(self.server.manifest().get("video"), dict)
            _h, item, merged = store.handoff_submit(
                d,
                message,
                by="page",
                target=str(body.get("target") or "final"),
                allow_subagents=body.get("allowSubagents") is True,
                full_check=body.get("fullCheck"),
                authorize=lambda: self._check_receiver(body, required=is_video),
                validate_submission=validate_submission,
                note_ids=note_ids,
                submit_id=submit_id,
            )
            self.server.log(
                "info", f"handoff seq={item['seq']} open={item['openCount']} merged={merged} target={item['target']}"
            )
            self.server.run_hook(item, merged)
            self._json(
                200,
                {
                    "doc": {**self._notes_doc(), **self._ident()},
                    "handoff": self._handoff_state(full=False),
                    "merged": merged,
                    "seq": item["seq"],
                    **({"status": item["status"]} if submit_id is not None else {}),
                    # 同一批可包含多次直交。回执指向这次操作，选项和条数反映批次当前值。
                    **(
                        {"acceptedSubmitId": submit_id, "openCount": item["openCount"]}
                        if submit_id is not None and note_ids is not None and not is_video
                        else {}
                    ),
                    "acceptedFullCheck": item["fullCheck"],
                },
            )
        elif path == "/api/analysis" and cmd == "GET":
            params = parse_qs(self.path.partition("?")[2], keep_blank_values=True)
            ids = params.get("analysis", [])
            if len(ids) > 1 or (ids and not ids[0]):
                raise Reject(400, "bad-request", self._t("serve.err.noAnalysis"))
            requested = params.get("round", [])
            if len(requested) > 1 or (requested and (not ids or re.fullmatch(r"[1-9][0-9]*", requested[0]) is None)):
                raise Reject(400, "bad-request", self._t("serve.err.noRound"))
            requested_round = int(requested[0]) if requested else None
            rounds = analysis_store.delivery_items(d)
            result = {
                "analyses": analysis_store.list_analyses(d),
                "queue": {status: sum(r["status"] == status for r in rounds) for status in ("submitted", "claimed")},
            }
            if ids:
                try:
                    state = self._analysis_state(d, ids[0])
                    current = next(
                        (
                            r
                            for r in reversed(state["rounds"])
                            if r.get("line", "main") == state["line"]
                            and r["status"] in ("open", "submitted", "claimed")
                        ),
                        None,
                    )
                    result.update(
                        analysis=state,
                        context=analysis_store.round_context(d, ids[0], requested_round)
                        if requested_round is not None
                        else analysis_store.round_context(d, ids[0], current["seq"])
                        if current
                        else None,
                    )
                except store.NotFound:
                    raise Reject(
                        404,
                        "no-round" if requested_round is not None else "no-analysis",
                        self._t("serve.err.noRound" if requested_round is not None else "serve.err.noAnalysis"),
                    )
            self._json(200, {**result, **self._ident()})
        elif path == "/api/analysis/start" and cmd == "POST":
            body = self._expect_obj(self._body())
            note_id = body.get("noteId")
            try:
                if "noteId" in body:
                    if not isinstance(note_id, str) or not note_id:
                        raise Reject(400, "bad-request", self._t("serve.err.noNoteId"))
                    state, round_no = analysis_store.start(
                        d, note_id, by="page", authorize=lambda: self._check_receiver(body)
                    )
                else:
                    state, round_no = analysis_store.start_question(
                        d,
                        body.get("focus"),
                        page=body.get("page"),
                        by="page",
                        authorize=lambda: self._check_receiver(body),
                    )
            except store.HandoffError as error:
                raise Reject(400, error.code, self._analysis_error_text(error))
            except store.NotFound:
                raise Reject(404, "no-note", self._t("serve.err.noNote"))
            note = next((n for n in store.load(d)["notes"] if n.get("id") == note_id), None)
            self.server.log("info", f"analysis start note={note_id} analysis={state['id']} round={round_no}")
            self.server.run_analysis_hook(round_no)
            self._json(200, {"round": round_no, "analysis": state, "note": note, **self._ident()})
        elif path in ("/api/analysis/activate", "/api/analysis/pause") and cmd == "POST":
            body = self._expect_obj(self._body())
            state = self._analysis_write(d, body, path.rsplit("/", 1)[-1])
            self._json(200, {"analysis": state, **self._ident()})
        elif (
            path
            in (
                "/api/analysis/redecide",
                "/api/analysis/update-note",
                "/api/analysis/keep-note",
                "/api/analysis/delete-note",
                "/api/analysis/seal",
                "/api/analysis/fork",
                "/api/analysis/switch-line",
                "/api/analysis/close",
                "/api/analysis/reopen",
                "/api/analysis/refute",
            )
            and cmd == "POST"
        ):
            body = self._expect_obj(self._body())
            state = self._analysis_write(d, body, path.rsplit("/", 1)[-1])
            if path.endswith(("/redecide", "/update-note", "/fork", "/reopen", "/refute")):
                for round_ in state["rounds"]:
                    if round_["status"] == "submitted":
                        self.server.run_analysis_hook(round_["seq"])
            self._json(
                200,
                {
                    "analysis": self._analysis_state(d, body["analysis"]),
                    "doc": {**self._notes_doc(), **self._ident()},
                    **self._ident(),
                },
            )
        elif path == "/api/analysis/answer" and cmd == "POST":
            body = self._expect_obj(self._body())
            self._analysis_write(d, body, "answer")
            self._json(200, {"analysis": analysis_store.load(d, body["analysis"]), **self._ident()})
        elif path == "/api/analysis/submit" and cmd == "POST":
            body = self._expect_obj(self._body())
            self._analysis_write(d, body, "submit")
            self.server.run_analysis_hook(self._analysis_round(body))
            self._json(200, {"analysis": analysis_store.load(d, body["analysis"]), **self._ident()})
        elif path == "/api/analysis/convert" and cmd == "POST":
            body = self._expect_obj(self._body())
            draft = self._analysis_write(d, body, "convert")
            self.server.log("info", f"analysis convert analysis={body['analysis']} draft={draft['id']}")
            self._json(200, {"draft": draft, "analysis": analysis_store.load(d, body["analysis"]), **self._ident()})
        elif path == "/api/analysis/confirm" and cmd == "POST":
            body = self._expect_obj(self._body())
            note = self._analysis_write(d, body, "confirm")
            self.server.log("info", f"analysis confirm analysis={body['analysis']} note={note['id']}")
            self._json(
                200,
                {
                    "note": note,
                    "analysis": analysis_store.load(d, body["analysis"]),
                    "doc": {**self._notes_doc(), **self._ident()},
                },
            )
        elif path == "/api/analysis/release" and cmd == "POST":
            body = self._expect_obj(self._body())
            note = self._analysis_write(d, body, "release")
            self.server.log("info", f"analysis release analysis={body['analysis']} note={note['id']}")
            self._json(
                200,
                {
                    "note": note,
                    "analysis": analysis_store.load(d, body["analysis"]),
                    "doc": {**self._notes_doc(), **self._ident()},
                },
            )
        elif path == "/api/skills/always" and cmd == "POST":
            body = self._expect_obj(self._body())
            if "always" not in body:
                raise Reject(400, "bad-request", self._t("serve.err.noAlways"))
            items = store.always_save(d, body.get("always"))
            self.server.log("info", f"always-skills count={len(items)}")
            self._json(200, {"alwaysSkills": items, **self._ident()})
        elif path == "/api/handoff/finalize-all" and cmd == "POST":
            body = self._expect_obj(self._body())
            groups = body.get("batches")
            selections, seen = {}, set()
            if not isinstance(groups, list):
                raise Reject(400, "bad-request", self._t("serve.err.badFinalizeSelection"))
            for group in groups:
                seq, ids = (group.get("seq"), group.get("ids")) if isinstance(group, dict) else (None, None)
                if (
                    not isinstance(seq, int)
                    or isinstance(seq, bool)
                    or seq < 1
                    or seq in selections
                    or not isinstance(ids, list)
                    or not ids
                    or any(not store.valid_id(nid) for nid in ids)
                    or len(set(ids)) != len(ids)
                    or seen.intersection(ids)
                ):
                    raise Reject(400, "bad-request", self._t("serve.err.badFinalizeSelection"))
                selections[seq] = set(ids)
                seen.update(ids)
            evidence = body.get("evidence", {})
            if not isinstance(evidence, dict) or any(not isinstance(v, str) or len(v) > 128 for v in evidence.values()):
                raise Reject(400, "bad-request", self._t("serve.err.badFinalizeSelection"))
            result = store.handoff_finalize_all(d, selections, evidence=evidence)
            self.server.log("info", f"finalize-all count={result['finalizedCount']} skipped={result['skippedCount']}")
            self._json(
                200,
                {
                    **result,
                    "doc": {**self._notes_doc(), **self._ident()},
                    "handoff": self._handoff_state(full=False),
                    **self._ident(),
                },
            )
        elif path in ("/api/handoff/review", "/api/handoff/finalize") and cmd == "POST":
            body = self._expect_obj(self._body())
            seq = body.get("seq")
            if not isinstance(seq, int) or isinstance(seq, bool):
                raise Reject(400, "bad-request", self._t("serve.err.noSeq"))
            if path.endswith("review"):
                item = store.handoff_request_review(
                    d,
                    seq,
                    str(body.get("message") or ""),
                    allow_subagents=body.get("allowSubagents") is True,
                    by="page",
                    authorize=lambda: self._check_receiver(body),
                )
                self.server.log("info", f"handoff-review seq={seq}")
                self.server.run_hook(item, False, event="review")
            else:
                item = store.handoff_finalize(d, seq, by="page")
                self.server.log("info", f"handoff-finalize seq={seq}")
            self._json(
                200,
                {
                    "doc": {**self._notes_doc(), **self._ident()},
                    "handoff": self._handoff_state(full=False),
                    "seq": seq,
                    "status": item["status"],
                },
            )
        elif path == "/api/notes" and cmd == "POST":
            doc, note = store.add(d, self._expect_obj(self._body()), by="page")
            self.server.log("info", f"add {note['id']} page={note['page']}")
            self._json(201, {"doc": {**doc, **self._ident()}, "note": note})
        elif path == "/api/notes/import" and cmd == "POST":
            body = self._body()
            items = body.get("notes") if isinstance(body, dict) else body
            doc, added, skipped, updated = store.import_notes(d, items, by="page-import")
            self.server.log("info", f"import added={added} updated={updated} skipped={skipped}")
            self._json(200, {"doc": {**doc, **self._ident()}, "added": added, "skipped": skipped, "updated": updated})
        elif m and cmd == "PATCH":
            body = self._expect_obj(self._body())
            if "status" in body:
                doc, note = store.set_status(
                    d,
                    m.group(1),
                    str(body["status"]),
                    resolution=str(body.get("resolution") or ""),
                    by="page",
                    reviewer=True,
                    expected_evidence=body.get("expectedEvidence") or "",
                )
            else:
                doc, note = store.update(d, m.group(1), body, by="page")
            self.server.log("info", f"update {m.group(1)}")
            self._json(200, {"doc": {**doc, **self._ident()}, "note": note})
        elif m and cmd == "DELETE":
            # 保存保护会携带 JSON 请求体；先读取，避免残留内容污染下一次长连接请求。
            # 旧页面的无请求体 DELETE 仍可省略 Content-Type。
            if self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding"):
                self._body()
            doc = store.delete(d, m.group(1), by="page")
            self.server.log("info", f"delete {m.group(1)}")
            self._json(200, {"doc": {**doc, **self._ident()}})
        elif relocate_match and cmd == "POST":
            body = self._expect_obj(self._body())
            if set(body) - {"versionId", "target", "summary", "reason", "expectedEvidence"}:
                raise Reject(400, "bad-request", self._t("serve.err.videoRelocateBody"))
            for text_key in ("summary", "reason"):
                if body.get(text_key) is not None and not isinstance(body.get(text_key), str):
                    raise Reject(400, "bad-request", self._t("serve.err.videoRelocateBody"))
            nid = relocate_match.group(1)
            doc, note, handoff_doc = store.relocate_video_note(
                d,
                nid,
                target=body.get("target"),
                version_id=body.get("versionId"),
                expected_evidence=body.get("expectedEvidence") or "",
                summary=body.get("summary"),
                reason=body.get("reason"),
                by="page",
            )
            extra_video = self._public_video_extra(self.server.manifest())
            vr_after = note.get("videoReview") if isinstance(note.get("videoReview"), dict) else {}
            self.server.log("info", f"video-relocate {nid} version={vr_after.get('versionId', '-')}")
            self._json(
                200,
                {
                    "doc": {**doc, **self._ident(), **extra_video},
                    "note": note,
                    "handoff": store.handoff_state(d, full=False, handoff=handoff_doc, notes=doc["notes"]),
                },
            )
        elif decision_match and cmd == "POST":
            body = self._expect_obj(self._body())
            if set(body) - {"action", "reason", "reply", "expectedVersion", "expectedBatch", "expectedEvidence"}:
                raise Reject(400, "bad-request", self._t("serve.err.videoDecisionBody"))
            action = body.get("action")
            if not isinstance(action, str) or action not in store.VIDEO_DECISION_ACTIONS:
                raise Reject(400, "bad-request", self._t("serve.err.videoDecisionBody"))
            for text_key in ("reason", "reply"):
                if body.get(text_key) is not None and not isinstance(body.get(text_key), str):
                    raise Reject(400, "bad-request", self._t("serve.err.videoDecisionBody"))
            expected_batch = body.get("expectedBatch")
            if expected_batch is not None and (
                isinstance(expected_batch, bool) or not isinstance(expected_batch, int) or expected_batch < 1
            ):
                raise Reject(400, "bad-request", self._t("serve.err.videoDecisionBody"))
            expected_version = body.get("expectedVersion")
            if expected_version is not None and (
                not isinstance(expected_version, str) or not video_review.VERSION_ID.fullmatch(expected_version)
            ):
                raise Reject(400, "bad-request", self._t("serve.err.videoDecisionBody"))
            nid = decision_match.group(1)
            result = store.video_decision(
                d,
                nid,
                action=action,
                reason=body.get("reason") or "",
                reply=body.get("reply") or "",
                expected_batch=expected_batch,
                expected_version=expected_version,
                expected_evidence=body.get("expectedEvidence") or "",
                by="page",
            )
            extra_video = self._public_video_extra(self.server.manifest())
            self.server.log("info", f"video-decision {nid} action={action} replayed={result['replayed']}")
            self._json(
                200,
                {
                    "doc": {**result["doc"], **self._ident(), **extra_video},
                    "note": result["note"],
                    "handoff": result["handoff"],
                    "replayed": result["replayed"],
                },
            )
        elif path == "/api/overview" and cmd == "GET":
            scopes = parse_qs(self.path.partition("?")[2], keep_blank_values=True).get("scope", ["workspace"])
            if len(scopes) != 1 or scopes[0] not in ("workspace", "all"):
                raise Reject(400, "bad-scope", self._t("serve.err.overviewScope"))
            self._json(
                200,
                {
                    "app": APP,
                    "reviewId": self.server.review_id(),
                    "features": FEATURES,
                    # 旧对照页会把整份停止批次存入 sessionStorage，不能将隐私行交给它。
                    **review_overview.snapshot(
                        d,
                        self.server.review_id(),
                        scopes[0],
                        review_row,
                        include_private=self.server.is_private or self.headers.get("X-AE-Vault-Viewer") == "1",
                    ),
                },
            )
        elif path == "/api/overview/stop" and cmd == "POST":
            if not claimed:
                raise Reject(409, "review-mismatch", self._t("serve.err.reviewMismatch"))
            body = self._body()
            rid, scope, accept_unconfirmed = _overview_stop_request(body, self._t)
            if scope not in ("workspace", "all"):
                raise Reject(400, "bad-scope", self._t("serve.err.overviewScope"))
            target, _entry = overview_start_target(rid, self._t)
            if not review_overview.in_scope(target, review_overview.workspace_for(d), scope):
                raise Reject(404, "overview-review-out-of-scope", self._t("serve.err.overviewStopScope"))
            if rid == claimed:
                if target != d:
                    raise Reject(409, "overview-review-invalid", self._t("serve.err.overviewStartInvalid"))
                current = review_stop.public_status(d)
                if current["state"] == "stopping":
                    self._json(200, {"app": APP, "reviewId": rid, "state": current["state"], "stop": current})
                    return
                self._stop_review(
                    {
                        "waitForExit": True,
                        "requirePageSave": True,
                        "expectedStop": {"stopId": current["stopId"], "attempts": current["attempts"]},
                        **_choice_body(accept_unconfirmed),
                    }
                )
            else:
                result = review_stop.public_snapshot(
                    stop_overview_review(target, rid, self._t, accept_unconfirmed=accept_unconfirmed)
                )
                self._json(200, {"app": APP, "reviewId": rid, "state": result["state"], "stop": result})
        elif path == "/api/overview/start" and cmd == "POST":
            body = self._body()
            if not isinstance(body, dict) or set(body) != {"reviewId"}:
                raise Reject(400, "bad-overview-start", self._t("serve.err.overviewStartBody"))
            result = start_overview_review(body["reviewId"], self._t)
            self._json(200, {"app": APP, **result})
        elif path == "/api/overview/archive" and cmd == "POST":
            body = self._expect_obj(self._body())
            target, archived = body.get("reviewId"), body.get("archived")
            if not isinstance(target, str) or not ledger.RID.fullmatch(target) or not isinstance(archived, bool):
                raise Reject(400, "bad-archive", self._t("serve.err.archivePayload"))
            with vault_reviews.lifecycle_read():
                entry = vault_reviews.get(target)
                if entry is None:
                    raise Reject(404, "archive-unknown", self._t("serve.err.archiveUnknown"))
                if ledger.entry_state(target, entry) != "ok":
                    raise Reject(409, "archive-unavailable", self._t("serve.err.archiveUnavailable"))
                review_overview.set_archived(Path(entry["dir"]), archived)
            self._json(200, {"app": APP, "reviewId": target, "archived": archived})
        else:
            raise Reject(404 if cmd == "GET" else 405, "no-api", self._t("serve.err.noApi"))

    # ---------- 总览首页宿主 ----------
    def _api_home(self, path: str, cmd: str) -> None:
        """总览首页宿主的 API：健康检查与总览家族之外一律显式拒绝，不创建或改写任何状态文件。"""
        server = self.server
        if path == "/api/health" and cmd == "GET":
            self._json(
                200,
                {
                    "app": APP,
                    "version": VERSION,
                    "features": FEATURES,
                    "hostKind": HOST_KIND_OVERVIEW,
                    "hostId": server.home_id,
                    "pid": os.getpid(),
                    "port": server.port,
                    "under": str(server.overview_under) if server.overview_under else None,
                    "hook": bool(server.on_handoff),
                },
            )
            return
        if path == "/api/overview" and cmd == "GET":
            scopes = parse_qs(self.path.partition("?")[2], keep_blank_values=True).get("scope", [None])
            if len(scopes) != 1 or (scopes[0] is not None and scopes[0] not in ("workspace", "all")):
                raise Reject(400, "bad-scope", self._t("serve.err.overviewScope"))
            if scopes[0] == "workspace":
                raise Reject(400, "bad-scope", self._t("serve.err.overviewScopeHome"))
            under = server.overview_under
            self._json(
                200,
                {
                    "app": APP,
                    "reviewId": None,
                    "features": FEATURES,
                    "hostKind": HOST_KIND_OVERVIEW,
                    "hostId": server.home_id,
                    "under": str(under) if under is not None else None,
                    **review_overview.snapshot(None, None, "all", review_row, workspace_dir=under, under_dir=under),
                },
            )
            return
        if path == "/api/vault/status" and cmd in ("GET", "HEAD"):
            self._json(200, {"app": APP, "vault": review_overview.vault_status()})
            return
        if path in ("/api/vault/unlock", "/api/vault/lock", "/api/vault/move-in", "/api/vault/move-out"):
            if cmd != "POST":
                raise Reject(405, "method-not-allowed", self._t("serve.err.noApi"))
            if self.headers.get("X-AE-Host") != server.home_id:
                raise Reject(409, "host-mismatch", self._t("serve.err.hostMismatch"))
            self._vault_write(path)
            return
        if cmd != "GET" and path in (
            "/api/overview/start",
            "/api/overview/archive",
            "/api/overview/stop",
            "/api/overview/prune",
            "/api/overview/reveal",
        ):
            # 首页写操作要求请求头里的宿主标识与本服务一致（对照页的 X-AE-Review 只对审阅宿主有意义）
            if self.headers.get("X-AE-Host") != server.home_id:
                raise Reject(409, "host-mismatch", self._t("serve.err.hostMismatch"))
            self._overview_write(path)
            return
        raise Reject(404 if cmd == "GET" else 405, "review-only-api", self._t("serve.err.reviewOnlyApi"))

    def _vault_error_status(self, code: str) -> int:
        if code in ("unsupported", "invalid-password", "move-target-invalid"):
            return 400
        if code in ("absent", "move-unknown-review"):
            return 404
        if code in (
            "already-unlocked",
            "busy",
            "reviews-not-stopped",
            "mount-conflict",
            "unsafe-path",
            "lock-required",
            "review-ledger-unavailable",
            "vault-locked",
            "already-private",
            "cancelled",
            "not-private",
            "move-busy",
            "move-conflict",
            "move-material-missing",
            "move-material-unreadable",
            "move-not-stopped",
            "move-out-confirm",
            "move-review-unavailable",
            "move-shared-directory",
            "move-source-changed",
            "move-source-project",
            "move-unsupported-file",
            "private-rebuild-required",
            "review-ports-exhausted",
        ):
            return 409
        return 500

    def _send_vault_error(self, exc: vault.VaultError) -> None:
        status_code = self._vault_error_status(exc.code)
        self.server.log(
            "reject",
            f"code={exc.code} status={status_code} method={clean(self.command, 12)} path={self._log_path()}",
        )
        payload: dict[str, Any] = {
            "app": APP,
            "code": exc.code,
            "error": self._t(f"vault.err.{exc.code}"),
            "vault": review_overview.vault_status(),
        }
        if exc.reviews:
            payload["reviews"] = exc.reviews
        self._json(status_code, payload)

    def _vault_write(self, path: str) -> None:
        server = self.server
        body = self._body()
        if "?" in self.path and self.path.partition("?")[2]:
            raise Reject(400, "bad-vault-request", self._t("serve.err.vaultUnlockBody"))
        if path == "/api/vault/unlock":
            if not isinstance(body, dict) or set(body) != {"password"} or not isinstance(body["password"], str):
                raise Reject(400, "bad-vault-unlock", self._t("serve.err.vaultUnlockBody"))
            password = body["password"]
            if not password or "\0" in password:
                raise Reject(400, "invalid-password", self._t("vault.err.invalid-password"))
            with server._vault_unlock_lock:
                remaining = server._vault_throttle.remaining()
                if remaining > 0:
                    seconds = max(1, math.ceil(remaining))
                    self.server.log(
                        "reject",
                        f"code=unlock-rate-limited status=429 method={clean(self.command, 12)} path={self._log_path()}",
                    )
                    self._json(
                        429,
                        {
                            "app": APP,
                            "code": "unlock-rate-limited",
                            "error": self._t("serve.err.vaultUnlockRateLimited", seconds=seconds),
                            "params": {"seconds": seconds},
                            "retryAfter": round(remaining, 3),
                        },
                        extra={"Retry-After": str(seconds)},
                    )
                    return
                try:
                    box = vault.Vault()
                    status = box.unlock(password)
                except vault.VaultError as exc:
                    if exc.code == "wrong-password":
                        delay = server._vault_throttle.record_failure()
                        seconds = max(1, math.ceil(delay))
                        self.server.log(
                            "reject",
                            f"code=wrong-password status=403 method={clean(self.command, 12)} path={self._log_path()}",
                        )
                        self._json(
                            403,
                            {
                                "app": APP,
                                "code": "wrong-password",
                                "error": self._t("vault.err.wrong-password"),
                                "retryAfter": round(delay, 3),
                            },
                            extra={"Retry-After": str(seconds)},
                        )
                        return
                    self._send_vault_error(exc)
                    return
                server._vault_throttle.reset()
                self._json(
                    200,
                    {
                        "app": APP,
                        "vault": {
                            "supported": True,
                            "exists": status.exists,
                            "unlocked": status.unlocked,
                            "state": "unlocked",
                        },
                    },
                )
            return
        if path in ("/api/vault/move-in", "/api/vault/move-out"):
            self._vault_move(path, body)
            return
        # /api/vault/lock（复用 #234 的 vault_reviews.lock，与命令行上锁走同一流程）
        if not isinstance(body, dict) or body:
            raise Reject(400, "bad-vault-lock", self._t("serve.err.vaultLockBody"))
        try:
            box = vault.Vault()
            status = vault_reviews.lock(box)
        except vault.VaultError as exc:
            self._send_vault_error(exc)
            return
        self._json(
            200,
            {
                "app": APP,
                "vault": {
                    "supported": True,
                    "exists": status.exists,
                    "unlocked": status.unlocked,
                    "state": "locked",
                },
            },
        )

    def _vault_move(self, path: str, body: Any) -> None:
        """移进、移出保险箱。目标目录只取自当场的请求；移出要先取得确认凭据，再凭它执行。"""
        import vault_move

        server, out = self.server, path == "/api/vault/move-out"
        fields = {"reviewId", "to"} if out else {"reviewId"}
        if (
            not isinstance(body, dict)
            or set(body) not in ((fields, fields | {"token"}) if out else (fields,))
            or any(not isinstance(value, str) for value in body.values())
            or not ledger.RID.fullmatch(body["reviewId"])
        ):
            raise Reject(400, "bad-vault-move", self._t("serve.err.vaultMoveBody"))
        rid = body["reviewId"]
        try:
            overview_start_target(rid, self._t, under=server.overview_under)
            if not out:
                with server._moves.running() as cancel:
                    moved = vault_move.move_in(rid, cancel=cancel)
                port = moved.previous_port
                self._json(
                    200,
                    {
                        "app": APP,
                        "reviewId": rid,
                        "originals": [str(item) for item in moved.originals],
                        "leftovers": [str(item) for item in moved.leftovers],
                        "changed": [str(item) for item in moved.changed],
                        "previousUrl": f"http://127.0.0.1:{port}/" if port is not None else None,
                    },
                )
                return
            if not Path(body["to"]).expanduser().is_absolute():
                raise vault.VaultError("move-target-invalid")
            _rid, _name, target = vault_move.check_move_out(rid, body["to"])
            if "token" not in body:
                token = server._move_out_confirmations.issue(rid, target)
                self._json(
                    200, {"app": APP, "reviewId": rid, "stage": "confirm", "target": str(target), "token": token}
                )
                return
            if not server._move_out_confirmations.redeem(body["token"], rid, target):
                raise vault.VaultError("move-out-confirm")
            with server._moves.running() as cancel:
                moved = vault_move.move_out(rid, target, cancel=cancel)
        except vault.VaultError as exc:
            self._send_vault_error(exc)
            return
        except (OSError, RuntimeError, ledger.LedgerError):
            self._send_vault_error(vault.VaultError("move-failed"))
            return
        self._json(
            200,
            {
                "app": APP,
                "reviewId": rid,
                "stage": "done",
                "target": str(moved.directory),
                "leftovers": [str(item) for item in moved.leftovers],
                "changed": [str(item) for item in moved.changed],
            },
        )

    def _overview_write(self, path: str) -> None:
        server = self.server
        if path == "/api/overview/start":
            body = self._body()
            if not isinstance(body, dict) or set(body) != {"reviewId"}:
                raise Reject(400, "bad-overview-start", self._t("serve.err.overviewStartBody"))
            result = start_overview_review(
                body["reviewId"], self._t, hook=server.on_handoff, hook_cwd=server.hook_cwd, under=server.overview_under
            )
            self._json(200, {"app": APP, **result})
            return
        if path == "/api/overview/archive":
            body = self._expect_obj(self._body())
            target, archived = body.get("reviewId"), body.get("archived")
            if not isinstance(target, str) or not ledger.RID.fullmatch(target) or not isinstance(archived, bool):
                raise Reject(400, "bad-archive", self._t("serve.err.archivePayload"))
            with vault_reviews.lifecycle_read():
                entry = vault_reviews.get(target)
                if entry is None:
                    raise Reject(404, "archive-unknown", self._t("serve.err.archiveUnknown"))
                if ledger.entry_state(target, entry) != "ok":
                    raise Reject(409, "archive-unavailable", self._t("serve.err.archiveUnavailable"))
                directory = Path(entry["dir"]).resolve()
                _check_overview_under(directory, server.overview_under, self._t)
                review_overview.set_archived(directory, archived)
            self._json(200, {"app": APP, "reviewId": target, "archived": archived})
            return
        if path == "/api/overview/reveal":
            body = self._expect_obj(self._body())
            target = body.get("reviewId")
            if set(body) != {"reviewId"} or not isinstance(target, str) or not ledger.RID.fullmatch(target):
                raise Reject(400, "bad-overview-reveal", self._t("serve.err.revealPayload"))
            entry = ledger.get(target)
            if entry is None:
                raise Reject(404, "overview-review-unknown", self._t("serve.err.overviewStartUnknown"))
            directory = Path(entry["dir"]).resolve()
            _check_overview_under(directory, server.overview_under, self._t)
            if ledger.entry_state(target, entry) != "mismatch":
                raise Reject(409, "overview-reveal-unavailable", self._t("serve.err.revealUnavailable"))
            try:
                if os.name == "nt":
                    os.startfile(str(directory))  # Windows 资源管理器；仅用户显式点击触发
                else:
                    command = ["open" if sys.platform == "darwin" else "xdg-open", str(directory)]
                    child = subprocess.Popen(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    try:
                        exit_code = child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        # 某些 xdg-open 处理程序会在前台继续运行，保留进程并后台回收。
                        threading.Thread(target=child.wait, daemon=True).start()
                        raise
                    if exit_code != 0:
                        raise subprocess.CalledProcessError(exit_code, command)
            except (OSError, subprocess.SubprocessError):
                raise Reject(500, "overview-reveal-failed", self._t("serve.err.revealFailed")) from None
            self._json(200, {"app": APP, "reviewId": target})
            return
        if path == "/api/overview/prune":
            body = self._expect_obj(self._body())
            ids = body.get("reviewIds")
            if (
                set(body) != {"reviewIds", "allStale", "deleteMetadata"}
                or not isinstance(ids, list)
                or any(not isinstance(rid, str) or not ledger.RID.fullmatch(rid) for rid in ids)
                or not isinstance(body["allStale"], bool)
                or not isinstance(body["deleteMetadata"], bool)
                or (body["deleteMetadata"] and not body["allStale"])
            ):
                raise Reject(400, "bad-overview-prune", self._t("serve.err.prunePayload"))
            try:
                result = ledger.prune_stale(
                    all_stale=body["allStale"],
                    under=server.overview_under,
                    review_ids=list(dict.fromkeys(ids)),
                    delete_metadata=body["deleteMetadata"],
                )
            except (ledger.LedgerError, OSError) as error:
                raise Reject(500, "overview-prune-failed", self._t("serve.err.pruneFailed", detail=error)) from None
            self._json(200, {"app": APP, **result})
            return
        # /api/overview/stop
        rid, scope, accept_unconfirmed = _overview_stop_request(self._body(), self._t)
        if scope not in ("workspace", "all"):
            raise Reject(400, "bad-scope", self._t("serve.err.overviewScope"))
        if scope == "workspace":
            raise Reject(400, "bad-scope", self._t("serve.err.overviewScopeHome"))
        target, _entry = overview_start_target(rid, self._t, under=server.overview_under)
        result = review_stop.public_snapshot(
            stop_overview_review(target, rid, self._t, accept_unconfirmed=accept_unconfirmed)
        )
        self._json(200, {"app": APP, "reviewId": rid, "state": result["state"], "stop": result})

    def _expect_obj(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise store.NoteError(self._t("serve.err.notAnObject"))
        return body

    def _save_protection(self, rid: str) -> None:
        body = self._body()
        identity = {"pageId", "clientId"}
        notice = identity | {"changed"}
        receipt = identity | {"stopId", "token", "saved"}
        if (
            not isinstance(body, dict)
            or set(body)
            not in (identity, identity | {"closing"}, notice, notice | {"pageOnly"}, identity | {"drained"}, receipt)
            or any(not isinstance(body[key], str) or not review_save.PAGE_ID.fullmatch(body[key]) for key in identity)
            or ("closing" in body and body["closing"] is not True)
            or ("changed" in body and body["changed"] is not True)
            or ("pageOnly" in body and body["pageOnly"] is not True)
            or (
                "drained" in body
                and (not isinstance(body["drained"], str) or not review_save.PAGE_ID.fullmatch(body["drained"]))
            )
            or (
                set(body) == receipt
                and (
                    not isinstance(body["saved"], bool)
                    or not isinstance(body["stopId"], str)
                    or not isinstance(body["token"], str)
                )
            )
        ):
            raise Reject(400, "bad-save-protection", self._t("serve.err.saveProtectionBody"))
        token = secrets.token_hex(16) if body.get("changed") else None
        try:
            result = self.server.browser_saves.update(rid, self.headers["Origin"].lower(), body, change_token=token)
        except review_save.SaveConflict:
            raise Reject(409, "save-protection-conflict", self._t("serve.err.saveProtectionConflict")) from None
        self._json(
            200,
            {
                "app": APP,
                "reviewId": rid,
                "request": result,
                **({"changeToken": token} if token else {}),
                "active": review_stop.accepts_work(self.server.review_dir),
            },
        )


# ---------- 端口与状态文件 ----------
def probe(port: int, timeout: float = 1.0) -> dict[str, Any] | None:
    """看端口上是否有程序；有则尝试读 /api/health。返回 None 表示端口空闲。"""
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            pass
    except OSError:
        return None
    try:
        c = http.client.HTTPConnection(HOST, port, timeout=timeout)
        c.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{port}"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}") if r.status == 200 else {}
        c.close()
        return data if isinstance(data, dict) and data.get("app") == APP else {"app": "other"}
    except (OSError, ValueError, http.client.HTTPException):
        return {"app": "other"}


def read_status(review_dir: Path) -> dict[str, Any] | None:
    try:
        info = json.loads(ledger.status_file(review_dir).read_text(encoding="utf-8"))
        return info if isinstance(info, dict) else None
    except (OSError, ValueError):
        return None


def write_status(server: ReviewServer) -> None:
    info = {
        "app": APP,
        "version": VERSION,
        "pid": os.getpid(),
        "port": server.port,
        "url": f"http://127.0.0.1:{server.port}/",
        "dir": str(server.review_dir),
        "hook": bool(server.on_handoff),
        "startedAt": store.now_iso(),
    }
    f = ledger.status_file(server.review_dir)
    with ledger.metadata_lock(server.review_dir, exclusive=True):
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(info, ensure_ascii=False, indent=2) + "\n")


def clear_status(review_dir: Path) -> None:
    try:
        with ledger.metadata_lock(review_dir, exclusive=True):
            info = read_status(review_dir)
            if info and info.get("pid") == os.getpid():
                ledger.status_file(review_dir).unlink(missing_ok=True)
    except FileNotFoundError:
        pass  # 审阅目录已删除时与原实现一样无需清理


# ---------- 总览首页宿主：运行状态、实例判定与启动 ----------
def read_home_status() -> dict[str, Any] | None:
    """台账目录里的首页运行状态（pid/端口/宿主标识/启动配置）；读不了返回 None。"""
    try:
        info = json.loads((ledger.home() / OVERVIEW_STATUS_FILE).read_text(encoding="utf-8"))
        return info if isinstance(info, dict) else None
    except (OSError, ValueError):
        return None


def write_home_status(server: ReviewServer, config: dict[str, Any]) -> None:
    # config 的键与运行字段错开（显式端口记 explicitPort，实际端口才叫 port），避免展开覆盖
    info = {
        "app": APP,
        "version": VERSION,
        "hostKind": HOST_KIND_OVERVIEW,
        "hostId": server.home_id,
        **config,
        "pid": os.getpid(),
        "port": server.port,
        "url": f"http://127.0.0.1:{server.port}/",
        "startedAt": store.now_iso(),
    }
    fsutil.atomic_write(
        ledger.home() / OVERVIEW_STATUS_FILE,
        json.dumps(info, ensure_ascii=False, indent=2) + "\n",
        prefix=".overview-home-status-",
    )


def clear_home_status() -> None:
    info = read_home_status()
    if info and info.get("pid") == os.getpid():
        (ledger.home() / OVERVIEW_STATUS_FILE).unlink(missing_ok=True)


def overview_running() -> dict[str, Any] | None:
    """不依赖审阅目录判断总览首页是否在运行：运行状态文件 + pid 探活 + /api/health 宿主核对。

    测试辅助与现有工具共用同一判据；返回运行状态（含本次启动配置），没有运行返回 None。
    """
    info = read_home_status()
    if not info or info.get("hostId") != ledger.overview_host_id():
        return None
    pid, port = info.get("pid"), info.get("port")
    if type(pid) is not int or not ledger.pid_alive(pid):
        return None
    found = probe(port, timeout=0.5) if type(port) is int and 1 <= port <= 65535 else None
    if (
        found
        and found.get("hostKind") == HOST_KIND_OVERVIEW
        and found.get("hostId") == info["hostId"]
        and found.get("pid") == pid
        and found.get("port") == port
    ):
        return {**info, "version": found.get("version"), "url": f"http://127.0.0.1:{port}/"}
    return None


def bind_home(
    port: int, *, home_id: str, debug: bool, on_handoff: list[str] | None, avoid: dict[int, str], under: Path | None
) -> tuple[ReviewServer | None, list[str]]:
    """绑定空闲地址。实例复用统一由当前台账的运行状态与健康检查决定。"""
    notes: list[str] = []
    for p in _candidate_ports(port, PORT_TRIES, avoid):
        if p in avoid:
            notes.append(_reserved_port_message(p, avoid[p]))
            continue
        found = probe(p)
        if found is not None:
            who = (
                T("serve.bind.otherProgram")
                if found.get("app") != APP
                else T(
                    "serve.bind.otherHome" if found.get("hostKind") == HOST_KIND_OVERVIEW else "serve.bind.otherReview"
                )
            )
            notes.append(T("serve.bind.busy", port=p, who=who))
            continue
        try:
            return ReviewServer(
                None,
                p,
                debug=debug,
                on_handoff=on_handoff,
                overview_under=under,
                home_id=home_id,
                locale=i18n.current_locale(),
            ), notes
        except OSError as e:
            notes.append(T("serve.bind.failed", port=p, detail=e.strerror or e))
    return None, notes


def _overview_config(under: Path | None, port: int | None, on_handoff: list[str] | None) -> dict[str, Any]:
    """实例复用的配置比较：规范化 --under、显式临时端口、默认界面语言、钩子参数与启用钩子时的工作目录。"""
    return {
        "under": str(under.expanduser().resolve()) if under else None,
        "explicitPort": port,
        "locale": i18n.current_locale(),
        "hook": list(on_handoff) if on_handoff else None,
        "hookCwd": os.getcwd() if on_handoff else None,
    }


def _overview_config_diff(existing: dict[str, Any], requested: dict[str, Any]) -> str:
    """差异明细：旗标名两侧通用，非旗标标签走词典；分隔与赋值标点跟随当前语言。"""
    labels = {
        "under": "--under",
        "explicitPort": "--port",
        "locale": "--locale",
        "hook": "--on-handoff",
        "hookCwd": T("serve.overview.diffHookCwd"),
    }
    zh = i18n.current_locale() == "zh-CN"
    sep = "；" if zh else "; "
    assign = "：" if zh else ": "
    return sep.join(
        f"{labels[k]}{assign}{existing.get(k)} → {requested.get(k)}"
        for k in requested
        if existing.get(k) != requested.get(k)
    )


def _reuse_overview_home(running: dict[str, Any], config: dict[str, Any], open_browser: bool) -> int:
    if running.get("version") != VERSION:
        detail = T(
            "serve.stale.detail",
            old=running.get("version") or T("serve.stale.oldWord"),
            port=running["port"],
            pid=running["pid"],
            version=VERSION,
        )
        print(T("serve.serve.stale", detail=detail), file=sys.stderr)
        return 6
    existing = {k: running.get(k) for k in config}
    if existing != config:
        detail = _overview_config_diff(existing, config)
        print(T("serve.overview.configConflict", url=running.get("url"), detail=detail), file=sys.stderr)
        return 2
    print(T("serve.overview.reused", url=running.get("url")))
    if open_browser:
        webbrowser.open(running.get("url"))
    return 0


def _prepare_overview_home(
    under: Path | None, port: int | None, debug: bool, on_handoff: list[str] | None, config: dict[str, Any]
) -> tuple[ReviewServer, str] | int:
    """持首页启动锁构建页面、决定地址、绑定并写运行状态。"""
    import build_viewer

    home_id = ledger.overview_host_id()
    build_viewer.build_overview_home(ledger.home(), host_id=home_id, locale=i18n.current_locale())
    owned = ledger.overview_reserved_port()
    # 首页有权用自己的保留地址，避让清单只含审阅专属端口
    avoid = {pt: k for pt, k in _others_ports(None).items() if k != HOST_KIND_OVERVIEW}
    first = port
    if port is None:
        if owned is not None and owned not in avoid:
            first = owned
        elif owned is not None:
            # 旧副本已把同号端口登记成审阅专属地址：当次顺延并告警，双方记录都保留
            print(T("serve.overview.portConflict", port=owned, rid=avoid[owned][:8]), file=sys.stderr)
            first = None
        else:
            reserved = ledger.assign_overview_port(is_free=lambda p: probe(p, timeout=0.5) is None)
            if reserved is None:
                print(T("serve.overview.noPort"), file=sys.stderr)
                return 3
            print(T("serve.overview.portOwned", port=reserved), file=sys.stderr)
            first, owned = reserved, reserved
    with _port_binding_reservations() as pool:
        avoid.update(dict.fromkeys(pool, VAULT_PORT_OWNER))
        server, trail = bind_home(
            first if first is not None else DEFAULT_PORT,
            home_id=home_id,
            debug=debug,
            on_handoff=on_handoff,
            avoid=avoid,
            under=under,
        )
    for t in trail:
        print(T("serve.port.trail", detail=t), file=sys.stderr)
    if server is None:
        print(T("serve.overview.noPortFree", first=first), file=sys.stderr)
        return 3
    url = f"http://127.0.0.1:{server.port}/"
    if port is not None:
        # 显式 --port 只影响当次地址：保留记录不动，下次无显式端口仍回到保留地址
        if owned is not None:
            print(T("serve.overview.portExplicit", port=server.port, owned=owned), file=sys.stderr)
    elif owned is not None and server.port != owned:
        print(T("serve.overview.portOccupied", port=owned, port2=server.port), file=sys.stderr)
    try:
        write_home_status(server, config)
    except BaseException:
        server.server_close()
        raise
    return (server, url)


@contextlib.contextmanager
def _windows_stop_event(server: ReviewServer):
    """Windows 下创建进程专属停止事件，让已核验身份的停止命令触发优雅退出并清理状态文件。"""
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateEventW(None, True, False, f"Local\\ae-stop-{os.getpid()}")
    if not handle:
        yield
        return
    done = threading.Event()

    def watch() -> None:
        while not done.is_set():
            if kernel32.WaitForSingleObject(handle, 200) == 0:
                server.shutdown()
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=1.0)
        kernel32.CloseHandle(handle)


def _serve_overview_home(server: ReviewServer, url: str, on_handoff: list[str] | None, open_browser: bool) -> int:
    """前台跑到 Ctrl+C / SIGTERM，关闭监听后清理运行状态。"""
    try:

        def _term(*_a: Any) -> None:
            raise KeyboardInterrupt

        for sig_name in ("SIGTERM", "SIGBREAK"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                signal.signal(sig, _term)
        server.log("info", f"启动 {APP} {VERSION}：{url} 托管总览首页（pid {os.getpid()}）")
        print(
            T("serve.overview.ready", url=url)
            + (T("serve.serve.hookLine", command=fsutil.join_cli(on_handoff)) if on_handoff else "")
            + T("serve.overview.stopHint"),
            flush=True,
        )
        if open_browser:
            threading.Timer(0.3, webbrowser.open, args=(url,)).start()
        with _windows_stop_event(server):
            server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):  # 等移动回滚期间，再次中断也不提前退出
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                signal.signal(sig, signal.SIG_IGN)
        server._moves.close(MOVE_ROLLBACK_WAIT)
        server.log("info", T("serve.serve.stoppedLog"))
        server.server_close()
        clear_home_status()
    return 0


def overview_home(
    under: Path | None,
    port: int | None,
    open_browser: bool,
    debug: bool,
    on_handoff: list[str] | None,
    locale: str | None,
) -> int:
    """总览首页：无审阅目录的宿主，列出本机（或 --under 目录下）的审阅，占一个台账保留端口。"""
    set_locale(locale or cli_locale(None))
    if under is not None and fsutil.is_unc_or_device_path(under, allow_local_extended=True):
        raise SystemExit(T("serve.msg.error", detail=f"Unsupported UNC or device path: {under}"))
    # 总览配置会持久化到卷外。只允许它引用普通路径，避免保存隐私审阅名和目录。
    try:
        if (under is not None and vault.contains_path(under)) or (on_handoff and vault.contains_path(Path.cwd())):
            raise vault.VaultError("unsafe-path")
        for arg in on_handoff or ():
            # 钩子可以是程序路径、位置参数或 --file=路径，均会随配置保存和回显。
            candidate = arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
            if str(vault.mount_path()) in arg or (os.sep in candidate and vault.contains_path(Path(candidate))):
                raise vault.VaultError("unsafe-path")
    except vault.VaultError as exc:
        print(f"{exc.code}: {exc.message()}", file=sys.stderr)
        return 2
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(ledger.update_lock())  # 运行期间沿用服务的更新锁，技能更新可识别该占用
        except OSError:
            print(T("serve.serve.updateLockUnavailable"), file=sys.stderr)
        try:
            source = Path(__file__).resolve().read_text(encoding="utf-8")
            match = re.search(r'^VERSION = "([^"]+)"', source, re.M)
            if match is None or match.group(1) != VERSION:
                print(T("serve.serve.updateRestart"), file=sys.stderr)
                return 6
        except OSError:
            print(T("serve.serve.updateRestart"), file=sys.stderr)
            return 6
        config = _overview_config(under, port, on_handoff)
        lock = ledger.ensure_home() / OVERVIEW_START_LOCK_FILE
        deadline = time.monotonic() + 20
        # 启动者整个监听期间持锁。后来者能核对健康响应就复用，否则等就绪或等到锁释放再启动。
        while True:
            running = overview_running()
            if running is not None:
                return _reuse_overview_home(running, config, open_browser)
            try:
                stack.enter_context(fsutil.flocked(lock, exclusive=True, nonblocking=True))
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    print(T("serve.overview.startupBusy"), file=sys.stderr)
                    return 3
                time.sleep(min(0.05, remaining))
            else:
                break
        try:
            outcome = _prepare_overview_home(under, port, debug, on_handoff, config)
        except vault.VaultError as exc:
            print(exc.message(), file=sys.stderr)
            return 2
        if isinstance(outcome, int):
            return outcome
        server, url = outcome
        return _serve_overview_home(server, url, on_handoff, open_browser)


def same_dir(found: dict[str, Any], review_dir: Path) -> bool:
    try:
        directory = found.get("dir")
        return (
            found.get("app") == APP
            and isinstance(directory, str)
            and bool(directory)
            and Path(directory).resolve() == review_dir.resolve()
        )
    except (OSError, TypeError):
        return False


def _check_overview_under(directory: Path, under: Path | None, translate: Any) -> None:
    if under is not None and not directory.is_relative_to(under):
        raise Reject(404, "overview-review-out-of-scope", translate("serve.err.overviewTargetScope", under=str(under)))


def overview_start_target(rid: Any, translate: Any, *, under: Path | None = None) -> tuple[Path, dict[str, Any]]:
    """只按完整台账标识找目标；路径和目录中的身份必须仍然有效。"""
    if not isinstance(rid, str) or not ledger.RID.fullmatch(rid):
        raise Reject(400, "bad-overview-start", translate("serve.err.overviewStartBody"))
    entry = vault_reviews.get(rid)
    if entry is None:
        raise Reject(404, "overview-review-unknown", translate("serve.err.overviewStartUnknown"))
    directory = Path(entry["dir"]).resolve()
    if ledger.entry_state(rid, entry) != "ok" or not (directory / "index.html").is_file():
        raise Reject(409, "overview-review-invalid", translate("serve.err.overviewStartInvalid"))
    _check_overview_under(directory, under, translate)
    return directory, entry


def overview_health(found: dict[str, Any] | None, rid: str, directory: Path, port: int) -> bool:
    return bool(found and same_dir(found, directory) and found.get("reviewId") == rid and found.get("port") == port)


def _choice_body(choice):
    if choice is None:
        return {}
    return {"saveDecision" if isinstance(choice, dict) else "acceptUnconfirmed": choice}


def _save_choice(body, field, translate):
    if "saveDecision" in body:
        choice = body["saveDecision"]
        if (
            field not in body
            and isinstance(choice, dict)
            and set(choice) == {"kind", "count", "revision"}
            and choice["kind"] in ("history", "silent")
            and all(type(choice[k]) is int and choice[k] > 0 for k in ("count", "revision"))
        ):
            return choice
    elif field not in body or (type(body[field]) is int and body[field] > 0):
        return body.get(field)
    raise Reject(400, "bad-request", translate("serve.err.badStopAccept"))


def _silent_count(save):
    count = save.get("silent")
    if (
        save.get("error") == "save-protection-unconfirmed"
        and count == save.get("unconfirmed")
        and save.get("changed") == 0
    ):
        return count
    return None


def _matches_save_choice(state, choice):
    save = state["components"]["save"]
    if (
        state["state"] != "incomplete"
        or save.get("error") != "save-protection-unconfirmed"
        or choice["revision"] != state.get("revision")
    ):
        return False
    if choice["kind"] == "history":
        return choice["count"] == save.get("clearable")
    return choice["count"] == _silent_count(save)


def _overview_stop_request(body: Any, translate: Any) -> tuple[str, str, int | dict | None]:
    if (
        not isinstance(body, dict)
        or not {"reviewId", "scope"} <= set(body) <= {"reviewId", "scope", "acceptUnconfirmedSaves", "saveDecision"}
        or not isinstance(body["reviewId"], str)
        or not ledger.RID.fullmatch(body["reviewId"])
    ):
        raise Reject(400, "bad-overview-stop", translate("serve.err.overviewStopBody"))
    return body["reviewId"], body["scope"], _save_choice(body, "acceptUnconfirmedSaves", translate)


def stop_overview_review(
    directory: Path, rid: str, translate: Any, *, accept_unconfirmed: int | dict | None = None
) -> dict[str, Any]:
    """Only dispatch to the live service verified for this ledger entry."""
    deadline = time.monotonic() + 10.0
    state = review_stop.load(directory)
    if state["reviewId"] != rid:
        raise Reject(409, "overview-review-invalid", translate("serve.err.overviewStartInvalid"))
    if state["state"] == "stopped":
        return state

    def unconfirmed(component: str, code: str) -> dict[str, Any]:
        return {
            **state,
            "state": "incomplete",
            "components": {
                **state["components"],
                component: {"state": "incomplete", "error": code},
            },
            "incompleteReasons": {**state.get("incompleteReasons", {}), component: code},
        }

    info = read_status(directory) or {}
    port, pid = info.get("port"), info.get("pid")
    if type(pid) is not int or not ledger.pid_alive(pid):
        if state["state"] == "active":
            raise Reject(409, "overview-review-not-running", translate("serve.err.overviewStopNotRunning"))
        return unconfirmed("http", "http-status-unconfirmed")
    found = probe(port, timeout=0.5) if type(port) is int and 1024 <= port <= 65535 else None
    if not overview_health(found, rid, directory, port) or found.get("pid") != pid:
        return unconfirmed("http", "http-status-unconfirmed")
    features = found.get("features")
    required = ("stop-review", "stop-review-status", "stop-save-protection")
    if not isinstance(features, list) or not all(name in features for name in required):
        return unconfirmed("http", "upgrade-required")
    if state["state"] == "stopping":
        state = review_stop.status(directory)
        if state["state"] == "stopping":
            return state
    state = _request_live_review_stop(
        directory, port, state, deadline, wait_for_exit=True, accept_unconfirmed=accept_unconfirmed
    )
    if state["state"] == "active":
        return unconfirmed("http", "stop-status-unconfirmed")
    return state


def _review_request(port: int, rid: str, path: str, body: dict[str, Any], timeout: float):
    headers = {
        "Host": f"127.0.0.1:{port}",
        "Origin": f"http://127.0.0.1:{port}",
        "Content-Type": "application/json",
        "X-AE-Review": rid,
    }
    return _req(port, "POST", path, headers, body, timeout=timeout)


def resume_running_review(directory: Path, rid: str, port: int, found: dict[str, Any], timeout: float = 6.0) -> bool:
    if not overview_health(found, rid, directory, port):
        return False
    if "resume-review" not in (found.get("features") or []):
        return review_stop.accepts_work(directory)
    try:
        code, _, raw = _review_request(port, rid, "/api/server/resume", {}, timeout)
        result = json.loads(raw)
        return code == 200 and result.get("app") == APP and result.get("reviewId") == rid
    except (OSError, ValueError, http.client.HTTPException):
        return False


def stop_overview_child(child: subprocess.Popen) -> None:
    """失败只回收本次 Popen 持有的进程，从不按状态文件 PID 停服务。"""
    if child.poll() is None:
        child.terminate()
    try:
        child.wait(timeout=1)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def _binding_conflicts_with_hook(directory: Path) -> bool:
    """已保存的接收方绑定与自定义钩子互斥（wakeup.hook_command 的同一规则）；绑定存在但核对失败时同样拒绝。"""
    try:
        return wakeup.load_binding(directory) is not None
    except (OSError, ValueError, KeyError, TypeError):
        return True


def _overview_start_result(
    directory: Path, rid: str, url: str, *, health: dict[str, Any], hook_not_applied: bool = False
) -> dict[str, Any]:
    """启动结果的公开字段：地址、该服务实际加载的接收方式、可复制的等待命令与一次性的提示键。

    用实际服务的健康响应，兼容还没有 customHook 字段的旧副本。
    只含公开接收方字段，不回显钩子命令、工作目录、套接字地址或启动日志。
    """
    receiver = health.get("agentDelivery")
    if not isinstance(receiver, dict):
        receiver = wakeup.public_status(directory)
    hook_configured = health.get("customHook")
    if not isinstance(hook_configured, bool):
        active_receiver = health.get("receiver")
        adapter = active_receiver.get("adapter") if isinstance(active_receiver, dict) else receiver.get("adapter")
        hook_configured = bool(health.get("hook")) and adapter != "codex-desktop"
    if hook_not_applied:
        note = "hook-not-applied"
    elif not hook_configured and receiver.get("state") == "unconfigured":
        note = "no-receiver"
    else:
        note = None
    return {
        "url": url,
        "agentDelivery": receiver,
        "waitCommand": review_overview.wait_command(rid, hook=hook_configured, receiver=receiver),
        "hookConfigured": hook_configured,
        "note": note,
    }


def start_overview_review(
    rid: Any, translate: Any, hook: list[str] | None = None, hook_cwd: str | None = None, *, under: Path | None = None
) -> dict[str, Any]:
    """代启动一份台账审阅，返回公开的启动结果。

    hook：启动本服务的命令行解析后的钩子参数（只来自首页启动命令，绝不来自 HTTP），
    只在新建服务时继承；复用已在运行的服务时不替换进程，结果里以 note=hook-not-applied 提示。
    """
    deadline = time.monotonic() + 5
    # 每份审阅一把启动锁，跨托管服务串行化；不能持台账写锁等子进程登记。
    try:
        with vault_reviews.lifecycle_read():
            directory, _ = overview_start_target(rid, translate, under=under)
            root = vault_reviews.review_root(directory) or ledger.home()
            with fsutil.flocked(root / f".overview-start.{rid}.lock", exclusive=True, nofollow=True, deadline=deadline):
                return _start_overview_review_locked(rid, translate, deadline, hook, hook_cwd, under=under)
    except ledger.VaultPortsUnavailable:
        raise Reject(409, "vault-ports-exhausted", translate("vault.err.review-ports-exhausted")) from None
    except (OSError, ledger.LedgerError, vault.VaultError):
        raise Reject(503, "overview-start-failed", translate("serve.err.overviewStartFailed")) from None


def _start_overview_review_locked(
    rid: str,
    translate: Any,
    deadline: float,
    hook: list[str] | None = None,
    hook_cwd: str | None = None,
    *,
    under: Path | None = None,
) -> dict[str, Any]:
    directory, entry = overview_start_target(rid, translate, under=under)
    # 状态文件只提供候选端口；旧版服务也要实际核对健康响应中的身份。
    info = read_status(directory) or {}
    candidates = (entry.get("port"), info.get("port"))
    for port in candidates:
        if isinstance(port, int) and not isinstance(port, bool) and 1024 <= port <= 65535:
            found = probe(port, timeout=0.2)
            if overview_health(found, rid, directory, port):
                if resume_running_review(directory, rid, port, found, max(0.1, review_stop.remaining(deadline))):
                    return _overview_start_result(
                        directory, rid, f"http://127.0.0.1:{port}/", health=found, hook_not_applied=hook is not None
                    )
                if probe(port, timeout=0.2) is not None:
                    raise Reject(503, "overview-start-failed", translate("serve.err.resumeFailed"))
    if hook is not None and _binding_conflicts_with_hook(directory):
        raise Reject(409, "overview-hook-conflict", translate("serve.err.overviewHookConflict"))
    root = vault_reviews.review_root(directory)
    port = ledger.assign_port(
        rid,
        directory,
        is_free=lambda candidate: probe(candidate, timeout=0.2) is None,
        root=root,
        port_pool=ledger.vault_port_range() if root is not None else None,
    )
    if probe(port, timeout=0.2) is not None:
        raise Reject(409, "overview-port-busy", translate("serve.err.overviewStartBusy"))
    if time.monotonic() >= deadline:
        raise Reject(503, "overview-start-failed", translate("serve.err.overviewStartFailed"))
    child = None
    ready = False
    try:
        command = [sys.executable, str(Path(__file__).resolve()), str(directory), "--no-open", "--overview-start", rid]
        if under is not None:
            command += ["--overview-under", str(under)]
        if hook is not None:
            # 解析后的钩子参数按当前平台规则拼回一个参数交给子进程（不经 shell）；子进程 parse_hook 拆回同一列表
            command += ["--on-handoff", fsutil.join_cli(hook)]
            if hook_cwd:
                command += ["--overview-hook-cwd", os.path.abspath(hook_cwd)]
        child = subprocess.Popen(
            command,
            cwd=str(directory if root is None else ledger.home()),
            stdin=subprocess.DEVNULL,
            env={**os.environ, "AE_HOME": str(ledger.home())},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        while time.monotonic() < deadline:
            found = probe(port, timeout=0.2)
            if overview_health(found, rid, directory, port):
                if found.get("pid") != child.pid:
                    stop_overview_child(child)
                    if not resume_running_review(
                        directory, rid, port, found, max(0.1, review_stop.remaining(deadline))
                    ):
                        raise Reject(503, "overview-start-failed", translate("serve.err.resumeFailed"))
                    return _overview_start_result(
                        directory, rid, f"http://127.0.0.1:{port}/", health=found, hook_not_applied=hook is not None
                    )
                threading.Thread(target=child.wait, daemon=True).start()
                ready = True
                return _overview_start_result(directory, rid, f"http://127.0.0.1:{port}/", health=found)
            if child.poll() is not None:
                break
            time.sleep(0.05)
        raise Reject(503, "overview-start-failed", translate("serve.err.overviewStartFailed"))
    except OSError:
        raise Reject(503, "overview-start-failed", translate("serve.err.overviewStartFailed")) from None
    finally:
        if child is not None and not ready:
            stop_overview_child(child)


def bind(
    review_dir: Path,
    port: int,
    debug: bool,
    tries: int = PORT_TRIES,
    on_handoff: list[str] | None = None,
    avoid: dict[int, str] | None = None,
    locale: str | None = None,
    hook_cwd: str | None = None,
    allowed_ports: range | None = None,
) -> tuple[ReviewServer | None, str | None, list[str]]:
    """返回 (服务, 已在运行的 URL, 过程记录)。本目录已有旧版本服务在跑时抛 StaleServer（不静默复用）。

    avoid：别的审阅的专属端口（端口 → 标识）。顺延时跳过它们，免得占了别人的地址。
    """
    avoid = avoid or {}
    notes: list[str] = []

    def check_version(found: dict[str, Any], p: int) -> None:
        if found.get("version") != VERSION:
            raise StaleServer(
                T(
                    "serve.stale.detail",
                    old=found.get("version") or T("serve.stale.oldWord"),
                    port=p,
                    pid=found.get("pid"),
                    version=VERSION,
                )
            )

    info = read_status(review_dir)
    if (
        info
        and ledger.pid_alive(int(info.get("pid") or 0))
        and info.get("port")
        and (allowed_ports is None or info["port"] in allowed_ports)
    ):
        found = probe(int(info["port"]))
        if found and same_dir(found, review_dir):
            check_version(found, int(info["port"]))
            notes.append(T("serve.bind.runningHere", port=info["port"], pid=info.get("pid")))
            return None, f"http://127.0.0.1:{info['port']}/", notes
    candidates = (
        [p for p in (port, *(x for x in allowed_ports if x != port)) if p in allowed_ports][:tries]
        if allowed_ports
        else _candidate_ports(port, tries, avoid)
    )
    for p in candidates:
        if p in avoid:
            notes.append(_reserved_port_message(p, avoid[p]))
            continue
        found = probe(p)
        if found is not None:
            if same_dir(found, review_dir):
                check_version(found, p)
                notes.append(T("serve.bind.runningThere", port=p, pid=found.get("pid")))
                return None, f"http://127.0.0.1:{p}/", notes
            who = T("serve.bind.otherReview") if found.get("app") == APP else T("serve.bind.otherProgram")
            notes.append(T("serve.bind.busy", port=p, who=who))
            continue
        try:
            return (
                ReviewServer(
                    review_dir,
                    p,
                    debug=debug,
                    on_handoff=on_handoff,
                    locale=locale or i18n.current_locale(),
                    hook_cwd=hook_cwd,
                ),
                None,
                notes,
            )
        except OSError as e:
            notes.append(T("serve.bind.failed", port=p, detail=e.strerror or e))
    return None, None, notes


def parse_hook(cmd: str | None) -> list[str] | None:
    """--on-handoff 的命令按 shell 规则拆分但不经 shell 执行；找不到可执行文件就报错。"""
    if not cmd:
        return None
    try:
        argv = fsutil.split_cli(cmd)
    except ValueError as e:
        raise SystemExit(T("serve.err.hookSyntax", detail=e)) from None
    if not argv:
        return None
    exe = argv[0]
    full = shutil.which(exe)
    if not full or os.path.isdir(full) or (not fsutil.is_windows() and not os.access(full, os.X_OK)):
        raise SystemExit(T("serve.err.hookMissing", command=exe))
    # 相对 PATH 也可能找到相对路径。固定可执行文件，其他参数仍按钩子的工作目录解析。
    return [os.path.abspath(full), *argv[1:]]


class ClaimRefused(Exception):
    """--claim-port 不成立（端口归别的审阅、范围不对、台账不可用）：不启动，免得占了别人的地址。"""


def _reserved_port_message(port: int, owner: str) -> str:
    if owner == VAULT_PORT_OWNER:
        return T("vault.err.reserved-port", port=port)
    if owner == HOST_KIND_OVERVIEW:
        return T("serve.bind.skipReservedHome", port=port)
    return T("serve.bind.skipReserved", port=port, rid=owner[:8])


def _candidate_ports(port: int, tries: int, avoid: dict[int, str]):
    """Skip the entire vault reservation without using up the ordinary fallback attempts."""
    for candidate in range(port, 65536):
        if tries == 0:
            break
        yield candidate
        if avoid.get(candidate) != VAULT_PORT_OWNER:
            tries -= 1


@contextlib.contextmanager
def _port_binding_reservations():
    with contextlib.ExitStack() as stack:
        try:
            pool = stack.enter_context(ledger.port_binding_reservations())
        except (ledger.LedgerError, OSError):
            if vault.has_artifacts():
                raise vault.VaultError("operation-failed") from None
            pool = range(0)
        yield pool


def _others_ports(rid: str | None, *, root: Path | None = None) -> dict[int, str]:
    """别的审阅的专属端口与首页保留端口（台账读不了就只能空着）。复制来的副本连原审阅（同一标识）的端口也要避开，所以 rid 传 None。"""
    try:
        owners = ledger.owners(root=root)
        if root is not None:
            return {pt: k for pt, k in owners.items() if k != rid}
        for port in ledger.vault_port_range():
            owners[port] = VAULT_PORT_OWNER
        reserved = ledger.overview_reserved_port()
        # 旧副本的同号登记优先于首页保留记录，当前审阅拥有该端口时也一样。
        if reserved is not None:
            owners.setdefault(reserved, HOST_KIND_OVERVIEW)
        return {pt: k for pt, k in owners.items() if k != rid}
    except (ledger.LedgerError, OSError):
        if root is not None or vault.has_artifacts():
            raise vault.VaultError("operation-failed") from None
        return {}


def plan_port(
    review_dir: Path, rid: str | None, port: int | None, claim: int | None, *, root: Path | None = None
) -> tuple[int, int | None, dict[int, str]]:
    """决定本次先试哪个端口。返回 (首选端口, 专属端口, 要避开的别人的专属端口)。

    - 不传 --port：用专属端口；还没有就分配（已在运行的认领当前端口，否则从 8765 起挑没人认领、此刻空闲的最小端口）；
    - --port N：本次临时用 N（被占就顺延），专属端口不变；
    - --claim-port N：把专属端口改成 N 再启动；不成立就抛 ClaimRefused，不启动。
    分不到专属端口时（旧版目录没有标识、复制来的副本、台账不可用、端口都被认领）退回旧做法：从 --port 或 8765 起顺延，
    但仍避开台账里别人的专属端口，只给警告。
    """
    fallback = port or DEFAULT_PORT
    pool = ledger.vault_port_range() if root is not None else None
    if pool is not None:
        if not rid:
            raise vault.VaultError("invalid-review")
        if not pool or (port is not None and port not in pool):
            raise vault.VaultError("invalid-review-port")
    if claim and not rid:
        raise ClaimRefused(T("serve.port.claimNoRid"))
    if not rid:
        print(T("serve.port.noRid"), file=sys.stderr)
        return fallback, None, _others_ports(None)
    if root is not None:
        try:
            already_registered = ledger.get(rid, root=root) is not None
        except (ledger.LedgerError, OSError):
            raise vault.VaultError("operation-failed") from None
        if not already_registered:
            vault_reviews.require_materials(review_dir)
    if claim:
        try:
            ledger.claim_port(rid, review_dir, claim, root=root, port_pool=pool)
        except (ledger.LedgerError, OSError) as e:
            raise ClaimRefused(str(e)) from None
        print(T("serve.port.claimed", port=claim), file=sys.stderr)
    try:
        ledger.register(rid, review_dir, root=root)
        owned = (ledger.get(rid, root=root) or {}).get("port")
        if owned and pool is not None and owned not in pool:
            raise vault.VaultError("invalid-review-port")
        if not owned:
            info = read_status(review_dir)
            running = (
                int(info["port"]) if info and info.get("port") and ledger.pid_alive(int(info.get("pid") or 0)) else None
            )

            def free(p: int) -> bool:
                found = probe(p, timeout=0.5)
                return found is None or same_dir(found, review_dir)

            owned = ledger.assign_port(rid, review_dir, prefer=running, is_free=free, root=root, port_pool=pool)
            print(T("serve.port.owned", port=owned), file=sys.stderr)
    except ledger.VaultPortsUnavailable:
        raise vault.VaultError("review-ports-exhausted") from None
    except ledger.CopiedDir as e:
        if root is not None:
            raise ClaimRefused(str(e)) from None
        print(T("serve.port.copied", detail=e, port=fallback), file=sys.stderr)
        return fallback, None, _others_ports(None)
    except (ledger.LedgerError, OSError) as e:
        if root is not None:
            raise vault.VaultError("operation-failed") from None
        print(T("serve.port.fallback", detail=e, port=fallback), file=sys.stderr)
        return fallback, None, _others_ports(rid)
    return (port if port else owned), owned, _others_ports(rid, root=root)


def serve(
    review_dir: Path,
    port: int | None,
    open_browser: bool,
    debug: bool,
    on_handoff: list[str] | None = None,
    claim: int | None = None,
    locale: str | None = None,
    overview_start: str | None = None,
    hook_cwd: str | None = None,
    overview_under: Path | None = None,
) -> int:
    if fsutil.is_unc_or_device_path(review_dir, allow_local_extended=True):
        raise SystemExit(T("serve.msg.error", detail=f"Unsupported UNC or device path: {review_dir}"))
    if overview_under is not None and fsutil.is_unc_or_device_path(overview_under, allow_local_extended=True):
        raise SystemExit(T("serve.msg.error", detail=f"Unsupported UNC or device path: {overview_under}"))
    set_locale(locale or cli_locale(None, review_dir))
    # 启动期间和整个服务生命周期持共享锁；更新只在没有服务时原子切换。
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(ledger.update_lock())
        except OSError:
            # 台账位置不可用时仍允许审阅；更新器遇到同一错误时会拒绝切换。
            print(T("serve.serve.updateLockUnavailable"), file=sys.stderr)
        try:
            source = Path(__file__).resolve().read_text(encoding="utf-8")
            match = re.search(r'^VERSION = "([^"]+)"', source, re.M)
            if match is None or match.group(1) != VERSION:
                print(T("serve.serve.updateRestart"), file=sys.stderr)
                return 6
        except OSError:
            print(T("serve.serve.updateRestart"), file=sys.stderr)
            return 6
        try:
            with contextlib.ExitStack() as startup:
                root = startup.enter_context(vault_reviews.operation(review_dir))
                return _serve_locked(
                    review_dir,
                    port,
                    open_browser,
                    debug,
                    on_handoff,
                    claim,
                    locale,
                    overview_start,
                    hook_cwd,
                    overview_under,
                    startup=startup,
                    lifetime=stack,
                    root=root,
                )
        except vault.VaultError as exc:
            print(f"{exc.code}: {exc.message()}", file=sys.stderr)
            return 2


def _serve_locked(
    review_dir: Path,
    port: int | None,
    open_browser: bool,
    debug: bool,
    on_handoff: list[str] | None = None,
    claim: int | None = None,
    locale: str | None = None,
    overview_start: str | None = None,
    hook_cwd: str | None = None,
    overview_under: Path | None = None,
    *,
    startup: contextlib.ExitStack,
    lifetime: contextlib.ExitStack,
    root: Path | None,
) -> int:
    review_dir = review_dir.resolve()
    set_locale(locale or cli_locale(None, review_dir))
    if not (review_dir / "index.html").is_file():
        print(T("serve.serve.noIndex", dir=review_dir), file=sys.stderr)
        return 2
    try:
        store.load(review_dir)
    except ValueError as e:
        print(T("serve.serve.badNotes", detail=e), file=sys.stderr)
        return 2
    m = ledger.read_manifest(review_dir)  # 读不了或不是 JSON 对象都返回 {}：不提示复制
    problem = ledger.unsupported_format(m)
    if problem:  # 更高版本的报告格式（如新版 DOCX 元数据）：不启动，免得旧服务读写它
        print(problem, file=sys.stderr)
        return 2
    if overview_start is not None:
        try:
            directory, _entry = overview_start_target(overview_start, T, under=overview_under)
        except (Reject, ledger.LedgerError, OSError):
            print(T("serve.err.overviewStartInvalid"), file=sys.stderr)
            return 2
        if directory != review_dir or m.get("reviewId") != overview_start or port is not None or claim is not None:
            print(T("serve.err.overviewStartInvalid"), file=sys.stderr)
            return 2
    orig = ledger.copied_from(review_dir, m)
    if orig is not None:
        print(T("serve.serve.copiedHint", orig=orig, dir=review_dir), file=sys.stderr)
    rid = m.get("reviewId")
    with review_stop.operation(review_dir) if rid else contextlib.nullcontext():
        if not (review_dir / "index.html").is_file():  # 等锁期间，目录可能已被移进保险箱
            print(T("serve.serve.noIndex", dir=review_dir), file=sys.stderr)
            return 2
        try:
            first, owned, avoid = plan_port(review_dir, rid, port, claim, root=root)
        except ClaimRefused as e:
            print(T("serve.serve.claimRefused", port=claim, detail=e), file=sys.stderr)
            return 2
        if overview_start is not None and (not owned or first != owned):
            print(T("serve.err.overviewStartFailed"), file=sys.stderr)
            return 3
        try:
            with _port_binding_reservations() as vault_ports:
                if root is None:
                    avoid.update(dict.fromkeys(vault_ports, VAULT_PORT_OWNER))
                server, running_url, trail = bind(
                    review_dir,
                    first,
                    debug,
                    tries=1 if overview_start else PORT_TRIES,
                    on_handoff=on_handoff,
                    avoid=avoid,
                    locale=i18n.current_locale(),
                    hook_cwd=hook_cwd,
                    allowed_ports=vault_ports if root is not None else None,
                )
        except StaleServer as e:
            print(T("serve.serve.stale", detail=e), file=sys.stderr)
            return 6
        for t in trail:
            print(T("serve.port.trail", detail=t), file=sys.stderr)
        if overview_start is not None and running_url and running_url != f"http://127.0.0.1:{owned}/":
            print(T("serve.err.overviewStartFailed"), file=sys.stderr)
            return 3
        if not running_url:
            if server is None:
                print(T("serve.serve.noPort", first=first, last=first + PORT_TRIES - 1), file=sys.stderr)
                return 3
            url = f"http://127.0.0.1:{server.port}/"
            if owned and server.port != owned:
                why = (
                    T("serve.serve.whyTemp", port=server.port)
                    if port
                    else T("serve.serve.whyOccupied", owned=owned, port=server.port)
                )
                print(T("serve.serve.tempPortNote", why=why, owned=owned), file=sys.stderr)
            elif not owned and server.port != first:
                print(T("serve.port.firstBusy", first=first, port=server.port), file=sys.stderr)
            if rid:
                if vault.supported():
                    try:
                        lifetime.enter_context(fsutil.flocked(review_dir / vault_reviews.SERVING_LOCK, nofollow=True))
                    except OSError as exc:
                        server.server_close()
                        raise vault.VaultError("operation-failed") from exc
                server.shutdown_complete = threading.Event()
                review_stop.start(review_dir)
                review_stop.configure_hooks(review_dir, bool(server.on_handoff))
            write_status(server)
            server.recover_deliveries()
    if running_url:
        binding = wakeup.load_binding(review_dir)
        running_port = int(running_url.rstrip("/").rsplit(":", 1)[1])
        found = probe(running_port) or {}
        receiver = found.get("receiver") or {}
        needs_restart = receiver.get("state") == "restart-required"
        if binding:
            needs_restart = (
                needs_restart
                or "receiver-binding" not in found.get("features", [])
                or receiver.get("bindingId") != binding["bindingId"]
            )
            if binding["adapter"] == "codex-desktop":
                needs_restart = (
                    needs_restart or "agent-delivery" not in found.get("features", []) or not found.get("hook")
                )
        if needs_restart:
            print(T("serve.serve.agentRestart"), file=sys.stderr)
            return 6
        if rid and not resume_running_review(review_dir, rid, running_port, found):
            print(T("serve.err.resumeFailed"), file=sys.stderr)
            return 6
        _report_listener(review_dir)
        if claim and f":{claim}/" not in running_url:
            print(T("serve.port.claimButRunning", port=claim), file=sys.stderr)
        print(T("serve.serve.running", url=running_url) + (T("serve.serve.runningHookNote") if on_handoff else ""))
        if open_browser:
            webbrowser.open(running_url)
        return 0
    if rid:
        _report_listener(review_dir)
    server.log("info", f"启动 {APP} {VERSION}：{url} 托管 {review_dir}（pid {os.getpid()}）")
    print(
        T("serve.serve.ready", url=url, path=review_dir / store.NOTES_FILE)
        + (T("serve.serve.hookLine", command=fsutil.join_cli(on_handoff)) if on_handoff else "")
        + T("serve.serve.stopHint"),
        flush=True,
    )

    def _term(*_a: Any) -> None:
        raise KeyboardInterrupt

    for sig_name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _term)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, args=(url,)).start()
    try:
        with _windows_stop_event(server):
            startup.close()
            server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        stop_id = server.begin_close()
        server.log("info", T("serve.serve.stoppedLog"))
        try:
            # A coordinated stop already owns the lifecycle lock in the request thread.
            with review_stop.operation(review_dir) if rid and stop_id is None else contextlib.nullcontext():
                server.server_close()
                clear_status(review_dir)
                if stop_id is not None:
                    review_stop.http_stopped(review_dir, stop_id)
        finally:
            if server.shutdown_complete is not None:
                server.shutdown_complete.set()
                server.wait_for_stop_replies()
    return 0


def status(review_dir: Path, locale: str | None = None) -> int:
    """汇总运行状态。只输出计数与本服务写的字段，不回显请求内容（日志里的路径等来自外部，不可信）。"""
    set_locale(locale or cli_locale(None, review_dir))
    review_dir = review_dir.resolve()
    out: dict[str, Any] = {"dir": str(review_dir), "index_html": (review_dir / "index.html").is_file()}
    m = ledger.read_manifest(review_dir)
    out["reviewId"] = m.get("reviewId")
    out["name"] = ledger.review_name(m) or None
    try:
        e = ledger.get(out["reviewId"], root=vault_reviews.review_root(review_dir)) if out["reviewId"] else None
        out["owned_port"] = (e or {}).get("port")
    except (ledger.LedgerError, OSError) as err:
        out["owned_port"] = T("serve.status.ledgerDown", detail=err)
    try:
        doc = store.load(review_dir)
        notes = doc["notes"]
        out["notes"] = {
            "rev": doc.get("rev"),
            "total": len(notes),
            "open": sum(n.get("status", "open") == "open" for n in notes),
            "drafted": sum(n.get("status") == "drafted" for n in notes),
            "resolved": sum(n.get("status") == "resolved" for n in notes),
        }
    except ValueError as e:
        out["notes"] = {"error": T("serve.status.notesBroken", type=type(e).__name__)}
    hs = store.handoff_state(review_dir, full=False)
    latest = hs.get("latest") or {}
    out["handoff"] = {k: hs.get(k) for k in ("pending", "claimed", "drafted", "review", "reviewing")} | {
        "latest": {k: latest.get(k) for k in ("seq", "status", "at", "claimedAt", "doneAt")} if latest else None
    }
    code = 3
    info = read_status(review_dir)
    if info is not None:
        pid = int(info.get("pid") or 0)
        out["status_file"] = {k: info.get(k) for k in ("pid", "port", "url", "startedAt", "version")}
        alive = ledger.pid_alive(pid)
        health = probe(int(info.get("port") or 0)) if info.get("port") else None
        if alive and health and same_dir(health, review_dir) and health.get("pid") == pid:
            out["server"] = T("serve.status.running", url=info.get("url"))
            code = 0
        elif alive:
            out["server"] = T("serve.status.stuck", pid=pid, port=info.get("port"))
            code = 5
        else:
            out["server"] = T("serve.status.stale")
            try:
                with ledger.metadata_lock(review_dir, exclusive=True):
                    if read_status(review_dir) == info:
                        ledger.status_file(review_dir).unlink(missing_ok=True)
            except FileNotFoundError:
                pass  # 读取后目录消失：与 unlink(missing_ok=True) 的旧行为一致
            code = 4
    else:
        out["server"] = T("serve.status.notRunning")
    check_port = out["owned_port"] if isinstance(out.get("owned_port"), int) else DEFAULT_PORT
    found = probe(check_port)
    out["owned_port_now" if isinstance(out.get("owned_port"), int) else "default_port"] = (
        T("serve.status.portIdle")
        if found is None
        else T("serve.status.portSelf")
        if same_dir(found, review_dir)
        else T("serve.status.portOther")
        if found.get("app") == APP
        else T("serve.status.portForeign")
    )
    out["agentDelivery"], out["agent_waiting"] = _receiver_waits(review_dir, m)
    out["listener"] = listener.public_status(review_dir)
    log = review_dir / LOG_FILE
    if log.exists():
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        rejects = Counter(m.group(1) for ln in lines if (m := re.search(r"\[reject\] code=([a-z-]+)", ln)))
        errors = [ln for ln in lines if "[error]" in ln]
        out["log"] = {
            "file": str(log),
            "reject_counts": dict(rejects),
            "errors": len(errors),
            "last_error_at": errors[-1][:19] if errors else None,
            "note": T("serve.status.logNote"),
        }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


# 启动或续接时的监听报告：状态 -> 提示消息
LISTENER_NOTICE = {
    "alive": "serve.listener.alive",
    "legacy-waiter": "serve.listener.legacy",
    "missing": "serve.listener.missing",
    "exited": "serve.listener.exited",
    "stale": "serve.listener.stale",
    "unresponsive": "serve.listener.unresponsive",
    "in-progress": "serve.listener.inProgress",
}


def _report_listener(review_dir: Path) -> None:
    """启动或续接审阅时只报告绑定会话的监听状态，不在服务端拉起 wait。

    服务进程拉起的 wait 唤不醒会话，还会把之后的提交认领进无人读取的输出；按技能流程，绑定会话的 Agent
    在每次开始或继续服务后自己运行 `notes.py ensure-wait` 成为监听者。这里的报告给看得到 stderr 的人：
    检查按绑定自身分类，不依赖服务进程的环境变量；提示的命令带上绑定的 harness 与会话标识，照原样即可
    运行；有待接收的批次或分析轮次时一并说明。只读检查，不清理、不领取。
    """
    try:
        result = listener.inspect(review_dir, check_caller=False)
        if result.get("adapter") != "wait":
            return
        binding = wakeup.load_binding(review_dir)
        command = _ensure_wait_cli(review_dir, binding)
        # 只等批次或只等某一阶段的等待在跑：它接收一部分提交，分析轮次或另一阶段没人领
        limited = result["state"] in listener.RESTORABLE and bool(result["limited"])
        unconfirmed = False
        if result["state"] == "in-progress":
            receiver = wakeup.receiver_status(review_dir, binding=binding)
            if receiver.get("state") == "unconfirmed":
                unconfirmed = True
                command = _confirm_cli(review_dir, binding)
    except Exception as exc:  # 监听检查失败不能拖垮服务启动，但要说明无法确认
        print(T("serve.listener.checkFailed", reason=type(exc).__name__), file=sys.stderr)
        return
    key = (
        "serve.listener.limited"
        if limited
        else "serve.listener.receiptUnconfirmed"
        if unconfirmed
        else LISTENER_NOTICE.get(result["state"])
    )
    if key:
        pids = result["limited"] if limited else result["pids"]
        text = T(key, command=command, pids=", ".join(str(p) for p in pids))
        print(text.lstrip() if unconfirmed else text, file=sys.stderr)
        if result["batch"] == "pending":
            print(T("serve.listener.backlog"), file=sys.stderr)
    if result["limited"] and not limited:  # 监听进程之外，这些等待仍会抢先领取批次
        print(T("serve.listener.limitedAlongside", pids=", ".join(str(p) for p in result["limited"])), file=sys.stderr)
    if result["legacy"] and result["state"] != "legacy-waiter":
        print(T("serve.listener.legacyAlongside", pids=", ".join(map(str, result["legacy"]))), file=sys.stderr)


def _ensure_wait_cli(review_dir: Path, binding: dict[str, Any]) -> str:
    """绑定会话照原样运行的 ensure-wait 命令。解释器写成 python3 / python：带空格的解释器路径要加引号，
    放在行首时 PowerShell 会把它当成表达式，不能直接运行。"""
    return f"{fsutil.python_cli()} {fsutil.join_cli(listener.ensure_command(review_dir, binding)[1:])}"


def _confirm_cli(review_dir: Path, binding: dict[str, Any]) -> str:
    """绑定会话照原样运行的 confirm 命令，参数格式与 _ensure_wait_cli 一致。"""
    identity = wakeup.binding_identity(binding)
    notes_py = str(Path(__file__).resolve().with_name("notes.py"))
    args = [
        notes_py,
        "confirm",
        str(Path(review_dir).resolve()),
        "--harness",
        identity["harness"],
        "--session",
        identity["sessionId"],
    ]
    return f"{fsutil.python_cli()} {fsutil.join_cli(args)}"


# ---------- 审阅台账：list / forget ----------
def _receiver_waits(review_dir: Path, manifest, handoff=None):
    """绑定审阅只报告能接收该会话提交的等待。停止和保险箱仍用全量登记检查进程。"""
    try:
        binding = wakeup.load_binding(review_dir, manifest=manifest)
    except (OSError, ValueError, KeyError) as exc:
        binding = exc
    delivery = wakeup.public_status(review_dir, binding=binding, manifest=manifest, handoff=handoff)
    if binding is None:
        return delivery, read_wait(review_dir)
    if not isinstance(binding, dict) or binding["adapter"] != "wait":
        return delivery, []
    return delivery, [
        mark["stage"]
        for mark in listener.active_waiters(review_dir, binding)
        if isinstance(mark.get("stage"), str) and mark["stage"] in store.CLAIM_STATUSES
    ]


def read_wait(review_dir: Path) -> list[str]:
    """按存活进程列出全部等待阶段，含只读或暂停的进程，供保险箱和未绑定的旧审阅使用。"""
    stages: list[str] = []
    try:
        marks = list(Path(review_dir).glob(ledger.WAIT_PREFIX + "*.json"))
    except OSError:
        return stages
    for f in marks:
        try:
            w = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(w, dict)
            and f.name == ledger.wait_file(review_dir, int(w.get("pid") or 0)).name
            and ledger.pid_alive(int(w.get("pid") or 0))
        ):
            stages.append(str(w.get("stage") or "any"))
    return stages


def review_row(rid: str, e: dict[str, Any]) -> dict[str, Any]:
    """台账里一份审阅的现场状态。审阅名、运行与提交状态都从审阅目录现读。

    同一份 review.json 只读一次：状态判定、审阅名与接收方绑定的校验共用它；待接收 / 待复核计数
    直接用批次记录，不为此加载批注。
    """
    d = Path(e["dir"])
    row: dict[str, Any] = {
        "reviewId": rid,
        "dir": str(d),
        "port": e.get("port"),
        "name": None,
        "state": None,
        "archived": review_overview.is_archived(d),
        "state_id": None,
        "running": None,
        "pending": 0,
        "review": 0,
        "waiting": False,
        "hook": False,
        "unattended": False,
        "agentDelivery": None,
        "receiptConfirmed": None,
    }
    m = ledger.read_manifest(d)
    st = ledger.entry_state(rid, e, m)
    # state 是给脚本读的判定值，恒为中文、不随语言改值；state_id 是语言无关的稳定值；
    # 给人看的那一层由 list_reviews 用 _state_label 按语言显示。
    if st == "missing":
        row["state"], row["state_id"] = "目录不在", "missing"
        return row
    row["name"] = ledger.review_name(m) or None
    if st == "mismatch":
        row["state"] = f"标识不符（目录里现在是 {str(m.get('reviewId') or '无')[:8]}）"
        row["state_id"] = "mismatch"
        return row
    info = read_status(d) or {}
    port, pid = info.get("port"), info.get("pid")
    if type(port) is int and 1024 <= port <= 65535 and type(pid) is int and ledger.pid_alive(pid):
        row["running"] = port
        row["hook"] = bool(info.get("hook"))
        row["state_id"] = "running" if row["running"] == e.get("port") else "running-temp"
        row["state"] = "运行中" if row["running"] == e.get("port") else f"运行中（临时端口 {row['running']}）"
    else:
        row["state"], row["state_id"] = "已停", "stopped"
    stages = []
    try:
        try:
            handoff = store.handoff_load(d)
        except ValueError as exc:  # 批次记录损坏：计数按 0，投递状态按同一降级结果处理
            handoff = exc
        items = handoff["items"] if isinstance(handoff, dict) else []
        row["pending"] = sum(1 for i in items if i.get("status") == "pending")
        row["review"] = sum(1 for i in items if i.get("status") == "review")
        row["processing"] = any(i.get("status") in ("claimed", "reviewing") for i in items)
        # latest 只取 status / seq 两个字段判断回执，与 handoff_state 的 userMessage 归一无关；
        # 将来给这里加字段（或改「最新一条」的取法）时，需重新核对取值口径与回执判定。
        latest = items[-1] if items else {}
        delivery, stages = _receiver_waits(d, m, handoff)
        row["agentDelivery"] = delivery
        event = "review" if latest.get("status") in ("review", "reviewing") else "handoff"
        receiver = delivery.get("receiver") if isinstance(delivery.get("receiver"), dict) else {}
        if receiver.get("state") == "processing" and receiver.get("receipt") == "confirmed":
            row["receiptConfirmed"] = True
        elif (
            not row["processing"]
            and delivery.get("state") == "received"
            and delivery.get("seq") == latest.get("seq")
            and delivery.get("event") == event
        ):
            row["receiptConfirmed"] = True
        # No receipt is unknown, never evidence that a claimed worker is offline.
    except (OSError, ValueError):
        pass
    row["waiting"] = bool(stages)
    # 有提交在等接收，却既没有对应阶段的代理在 wait、也没有钩子：用户点了「交给 Agent」也没人接
    takes_draft = any(x in ("draft", "any") for x in stages)
    takes_review = any(x in ("review", "any") for x in stages)
    row["unattended"] = not row["hook"] and bool(
        (row["pending"] and not takes_draft) or (row["review"] and not takes_review)
    )
    return row


def _print_takeover_gap(row: dict[str, Any]) -> bool:
    """接手未确认或接收不可用时给出可执行的恢复说明；已输出时返回 True，避免 list 重复提示。"""
    delivery = row.get("agentDelivery") or {}
    if not isinstance(delivery, dict):
        return False
    inner = delivery.get("receiver") if isinstance(delivery.get("receiver"), dict) else {}
    state = inner.get("state")
    short = str(row.get("reviewId") or "")[:8]
    review_dir = Path(row["dir"])
    if state == "unconfirmed":
        if inner.get("recovery") == "event-ack":
            print(T("serve.listener.eventAck"))
        else:
            try:
                binding = wakeup.load_binding(review_dir)
            except (OSError, ValueError, KeyError):
                binding = None
            command = (
                _confirm_cli(review_dir, binding)
                if binding and binding.get("adapter") == "wait"
                else f"notes.py confirm {short}"
            )
            print(T("serve.listener.receiptUnconfirmed", command=command))
        return True
    if state == "unavailable" and inner.get("seq") is not None:
        if inner.get("recovery") == "event-bind":
            print(T("serve.listener.eventBind"))
        else:
            print(T("serve.listener.unavailable", command=_unattended_command(review_dir)))
        return True
    return False


def _unattended_command(review_dir: Path) -> str:
    """有提交没人接时提示的命令：等待型绑定由绑定会话运行带绑定身份的 ensure-wait（参数与启动报告相同），其余仍是 wait。"""
    try:
        binding = wakeup.load_binding(review_dir)
    except (OSError, ValueError, KeyError):
        binding = None
    if binding and binding.get("adapter") == "wait":
        return _ensure_wait_cli(review_dir, binding)
    notes_py = str(Path(__file__).resolve().with_name("notes.py"))
    return f"{fsutil.python_cli()} {fsutil.join_cli([notes_py, 'wait', str(review_dir)])}"


def _state_label(r: dict[str, Any]) -> str:
    """状态的人读文案；判定值本身不随语言变。"""
    if r["state_id"] == "missing":
        return T("serve.msg.stateMissing")
    if r["state_id"] == "mismatch":
        rid = str(ledger.read_manifest(Path(r["dir"])).get("reviewId") or "")[:8]
        return T("serve.msg.stateMismatch", id=rid) if rid else T("serve.msg.stateMismatchNoId")
    if r["state_id"] == "running-temp":
        return T("serve.msg.stateRunningTemp", port=r["running"])
    if r["state_id"] == "running":
        return T("serve.msg.stateRunning")
    return T("serve.msg.stateStopped")


def list_reviews(under: Path | None, as_json: bool, locale: str | None = None) -> int:
    set_locale(locale or cli_locale(None))
    if under is not None and fsutil.is_unc_or_device_path(under, allow_local_extended=True):
        print(T("serve.msg.error", detail=f"Unsupported UNC or device path: {under}"), file=sys.stderr)
        return 2
    try:
        with vault_reviews.lifecycle_read():
            items = vault_reviews.entries()
    except (ledger.LedgerError, OSError) as e:
        print(T("serve.msg.error", detail=e), file=sys.stderr)
        return 2
    except vault.VaultError as exc:
        print(f"{exc.code}: {exc.message()}", file=sys.stderr)
        return 2
    root = under.expanduser().resolve() if under else None
    rows = [
        review_row(rid, e)
        for rid, e in items.items()
        if root is None or Path(e["dir"]) == root or root in Path(e["dir"]).parents
    ]
    rows.sort(key=lambda r: (r["port"] or 1 << 20, r["dir"]))
    if as_json:
        print(
            json.dumps(
                {"ledger": str(ledger.home() / ledger.LEDGER_FILE), "reviews": rows}, ensure_ascii=False, indent=2
            )
        )
        return 0
    if not rows:
        print(
            T("serve.msg.listEmpty")
            + (T("serve.msg.listEmptyUnder", root=root) if root else "")
            + T("serve.msg.listAutoRegister")
        )
        return 0
    print(T("serve.msg.listHeader", path=ledger.home() / ledger.LEDGER_FILE, count=len(rows)))
    for r in rows:
        parts = [
            T("serve.msg.pending", count=r["pending"]) if r["pending"] else "",
            T("serve.msg.review", count=r["review"]) if r["review"] else "",
        ]
        sub = T("serve.msg.listSeparator").join(x for x in parts if x) or T("serve.msg.noPending")
        who = (
            T("serve.msg.agentWaiting")
            if r["waiting"]
            else T("serve.msg.hook")
            if r["hook"]
            else T("serve.msg.nobodyWaiting")
        )
        state = _state_label(r)
        if r["archived"]:
            state += " · " + T("serve.msg.archived")
        print(T("serve.msg.reviewHead", rid=r["reviewId"][:8], name=r["name"] or T("serve.msg.unknownName")))
        print(T("serve.msg.reviewLine", port=r["port"] or T("serve.msg.noPort"), state=state, sub=sub, who=who))
        print(T("serve.msg.reviewDir", dir=r["dir"]))
        printed_gap = _print_takeover_gap(r)
        if r["unattended"] and not printed_gap:
            delivery = r["agentDelivery"] or {}
            if delivery.get("state") == "error":
                print(T("serve.listener.receiverError"))
            elif delivery.get("adapter") == "codex-desktop":
                print(T("serve.listener.eventPending"))
            else:
                print(T("serve.msg.unattended", command=_unattended_command(Path(r["dir"]))))
        print()
    stale = [r for r in rows if r["state_id"] in ("missing", "mismatch")]
    if stale:
        print(T("serve.msg.stale", count=len(stale)))
    return 0


def forget(key: str, locale: str | None = None) -> int:
    set_locale(locale or cli_locale(None))
    try:
        rid, e = vault_reviews.forget(key)
    except (ledger.LedgerError, OSError) as err:
        print(T("serve.msg.error", detail=err), file=sys.stderr)
        return 2
    except vault.VaultError as exc:
        print(f"{exc.code}: {exc.message()}", file=sys.stderr)
        return 2
    print(
        T("serve.msg.forgetDone", rid=rid, dir=e["dir"])
        + (T("serve.msg.forgetPort", port=e["port"]) if e.get("port") else "")
        + T("serve.msg.forgetTail")
    )
    return 0


def prune(
    *, all_stale: bool, under: Path | None, delete_metadata: bool, dry_run: bool, locale: str | None = None
) -> int:
    set_locale(locale or cli_locale(None))
    try:
        result = ledger.prune_stale(
            all_stale=all_stale or under is not None, under=under, delete_metadata=delete_metadata, dry_run=dry_run
        )
    except (ledger.LedgerError, OSError) as err:
        print(T("serve.msg.error", detail=err), file=sys.stderr)
        return 2
    rows = result["candidates"] if dry_run else result["removed"]
    print(T("serve.msg.prunePreview" if dry_run else "serve.msg.pruneDone", count=len(rows)))
    for row in rows:
        print(T("serve.msg.pruneRow", rid=row["reviewId"], dir=row["dir"]))
    if result["metadataDeleted"]:
        print(T("serve.msg.pruneMetadataDone", count=len(result["metadataDeleted"])))
    owned = [row for row in result["metadataPreserved"] if row["reason"] == "owned-by-other-review"]
    unconfirmed = [row for row in result["metadataPreserved"] if row["reason"] != "owned-by-other-review"]
    if owned:
        print(T("serve.msg.pruneMetadataPreserved", count=len(owned)))
    if unconfirmed:
        print(T("serve.msg.pruneMetadataProtected", count=len(unconfirmed)))
    if result["skipped"]:
        print(T("serve.msg.pruneSkipped", count=len(result["skipped"])))
    if result["metadataErrors"]:
        print(T("serve.msg.pruneMetadataErrors", count=len(result["metadataErrors"])))
        for row in result["metadataErrors"]:
            print(
                T(
                    "serve.msg.pruneMetadataErrorRow",
                    rid=row["reviewId"],
                    quarantine=row["quarantine"],
                    detail=row["detail"],
                )
            )
        return 1
    return 0


def resolve_arg(arg: str) -> Path:
    """审阅目录参数也接受审阅标识（或至少 4 位的前缀）：从台账里查目录。"""
    try:
        return vault_reviews.resolve_dir(arg)
    except (ledger.LedgerError, OSError) as e:
        raise SystemExit(T("serve.msg.error", detail=e)) from None
    except vault.VaultError as exc:
        raise SystemExit(T("serve.msg.error", detail=exc.message())) from None


# ---------- 自检 ----------
def _req(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str],
    body: Any = None,
    raw: bytes | None = None,
    timeout: float = 3,
) -> tuple[int, dict[str, str], bytes]:
    c = http.client.HTTPConnection(HOST, port, timeout=timeout)
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in headers.items():
        c.putheader(k, v)
    if data is not None and not any(k.lower() == "content-length" for k in headers):
        c.putheader("Content-Length", str(len(data)))
    c.endheaders(data)
    r = c.getresponse()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
    c.close()
    return out


def lan_ip() -> str | None:
    """本机非回环地址（UDP connect 不发包，只用来让系统选出口地址）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


def check(locale: str | None = None) -> int:
    from unittest.mock import patch

    set_locale(locale or cli_locale(None))
    results: list[tuple[bool, str]] = []

    def ok(cond: bool, label: str) -> None:
        results.append((bool(cond), label))

    tmp = Path(tempfile.mkdtemp(prefix="ae-check-"))
    previous_home = os.environ.get("AE_HOME")
    os.environ["AE_HOME"] = str(tmp / "ledger")
    try:
        (tmp / "index.html").write_text(
            "<!doctype html><title>check</title><script>var ok=1</script>ok", encoding="utf-8"
        )
        (tmp / MANIFEST).write_text(
            json.dumps(
                {
                    "reviewId": "checkreview",
                    "pages": [{"n": 1, "key": "synthetic-summary", "title": "合成概要", "stable": True}],
                }
            ),
            encoding="utf-8",
        )
        srv = ReviewServer(tmp, 0, log_to_file=True, locale=i18n.current_locale())
        port = srv.port
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        good = {"Host": f"127.0.0.1:{port}"}
        same = {**good, "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}

        ok(srv.server_address[0] == "127.0.0.1", T("serve.check.loopback", host=srv.server_address[0]))
        ip = lan_ip()
        if ip:
            # 只看能否拿到本服务的应答：代理/TUN 网卡（如 198.18.x.x）可能接受任意 TCP 连接，单测连通会误报
            reached = False
            try:
                c = http.client.HTTPConnection(ip, port, timeout=1.5)
                c.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{port}"})
                r = c.getresponse()
                body = r.read()
                reached = r.status == 200 and APP.encode() in body and str(os.getpid()).encode() in body
                c.close()
            except (OSError, http.client.HTTPException):
                pass
            ok(not reached, T("serve.check.lanUnreachable", ip=ip))
        else:
            results.append((True, T("serve.check.noLan")))
        s, h, b = _req(port, "GET", "/", good)
        ok(s == 200 and b"ok" in b, T("serve.check.indexOpens"))
        csp = h.get("content-security-policy", "")
        ok(
            "'sha256-" in csp and "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0],
            T("serve.check.csp"),
        )
        s, _, _ = _req(port, "GET", "/", {"Host": f"evil.example:{port}"})
        ok(s == 421, T("serve.check.badHost", status=s))
        s, _, _ = _req(port, "GET", "/api/notes", {"Host": f"evil.example:{port}"})
        ok(s == 421, T("serve.check.badHostRead", status=s))
        s, _, _ = _req(port, "GET", "/api/overview?scope=all", {"Host": f"evil.example:{port}"})
        ok(s == 421, T("serve.check.overviewHost", status=s))
        # 新写接口逐项过同一套安全门；被拒请求不能创建或改写状态文件。
        state_paths = [tmp / store.NOTES_FILE, tmp / store.LOG_FILE, tmp / store.HANDOFF_FILE]
        before_finalize = [path.read_bytes() if path.exists() else None for path in state_paths]
        finalize_guards = [
            ({**same, "Host": "evil.example"}, 421, "Host"),
            ({**same, "Origin": "http://evil.example"}, 403, "Origin"),
            ({k: v for k, v in same.items() if k != "Origin"}, 403, "NoOrigin"),
            ({**same, "Content-Type": "text/plain"}, 415, "Content-Type"),
            ({**same, "Sec-Fetch-Site": "cross-site"}, 403, "Sec-Fetch-Site"),
        ]
        for headers, expected, guard in finalize_guards:
            s, h, _ = _req(port, "POST", "/api/handoff/finalize-all", headers, {"batches": []})
            ok(
                s == expected and "access-control-allow-origin" not in h,
                T("serve.check.finalizeAllGuard", guard=guard, status=s),
            )
        ok(
            [path.read_bytes() if path.exists() else None for path in state_paths] == before_finalize,
            T("serve.check.finalizeAllUnchanged"),
        )
        # 在进程边界设置拒绝哨兵：失守也不能真的拉起不应启动的服务。
        start_headers = {**same, "X-AE-Review": "checkreview"}
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected overview child")) as spawned:
            guards = [
                ({**start_headers, "Host": "evil.example"}, 421, "Host"),
                ({**start_headers, "Origin": "http://evil.example"}, 403, "Origin"),
                ({key: value for key, value in start_headers.items() if key != "Origin"}, 403, "NoOrigin"),
                ({**start_headers, "Content-Type": "text/plain"}, 415, "ContentType"),
                ({**start_headers, "Sec-Fetch-Site": "cross-site"}, 403, "CrossSite"),
            ]
            for headers, expected, label in guards:
                s, _, _ = _req(port, "POST", "/api/overview/start", headers, {"reviewId": "0" * 16})
                ok(s == expected, T("serve.check.overviewStart" + label, status=s))
            s, _, raw = _req(port, "POST", "/api/overview/start", start_headers, {"reviewId": "0" * 16})
            ok(
                s == 404 and json.loads(raw).get("code") == "overview-review-unknown",
                T("serve.check.overviewStartUnknown", status=s),
            )
            ok(spawned.call_count == 0, T("serve.check.overviewStartNoProcess"))

        save_state_paths = [tmp / review_stop.STATE_FILE, tmp / review_save.REGISTRY]
        before_stop = [path.read_bytes() if path.exists() else None for path in save_state_paths]
        stop_body = {"reviewId": "0" * 16, "scope": "all"}
        save_body = {"pageId": "0" * 32, "clientId": "1" * 32}
        for path, body in (("/api/overview/stop", stop_body), ("/api/server/save-protection", save_body)):
            for headers, expected, guard in (
                *guards,
                ({**start_headers, "X-AE-Review": "2" * 16}, 409, "X-AE-Review"),
                (same, 409, "X-AE-Review"),
            ):
                s, h, _ = _req(port, "POST", path, headers, body)
                ok(
                    s == expected and "access-control-allow-origin" not in h,
                    T("serve.check.overviewStopGuard", path=path, guard=guard, status=s),
                )
        s, _, raw = _req(port, "POST", "/api/overview/stop", start_headers, stop_body)
        ok(
            s == 404 and json.loads(raw).get("code") == "overview-review-unknown",
            T("serve.check.overviewStopUnknown", status=s),
        )
        s, _, raw = _req(port, "POST", "/api/overview/stop", start_headers, {**stop_body, "port": port})
        ok(
            s == 400 and json.loads(raw).get("code") == "bad-overview-stop",
            T("serve.check.overviewStopTarget", status=s),
        )
        ok(
            [path.read_bytes() if path.exists() else None for path in save_state_paths] == before_stop,
            T("serve.check.saveProtectionUnchanged"),
        )

        archive = {"reviewId": "0" * 16, "archived": True}
        s, _, _ = _req(port, "POST", "/api/overview/archive", {**same, "Host": f"evil.example:{port}"}, archive)
        ok(s == 421, T("serve.check.archiveHost", status=s))
        s, _, _ = _req(port, "POST", "/api/overview/archive", {**same, "Origin": "http://evil.example"}, archive)
        ok(s == 403, T("serve.check.archiveOrigin", status=s))
        s, _, _ = _req(port, "POST", "/api/overview/archive", {k: v for k, v in same.items() if k != "Origin"}, archive)
        ok(s == 403, T("serve.check.archiveNoOrigin", status=s))
        s, _, _ = _req(port, "POST", "/api/overview/archive", {**same, "Content-Type": "text/plain"}, archive)
        ok(s == 415, T("serve.check.archiveContentType", status=s))
        s, _, _ = _req(port, "POST", "/api/notes", {**same, "Origin": "http://evil.example"}, {"page": 1, "text": "x"})
        ok(s == 403, T("serve.check.badOrigin", status=s))
        s, _, _ = _req(port, "POST", "/api/notes", {**same, "Origin": "null"}, {"page": 1, "text": "x"})
        ok(s == 403, T("serve.check.nullOrigin", status=s))
        hdr = {k: v for k, v in same.items() if k != "Origin"}
        s, _, _ = _req(port, "POST", "/api/notes", hdr, {"page": 1, "text": "x"})
        ok(s == 403, T("serve.check.noOrigin", status=s))
        s, _, _ = _req(port, "POST", "/api/notes", {**same, "Content-Type": "text/plain"}, {"page": 1, "text": "x"})
        ok(s == 415, T("serve.check.badContentType", status=s))
        s, _, _ = _req(port, "POST", "/api/notes", {**same, "Sec-Fetch-Site": "cross-site"}, {"page": 1, "text": "x"})
        ok(s == 403, T("serve.check.crossSite", status=s))
        s, _, _ = _req(port, "POST", "/api/notes", {**same, "Content-Length": "-5"}, raw=b"")
        ok(s == 400, T("serve.check.negativeLength", status=s))
        s, h, _ = _req(
            port,
            "OPTIONS",
            "/api/notes",
            {**good, "Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
        )
        ok(s == 405 and "access-control-allow-origin" not in h, T("serve.check.preflight", status=s))
        s, _, _ = _req(port, "GET", "/../notes.json", good)
        ok(s == 404, T("serve.check.traversal", status=s))
        s, _, _ = _req(port, "GET", "/server.log", good)
        ok(s == 404, T("serve.check.otherFiles", status=s))

        evil_id = 'z"><img src=x onerror=alert(1)>'
        s, h, b = _req(
            port, "POST", "/api/notes", same, {"id": evil_id, "page": 2, "text": "自检批注", "pin": {"x": 10, "y": 20}}
        )
        ok(s == 201 and "access-control-allow-origin" not in h, T("serve.check.sameOriginWrite", status=s))
        nid = json.loads(b)["note"]["id"] if s == 201 else ""
        ok(nid and nid != evil_id and store.valid_id(nid), T("serve.check.idRegenerated"))
        s, _, b = _req(port, "GET", "/api/notes", good)
        ok(s == 200 and json.loads(b).get("reviewId") == "checkreview", T("serve.check.reviewId"))
        disk = json.loads((tmp / store.NOTES_FILE).read_text(encoding="utf-8"))
        ok(any(n["id"] == nid for n in disk["notes"]), T("serve.check.noteOnDisk"))
        log_lines = (tmp / store.LOG_FILE).read_text(encoding="utf-8").strip().splitlines()
        ok(log_lines and json.loads(log_lines[-1])["op"] == "add", T("serve.check.logAppended"))
        if fsutil.is_windows():
            try:
                fsutil.check_private_regular_file(tmp / store.NOTES_FILE, error_prefix="notes")
                fsutil.check_private_regular_file(tmp / store.LOG_FILE, error_prefix="log")
                file_mode_ok = True
            except (OSError, ValueError):
                file_mode_ok = False
        else:
            file_mode_ok = (
                oct((tmp / store.NOTES_FILE).stat().st_mode & 0o777) == "0o600"
                and oct((tmp / store.LOG_FILE).stat().st_mode & 0o777) == "0o600"
            )
        ok(file_mode_ok, T("serve.check.fileMode"))
        s, _, _ = _req(port, "PATCH", f"/api/notes/{nid}", same, {"status": "resolved", "resolution": "已改"})
        ok(s == 200, T("serve.check.markResolved", status=s))
        hook_out = tmp / "hook.json"
        srv.on_handoff = [
            sys.executable,
            "-c",
            "import sys,pathlib;pathlib.Path(sys.argv[1]).write_text(sys.stdin.read())",
            str(hook_out),
        ]
        s, _, _ = _req(port, "POST", "/api/handoff", {**same, "Origin": "http://evil.example"}, {"message": "x"})
        ok(s == 403, T("serve.check.crossSiteHandoff", status=s))
        s, _, b = _req(port, "POST", "/api/handoff", same, {"message": "请处理"})
        h = json.loads(b) if s == 200 else {}
        ok(s == 200 and (h.get("handoff") or {}).get("pending") == 1, T("serve.check.handoffRecorded", status=s))
        for _ in range(50):
            if hook_out.exists() and hook_out.stat().st_size:
                break
            time.sleep(0.1)
        payload = (
            json.loads(hook_out.read_text(encoding="utf-8")) if hook_out.exists() and hook_out.stat().st_size else {}
        )
        ok(
            payload.get("seq") == 1 and payload.get("reviewId") == "checkreview" and payload.get("message") == "请处理",
            T("serve.check.hookRuns"),
        )
        s, _, b = _req(port, "POST", "/api/handoff", same, {"message": "补充"})
        ok(s == 200 and json.loads(b).get("merged") and json.loads(b).get("seq") == 1, T("serve.check.merge"))
        s, _, b = _req(port, "POST", "/api/notes", same, {"page": 1, "text": "自检：第 1 页的口径对吗"})
        anid = json.loads(b)["note"]["id"] if s == 201 else ""
        analysis_guards = [
            ({**same, "Host": f"evil.example:{port}"}, 421, "Host"),
            ({**same, "Origin": "http://evil.example"}, 403, "Origin"),
            ({k: v for k, v in same.items() if k != "Origin"}, 403, "NoOrigin"),
            ({**same, "Content-Type": "text/plain"}, 415, "ContentType"),
        ]
        for headers, expected, label in analysis_guards:
            s, _, _ = _req(port, "POST", "/api/analysis/start", headers, {"noteId": anid})
            ok(s == expected, T("serve.check.analysisStart" + label, status=s))
        s, _, b = _req(port, "POST", "/api/analysis/start", same, {"noteId": anid})
        ok(
            s == 200 and json.loads(b).get("note", {}).get("status") == "held" and json.loads(b).get("round") == 1,
            T("serve.check.analysisStartOk", status=s),
        )
        first = json.loads(b).get("analysis", {})
        claimed_round = analysis_store.claim(tmp, seq=1)
        count = len(store.load(tmp)["notes"])
        s, _, b = _req(port, "POST", "/api/analysis/start", same, {"focus": "自检：这一页的结论有依据吗？", "page": 1})
        second = json.loads(b).get("analysis", {})
        ok(
            s == 200
            and json.loads(b).get("note") is None
            and second.get("sourceNote") is None
            and second.get("sourceCopy", {}).get("key") == "synthetic-summary"
            and len(store.load(tmp)["notes"]) == count,
            T("serve.check.lifeFocus", status=s),
        )
        s, _, b = _req(port, "POST", "/api/analysis/activate", same, {"analysis": first["id"]})
        active = json.loads(b).get("analysis", {})
        ok(
            s == 200
            and active.get("status") == "active"
            and active.get("rev") == claimed_round["baseRev"]
            and analysis_store.load(tmp, second["id"])["status"] == "paused",
            T("serve.check.lifeSwitch", status=s),
        )
        for headers, expected, label in analysis_guards:
            codes = [
                _req(port, "POST", "/api/analysis/" + op, headers, {"analysis": first["id"]})[0]
                for op in (
                    "activate",
                    "pause",
                    "redecide",
                    "update-note",
                    "keep-note",
                    "delete-note",
                    "seal",
                    "fork",
                    "switch-line",
                    "close",
                    "reopen",
                    "refute",
                )
            ]
            ok(all(code == expected for code in codes), T("serve.check.lifeGuard", guard=label, status=codes[-1]))
        analysis_store.writeback(tmp, first["id"], 1, claimed_round["baseRev"], [])
        s, _, _ = _req(port, "POST", "/api/server/stop", same, {})
        ok(s == 409, T("serve.check.stopNeedsReview"))
        s, _, b = _req(port, "POST", "/api/server/stop", {**same, "X-AE-Review": "checkreview"}, {})
        t.join(timeout=3)
        ok(s == 200 and json.loads(b).get("stopping") is True and not t.is_alive(), T("serve.check.stopFromPage"))
        srv.shutdown()
        srv.server_close()
        srv2 = ReviewServer(tmp, 0, log_to_file=True, locale=i18n.current_locale())
        t2 = threading.Thread(target=srv2.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t2.start()
        s, _, b = _req(srv2.port, "GET", "/api/notes", {"Host": f"127.0.0.1:{srv2.port}"})
        notes = json.loads(b)["notes"] if s == 200 else []
        ok(any(n["id"] == nid and n["status"] == "resolved" for n in notes), T("serve.check.restartKeeps"))
        srv2.shutdown()
        srv2.server_close()

        # ---------- 总览首页：同一套安全门落在无审阅目录的宿主上 ----------
        import build_viewer

        home_srv = None
        try:
            home_id = ledger.overview_host_id()
            build_viewer.build_overview_home(ledger.home(), host_id=home_id, locale=i18n.current_locale())
            home_srv = ReviewServer(None, 0, home_id=home_id, log_to_file=False, locale=i18n.current_locale())
            home_port = home_srv.port
            ht = threading.Thread(target=home_srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            ht.start()
            ok(
                home_srv.server_address[0] == "127.0.0.1",
                T("serve.check.overviewLoopback", host=home_srv.server_address[0]),
            )
            hg = {"Host": f"127.0.0.1:{home_port}"}
            s, hh, _ = _req(home_port, "GET", "/", hg)
            ok(s == 200 and "content-security-policy" in hh, T("serve.check.overviewIndex"))
            s, _, raw = _req(home_port, "GET", "/api/health", hg)
            body = json.loads(raw) if s == 200 else {}
            ok(
                s == 200 and body.get("hostKind") == "overview-home" and body.get("hostId") == home_id,
                T("serve.check.overviewHealth"),
            )
            s, _, _ = _req(home_port, "GET", "/", {"Host": f"evil.example:{home_port}"})
            ok(s == 421, T("serve.check.overviewBadHost", status=s))
            s, _, raw = _req(home_port, "GET", "/api/overview?scope=workspace", hg)
            ok(
                s == 400 and json.loads(raw).get("code") == "bad-scope",
                T("serve.check.overviewWorkspaceScope", status=s),
            )
            s, _, raw = _req(home_port, "GET", "/api/overview", hg)
            body = json.loads(raw) if s == 200 else {}
            ok(s == 200 and body.get("hostKind") == "overview-home", T("serve.check.overviewSnapshot"))
            # 伪造请求不得创建或改写任何状态文件（台账与审阅目录一起核对）
            home_paths = [
                ledger.home() / ledger.LEDGER_FILE,
                ledger.home() / ledger.OVERVIEW_PORT_FILE,
                ledger.home() / OVERVIEW_STATUS_FILE,
                tmp / store.NOTES_FILE,
                tmp / store.LOG_FILE,
            ]
            home_before = [p.read_bytes() if p.exists() else None for p in home_paths]
            same_home = {
                **hg,
                "Origin": f"http://127.0.0.1:{home_port}",
                "Content-Type": "application/json",
                "X-AE-Host": home_id,
            }
            start_guards = [
                ({"Host": f"evil.example:{home_port}"}, 421, "Host"),
                ({**same_home, "Origin": "http://evil.example"}, 403, "Origin"),
                ({k: v for k, v in same_home.items() if k != "Origin"}, 403, "NoOrigin"),
                ({**same_home, "Content-Type": "text/plain"}, 415, "ContentType"),
                ({**same_home, "Sec-Fetch-Site": "cross-site"}, 403, "SecFetchSite"),
                ({**same_home, "X-AE-Host": "other-home"}, 409, "HostId"),
            ]
            for headers, expected, guard in start_guards:
                s, h, _ = _req(home_port, "POST", "/api/overview/start", headers, {"reviewId": "0" * 16})
                ok(
                    s == expected and "access-control-allow-origin" not in h,
                    T("serve.check.overviewGuard", guard=guard, status=s),
                )
                for vault_path, vault_body in (
                    ("/api/vault/unlock", {"password": "synthetic-check-pass"}),
                    ("/api/vault/move-in", {"reviewId": "0" * 16}),
                    ("/api/vault/move-out", {"reviewId": "0" * 16, "to": "/synthetic-check-pass"}),
                ):
                    sv, hv, bv = _req(home_port, "POST", vault_path, headers, vault_body)
                    ok(
                        sv == expected
                        and "access-control-allow-origin" not in hv
                        and b"synthetic-check-pass" not in bv,
                        T("serve.check.overviewVaultGuard", path=vault_path, guard=guard, status=sv),
                    )
            # 审阅专属路由与台账外标识：稳定原因码；进程创建哨兵在进程边界兜底
            with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected overview child")) as spawned:
                s, _, raw = _req(home_port, "GET", "/api/notes", hg)
                ok(
                    s == 404 and json.loads(raw).get("code") == "review-only-api",
                    T("serve.check.overviewReviewOnly", status=s),
                )
                s, _, _ = _req(home_port, "POST", "/api/notes", same_home, {"page": 1, "text": "x"})
                ok(s == 405, T("serve.check.overviewReviewWrite", status=s))
                s, _, raw = _req(home_port, "POST", "/api/overview/start", same_home, {"reviewId": "0" * 16})
                ok(
                    s == 404 and json.loads(raw).get("code") == "overview-review-unknown",
                    T("serve.check.overviewStartUnknown", status=s),
                )
                ok(spawned.call_count == 0, T("serve.check.overviewStartNoProcess"))
            ok(
                [p.read_bytes() if p.exists() else None for p in home_paths] == home_before,
                T("serve.check.overviewUnchanged"),
            )
            s, _, _ = _req(home_port, "GET", "/../reviews.json", hg)
            ok(s == 404, T("serve.check.overviewOtherFiles", status=s))
        except Exception as e:
            results.append((False, T("serve.check.overviewCrashed", type=type(e).__name__, detail=e)))
        finally:
            if home_srv is not None:
                home_srv.shutdown()
                home_srv.server_close()

        # ---------- 视频审阅路由：媒体范围、Host/Origin/Content-Type/同审阅标识与无 CORS ----------
        video_srv = None
        try:
            import struct

            def _box(kind: bytes, payload: bytes) -> bytes:
                return struct.pack(">I4s", len(payload) + 8, kind) + payload

            def _fbox(kind: bytes, ver: int, flg: int, payload: bytes) -> bytes:
                return _box(kind, bytes((ver,)) + flg.to_bytes(3, "big") + payload)

            frames, fps, width, height = 60, 30, 320, 180
            mvhd = _fbox(b"mvhd", 0, 0, struct.pack(">IIIIII", 0, 0, fps, frames, 0x00010000, 0x01000000) + b"\0" * 80)
            mdhd = _fbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, fps, frames, 0x55C4, 0))
            stts = _fbox(b"stts", 0, 0, struct.pack(">III", 1, frames, 1))
            avc1 = b"\0" * 6 + struct.pack(">H", 1) + b"\0" * 16 + struct.pack(">HH", width, height) + b"\0" * 50
            stsd = _fbox(b"stsd", 0, 0, struct.pack(">I", 1) + _box(b"avc1", avc1))
            ftyp = _box(b"ftyp", b"isom" + bytes(4) + b"isomiso2avc1mp41")
            mdat = _box(b"mdat", bytes((42,)) * frames)
            stsc = _fbox(b"stsc", 0, 0, struct.pack(">IIII", 1, 1, frames, 1))
            stsz = _fbox(b"stsz", 0, 0, struct.pack(">II", 1, frames))
            stco = _fbox(b"stco", 0, 0, struct.pack(">II", 1, len(ftyp) + 8))
            stbl = _box(b"stbl", stsd + stts + stsc + stsz + stco)
            minf = _box(b"minf", stbl)
            hdlr = _fbox(b"hdlr", 0, 0, b"\0" * 4 + b"vide" + b"\0" * 12 + b"Check video\0")
            mdia = _box(b"mdia", mdhd + hdlr + minf)
            tkhd = _fbox(
                b"tkhd",
                0,
                3,
                struct.pack(">IIIII", 0, 0, 1, 0, frames) + b"\0" * 52 + struct.pack(">II", width << 16, height << 16),
            )
            trak = _box(b"trak", tkhd + mdia)
            mp4_bytes = ftyp + mdat + _box(b"moov", mvhd + trak)

            video_src = tmp / "check.mp4"
            video_src.write_bytes(mp4_bytes)
            video_dir = tmp / "video-review"
            built = build_viewer.build(video_src, None, video_dir, no_scan_skills=True, locale=i18n.current_locale())
            vrid = built["reviewId"]
            video_srv = ReviewServer(video_dir, 0, log_to_file=False, locale=i18n.current_locale())
            vport = video_srv.port
            vt = threading.Thread(target=video_srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            vt.start()
            ok(
                video_srv.server_address[0] == "127.0.0.1",
                T("serve.check.videoLoopback", host=video_srv.server_address[0]),
            )
            vg = {"Host": f"127.0.0.1:{vport}"}
            media_path = f"/api/video/{vrid}/versions/V1/media"
            s_ver, h_ver, _ = _req(vport, "GET", "/api/video/versions", vg)
            s_one, h_one, _ = _req(vport, "GET", "/api/video/versions/V1", vg)
            s_src, h_src, _ = _req(vport, "GET", "/api/video/source-project", vg)
            s_med, h_med, b_med = _req(vport, "GET", media_path, {**vg, "Range": "bytes=0-7"})
            s_head, h_head, _ = _req(vport, "HEAD", media_path, vg)
            no_cors = all("access-control-allow-origin" not in hdr for hdr in (h_ver, h_one, h_src, h_med, h_head))
            ok(
                s_ver == 200
                and s_one == 200
                and s_src == 200
                and s_med == 206
                and b_med == mp4_bytes[:8]
                and s_head == 200
                and no_cors,
                T("serve.check.videoRead"),
            )
            bad_host_codes = [
                _req(vport, "GET", p, {"Host": f"evil.example:{vport}"})[0]
                for p in ("/api/video/versions", "/api/video/source-project", media_path)
            ]
            ok(all(code == 421 for code in bad_host_codes), T("serve.check.videoBadHost", status=bad_host_codes[-1]))
            scope_codes = [
                _req(vport, "GET", p, vg)[0]
                for p in (
                    f"/api/video/{'0' * 16}/versions/V1/media",
                    "/api/video/versions/V1/media",
                    f"/api/video/{vrid}/versions/V2/media",
                )
            ]
            ok(all(code == 404 for code in scope_codes), T("serve.check.videoMediaScope", status=scope_codes[-1]))
            v_same = {
                **vg,
                "Origin": f"http://127.0.0.1:{vport}",
                "Content-Type": "application/json",
                "X-AE-Review": vrid,
            }
            journal = video_dir / store.VIDEO_COMMIT_FILE
            fsutil.atomic_write(
                journal,
                json.dumps(
                    {
                        "reviewId": vrid,
                        store.NOTES_FILE: {"rev": 1, "notes": [{"id": "pending", "page": 1, "text": "synthetic note"}]},
                        store.HANDOFF_FILE: {"seq": 0, "items": []},
                        "events": [{"op": "video-receipt"}, {"op": "handoff-draft"}],
                    }
                ),
                prefix=".check-",
            )
            v_paths = [
                video_dir / name
                for name in (
                    MANIFEST,
                    store.NOTES_FILE,
                    store.HANDOFF_FILE,
                    store.LOG_FILE,
                    store.VIDEO_COMMIT_FILE,
                    "media/v1.mp4",
                )
            ]
            v_before = [p.read_bytes() if p.exists() else None for p in v_paths]
            for method in ("GET", "HEAD"):
                status, hdr, _ = _req(vport, method, "/api/notes", vg)
                ok(
                    status == 200
                    and "access-control-allow-origin" not in hdr
                    and [p.read_bytes() if p.exists() else None for p in v_paths] == v_before,
                    T("serve.check.videoNotesReadOnly", method=method),
                )
            v_write_routes = (
                ("/api/video/recover", {}),
                ("/api/video/source-project", {"engine": "remotion", "root": str(tmp), "entry": {"id": "Main"}}),
                ("/api/video/source-project/confirm", {"proposalRevision": "0" * 64}),
                ("/api/video/release-repair", {"batch": 1, "versionId": "V1"}),
                (
                    "/api/video/playback-failure",
                    {"batch": 1, "versionId": "V1", "noteId": "n1", "expectedEvidence": "x", "mediaError": 3},
                ),
                ("/api/notes/n1/video-relocate", {"versionId": "V1", "target": {"kind": "frame", "frame": 0}}),
                ("/api/notes/n1/video-decision", {"action": "approve"}),
            )
            v_guards = [
                ({"Host": f"evil.example:{vport}"}, 421, "Host"),
                ({**v_same, "Origin": "http://evil.example"}, 403, "Origin"),
                ({k: v for k, v in v_same.items() if k != "Origin"}, 403, "NoOrigin"),
                ({**v_same, "Content-Type": "text/plain"}, 415, "ContentType"),
                ({**v_same, "Sec-Fetch-Site": "cross-site"}, 403, "SecFetchSite"),
                ({**v_same, "X-AE-Review": "otherreview"}, 409, "ReviewId"),
            ]
            for headers, expected, guard in v_guards:
                outcomes = [_req(vport, "POST", p, headers, body) for p, body in v_write_routes]
                ok(
                    all(code == expected and "access-control-allow-origin" not in hdr for code, hdr, _ in outcomes),
                    T("serve.check.videoWriteGuard", guard=guard, status=outcomes[-1][0]),
                )
            ok(
                [p.read_bytes() if p.exists() else None for p in v_paths] == v_before,
                T("serve.check.videoUnchanged"),
            )
        except Exception as e:
            results.append((False, T("serve.check.videoCrashed", type=type(e).__name__, detail=e)))
        finally:
            if video_srv is not None:
                video_srv.shutdown()
                video_srv.server_close()

        log_text = (tmp / LOG_FILE).read_text(encoding="utf-8")
        ok(log_text.count("[reject]") >= 10, T("serve.check.rejectsLogged", count=log_text.count("[reject]")))
        ok("evil.example" in log_text and "<" not in log_text, T("serve.check.logFiltered"))
    except Exception as e:  # 自检本身出错也要清楚报告
        results.append((False, T("serve.check.crashed", type=type(e).__name__, detail=e)))
    finally:
        if previous_home is None:
            os.environ.pop("AE_HOME", None)
        else:
            os.environ["AE_HOME"] = previous_home
        shutil.rmtree(tmp, ignore_errors=True)
    for passed, label in results:
        print(T("serve.check.row", verdict=T("serve.check.pass" if passed else "serve.check.fail"), label=label))
    failed = sum(not p for p, _ in results)
    print(T("serve.check.summary", passed=len(results) - failed, total=len(results)))
    return 1 if failed else 0


def _stop_review_from_cli(
    review_dir: Path, timeout: float, *, wait_for_exit: bool = False, accept_unconfirmed: int | dict | None = None
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    with review_stop.stop_attempt(review_dir, deadline=deadline) as owns_attempt:
        state = review_stop.load(review_dir)
        if not owns_attempt or state["state"] == "stopped":
            return state
        info = read_status(review_dir) or {}
        alive = ledger.pid_alive(int(info.get("pid") or 0))
        port = int(info.get("port") or 0)
        probe_timeout = min(0.5, max(0.05, review_stop.remaining(deadline)))
        health = probe(port, timeout=probe_timeout) if alive and port else None
        running = overview_health(health, state["reviewId"], review_dir, port) and health.get("pid") == info.get("pid")
        features = health.get("features") if running else None
        if not isinstance(features, list) or not all(
            name in features for name in ("stop-review", "stop-save-protection")
        ):
            http = {"pid": info["pid"], "port": port} if alive else {"state": "stopped"}
            review_stop.begin(review_dir, http=http)
            if running:
                return review_stop.mark(review_dir, "http", "incomplete", "upgrade-required")
            if not alive:
                review_stop.mark(review_dir, "http", "stopped")
                if isinstance(accept_unconfirmed, dict) and not _matches_save_choice(state, accept_unconfirmed):
                    accept_unconfirmed = None
                return review_stop.coordinate(review_dir, deadline=deadline, accept_unconfirmed=accept_unconfirmed)
            review_stop.coordinate(review_dir, deadline=deadline)
            review_stop.mark(review_dir, "hooks", "incomplete", "background-hooks-unconfirmed")
            return review_stop.mark(review_dir, "http", "incomplete", "http-status-unconfirmed")

    return _request_live_review_stop(
        review_dir, port, state, deadline, wait_for_exit=wait_for_exit, accept_unconfirmed=accept_unconfirmed
    )


def _request_live_review_stop(
    review_dir: Path,
    port: int,
    state: dict[str, Any],
    deadline: float,
    *,
    wait_for_exit: bool = False,
    accept_unconfirmed: int | dict | None = None,
) -> dict[str, Any]:
    # The live server owns coordination, including the last state write after the socket closes.
    try:
        remaining = review_stop.remaining(deadline)
        stop_id = state["stopId"]
        body = {
            "timeout": remaining,
            "requirePageSave": True,
            "expectedStop": {"stopId": stop_id, "attempts": state.get("attempts", 0) if stop_id else 0},
        }
        if wait_for_exit:
            body["waitForExit"] = True
        body.update(_choice_body(accept_unconfirmed))
        code, _, raw = _review_request(port, state["reviewId"], "/api/server/stop", body, remaining + 1)
        response = json.loads(raw)
        stop = response.get("stop") if isinstance(response, dict) else None
        if (
            code == 200
            and isinstance(stop, dict)
            and response.get("app") == APP
            and response.get("reviewId") == state["reviewId"] == stop.get("reviewId")
            and response.get("stopping") is True
        ):
            stop_id = stop.get("stopId")
            result = review_stop.load(review_dir)
            while result["stopId"] == stop_id and result["state"] == "stopping" and time.monotonic() < deadline + 1:
                time.sleep(0.03)
                result = review_stop.load(review_dir)
            return result
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return review_stop.load(review_dir)


def stop_review_command(
    review_dir: Path,
    *,
    query: bool,
    timeout: float,
    accept_unconfirmed: bool = False,
    clear_unseen=None,
    force_silent=None,
) -> int:
    review_dir = review_dir.resolve()
    try:
        timeout = review_stop.validate_timeout(timeout)
    except ValueError:
        raise ValueError(T("serve.err.badStopTimeout")) from None
    counted = None
    if clear_unseen is not None or force_silent is not None:
        current = review_stop.status(review_dir)
        counted = {
            "kind": "history" if clear_unseen is not None else "silent",
            "count": clear_unseen if clear_unseen is not None else force_silent,
            "revision": current.get("revision", 0),
        }
        if query or counted["count"] < 1 or not _matches_save_choice(current, counted):
            raise ValueError(T("serve.err.stopAcceptUnavailable"))
    elif accept_unconfirmed:
        if query:
            raise ValueError(T("serve.err.stopAcceptUnavailable"))
        # Only what an earlier stop counted can be confirmed, never the flag on its own.
        # Saying it again after that stop already finished changes nothing.
        current = review_stop.status(review_dir)
        save = current["components"]["save"]
        counted = save.get("unconfirmed")
        if current["state"] == "stopped":
            counted = None
        elif save.get("error") == "save-protection-unconfirmed" and (
            type(counted) is not int or type(save.get("unseen")) is not int
        ):
            # Legacy attempts have no observed count. Refresh without granting consent.
            counted = None
        elif save.get("error") != "save-protection-unconfirmed" or type(counted) is not int or save.get("changed"):
            raise ValueError(T("serve.err.stopAcceptUnavailable"))
        elif save.get("unseen") != counted:
            # A storage that registered again still owes a receipt. Accepting cannot skip it.
            raise ValueError(T("serve.err.stopAcceptReconnected"))
    result = (
        review_stop.status(review_dir)
        if query
        else _stop_review_from_cli(review_dir, timeout, accept_unconfirmed=counted)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    save = result["components"]["save"]
    if _silent_count(save):
        print(T("serve.stopSilentRisk", count=save["silent"]), file=sys.stderr)
    if type(counted) is int and save.get("error") == "save-protection-unconfirmed":
        if save.get("unconfirmed") != counted:
            # Nothing was accepted: the live count is no longer the one the reviewer confirmed.
            print(T("serve.stopAcceptChanged", confirmed=counted, count=save.get("unconfirmed", 0)), file=sys.stderr)
        elif save.get("unseen") != counted:
            print(T("serve.err.stopAcceptReconnected"), file=sys.stderr)
    return 0 if query or result["state"] == "stopped" else 1


def _add_help(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-h", "--help", action="help", default=argparse.SUPPRESS, help=T("serve.opt.help"))


def _add_locale(parser: argparse.ArgumentParser) -> None:
    # 子命令上的 --locale 用 SUPPRESS 默认值：没写时不覆盖写在根命令上的选择
    parser.add_argument("--locale", metavar="LANG", default=argparse.SUPPRESS, help=T("serve.opt.locale"))


def main(argv: list[str] | None = None) -> int:
    fsutil.configure_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    locale_choice = i18n.explicit_locale(argv)
    # 先按共同契约定语言，再建解析器：帮助、参数说明与错误消息才能用同一种语言
    try:
        set_locale(i18n.cli_locale(locale_choice))
    except i18n.LocaleError as exc:
        set_locale(i18n.DEFAULT_LOCALE)
        print(i18n.locale_error_message(exc, ERROR_KEYS, T), file=sys.stderr)
        return 2
    # 子命令也可以写在 --locale 之后：认子命令前先剥掉开头这个选项
    rest = (
        argv[2:] if argv[:1] == ["--locale"] else (argv[1:] if argv[:1] and argv[0].startswith("--locale=") else argv)
    )
    if rest[:1] == ["check"]:
        return check(locale=i18n.current_locale())
    if rest[:1] == ["status"]:
        ap = i18n.LocalizedParser(prog="serve.py status", add_help=False, keys=ERROR_KEYS, translate=T)
        _add_help(ap)
        _add_locale(ap)
        ap.add_argument("dir", type=str, help=T("serve.opt.dirOrId"))
        a = ap.parse_args(rest[1:])
        d = resolve_arg(a.dir)
        # 目录解析出来后还有一级兜底：审阅里保存的 locale
        set_locale(cli_locale(locale_choice, d))
        try:
            with vault_reviews.operation(d):
                return status(d, locale=i18n.current_locale())
        except vault.VaultError as exc:
            print(f"{exc.code}: {exc.message()}", file=sys.stderr)
            return 2
    if rest[:1] in (["stop"], ["stop-status"]):
        ap = i18n.LocalizedParser(
            prog="serve.py stop", add_help=False, description=T("serve.desc.stop"), keys=ERROR_KEYS, translate=T
        )
        _add_help(ap)
        _add_locale(ap)
        ap.add_argument("dir", type=str, help=T("serve.opt.dirOrId"))
        ap.add_argument("--status", action="store_true", help=T("serve.opt.stopStatus"))
        ap.add_argument("--timeout", type=float, default=10.0, help=T("serve.opt.stopTimeout"))
        choices = ap.add_mutually_exclusive_group()
        choices.add_argument("--clear-unseen-saves", type=int, metavar="N", help=T("serve.opt.clearHistory"))
        choices.add_argument("--force-silent-saves", type=int, metavar="N", help=T("serve.opt.forceSilent"))
        choices.add_argument(
            "--accept-unconfirmed-saves", action="store_true", help=T("serve.opt.stopAcceptUnconfirmed")
        )
        a = ap.parse_args(rest[1:])
        try:
            d = vault_reviews.resolve_dir(a.dir)
            with vault_reviews.operation(d):
                set_locale(cli_locale(locale_choice, d))
                return stop_review_command(
                    d,
                    query=a.status or rest[0] == "stop-status",
                    timeout=a.timeout,
                    accept_unconfirmed=a.accept_unconfirmed_saves,
                    clear_unseen=a.clear_unseen_saves,
                    force_silent=a.force_silent_saves,
                )
        except (ledger.LedgerError, OSError, ValueError) as error:
            print(T("serve.msg.error", detail=error), file=sys.stderr)
            return 2
        except vault.VaultError as exc:
            print(f"{exc.code}: {exc.message()}", file=sys.stderr)
            return 2
    if rest[:1] == ["list"]:
        ap = i18n.LocalizedParser(
            prog="serve.py list", add_help=False, description=T("serve.desc.list"), keys=ERROR_KEYS, translate=T
        )
        _add_help(ap)
        _add_locale(ap)
        ap.add_argument(
            "--under",
            type=Path,
            metavar="目录" if i18n.current_locale() == "zh-CN" else "DIR",
            help=T("serve.opt.under"),
        )
        ap.add_argument("--json", action="store_true", help=T("serve.opt.json"))
        a = ap.parse_args(rest[1:])
        return list_reviews(a.under, a.json, locale=i18n.current_locale())
    if rest[:1] == ["forget"]:
        ap = i18n.LocalizedParser(
            prog="serve.py forget", add_help=False, description=T("serve.desc.forget"), keys=ERROR_KEYS, translate=T
        )
        _add_help(ap)
        _add_locale(ap)
        ap.add_argument("key", help=T("serve.opt.key"))
        a = ap.parse_args(rest[1:])
        return forget(a.key, locale=i18n.current_locale())
    if rest[:1] == ["prune"]:
        ap = i18n.LocalizedParser(
            prog="serve.py prune", add_help=False, description=T("serve.desc.prune"), keys=ERROR_KEYS, translate=T
        )
        _add_help(ap)
        _add_locale(ap)
        ap.add_argument("--stale", action="store_true", help=T("serve.opt.pruneStale"))
        ap.add_argument("--list", action="store_true", help=T("serve.opt.pruneList"))
        scope = ap.add_mutually_exclusive_group()
        scope.add_argument(
            "--under",
            type=Path,
            metavar="目录" if i18n.current_locale() == "zh-CN" else "DIR",
            help=T("serve.opt.pruneUnder"),
        )
        scope.add_argument("--all", action="store_true", help=T("serve.opt.pruneAll"))
        ap.add_argument("--delete-metadata", action="store_true", help=T("serve.opt.pruneDeleteMetadata"))
        a = ap.parse_args(rest[1:])
        if a.delete_metadata and not (a.all or a.under):
            ap.error(T("serve.err.pruneMetadataScope"))
        return prune(
            all_stale=a.all,
            under=a.under,
            delete_metadata=a.delete_metadata,
            dry_run=a.list,
            locale=i18n.current_locale(),
        )
    if rest[:1] == ["overview"]:
        ap = i18n.LocalizedParser(
            prog="serve.py overview", add_help=False, description=T("serve.desc.overview"), keys=ERROR_KEYS, translate=T
        )
        _add_help(ap)
        _add_locale(ap)
        ap.add_argument(
            "--under",
            type=Path,
            metavar="目录" if i18n.current_locale() == "zh-CN" else "DIR",
            help=T("serve.opt.under"),
        )
        ap.add_argument("--port", type=int, help=T("serve.opt.overviewPort"))
        ap.add_argument("--no-open", action="store_true", help=T("serve.opt.noOpen"))
        ap.add_argument("--debug", action="store_true", help=T("serve.opt.debug"))
        ap.add_argument(
            "--on-handoff",
            metavar="命令" if i18n.current_locale() == "zh-CN" else "COMMAND",
            help=T("serve.opt.onHandoff"),
        )
        a = ap.parse_args(rest[1:])
        return overview_home(
            a.under, a.port, not a.no_open, a.debug, parse_hook(a.on_handoff), locale=i18n.current_locale()
        )
    argv = rest[1:] if rest[:1] == ["serve"] else rest
    ap = i18n.LocalizedParser(
        prog="serve.py",
        add_help=False,
        description=T("serve.desc") + "\n\n" + T("serve.desc.subcommands"),
        keys=ERROR_KEYS,
        translate=T,
    )
    _add_help(ap)
    _add_locale(ap)
    ap.add_argument("dir", type=str, help=T("serve.opt.dir"))
    ap.add_argument("--port", type=int, help=T("serve.opt.port"))
    ap.add_argument("--claim-port", type=int, metavar="N", help=T("serve.opt.claimPort"))
    ap.add_argument("--no-open", action="store_true", help=T("serve.opt.noOpen"))
    ap.add_argument("--debug", action="store_true", help=T("serve.opt.debug"))
    ap.add_argument("--overview-start", help=argparse.SUPPRESS)
    ap.add_argument("--overview-hook-cwd", help=argparse.SUPPRESS)
    ap.add_argument("--overview-under", type=Path, help=argparse.SUPPRESS)
    ap.add_argument(
        "--on-handoff", metavar="命令" if i18n.current_locale() == "zh-CN" else "COMMAND", help=T("serve.opt.onHandoff")
    )
    a = ap.parse_args(argv)
    d = resolve_arg(a.dir)
    # 目录解析出来后还有一级兜底：审阅里保存的 locale
    set_locale(cli_locale(locale_choice, d))
    return serve(
        d,
        a.port,
        not a.no_open,
        a.debug,
        parse_hook(a.on_handoff),
        claim=a.claim_port,
        locale=i18n.current_locale(),
        overview_start=a.overview_start,
        hook_cwd=a.overview_hook_cwd,
        overview_under=a.overview_under,
    )


if __name__ == "__main__":
    sys.exit(main())

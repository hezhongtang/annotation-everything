#!/usr/bin/env python3
"""PowerPoint 真机手动验收脚本（仅 macOS + Microsoft PowerPoint，纯标准库，不进入 verify.py 与 CI）。

用法：
    python3 tools/verify_pptx_powerpoint.py
    python3 tools/verify_pptx_powerpoint.py --list-checks
    python3 tools/verify_pptx_powerpoint.py --hang-step export_pdf --max-call-seconds 1.0
    python3 tools/verify_pptx_powerpoint.py --inject-fault pdf_valid

流程：在 PowerPoint 沙箱容器 `tmp` 下建 `ae-accept-<pid>-<随机>` 目录，用仓库自带 `pptx_build` 生成合成两页 PPTX
（不读取任何真实材料或使用者文稿），按 ADR 0011 与 `pptx_powerpoint.py` 已验证的写法打开副本、另存 PDF、校验产物，
最后只按全路径匹配关闭本脚本打开的副本，连续确认不在文稿列表后才删除自己的目录。若 PowerPoint 由本脚本启动且
关闭后没有其他文稿，则让它恢复退出；原本就开着的 PowerPoint 与其文稿一律不动。

参数：
    --osascript PATH          osascript 可执行文件（默认 PATH 中的 osascript；测试可传假工具）。
    --app PATH                Microsoft PowerPoint.app 路径（默认在 /Applications 与 ~/Applications 查找）。
    --max-call-seconds FLOAT  主流程单次外部调用超时上限（秒，默认 60）；小于应答时间可验证超时自终止。
    --timeout-scale FLOAT     主流程单次调用超时缩放系数（默认 1.0）；只缩放主流程，不缩放清理关闭超时。
    --total-seconds FLOAT     整次验收主流程总期限（秒，默认 180）；超时后立刻进入有独立宽限的清理。
    --cleanup-call-seconds FLOAT  清理阶段单次关闭/查询超时（默认在 [5, 20] 内随主流程超时取值，下限 5 秒）。
    --hang-step STEP          让指定主流程步骤在 AppleScript `delay`（或本地等待）中挂住，默认挂 60 秒。
    --hang-seconds FLOAT      配合 --hang-step 的挂住秒数（默认 60）。
    --step-delay STEP=SECONDS 给指定主流程步骤额外加等待秒数，可重复（如 `--step-delay export_pdf=5`）。
    --inject-fault NAME       反向校准：把指定判定的期望值改成必不相等的值（只改判定，不影响清理），可重复。
    --list-checks             只列出全部判定名并退出（不区分平台，不接触 PowerPoint）。

主流程步骤名（--hang-step / --step-delay 可用）：
    precheck, state_before, prepare_copy, open_copy, export_pdf, verify_pdf

判定项（evaluate_checks 的键）：
    copy_created, copy_opened, export_completed, pdf_valid, own_copy_closed, workdir_removed,
    ae_open_docs_restored, ae_tmp_dirs_restored, other_docs_untouched, powerpoint_running_restored

跳过与退出码：
    非 macOS（sys.platform != "darwin"）在任何 PowerPoint 调用之前打印跳过说明并返回 0。
    0：全部判定通过（或非 macOS 跳过）；1：前置条件失败或任一判定失败；2：单次调用超时或总期限超时。

输出与隐私：
    stdout 只含步骤名、ok=True/False、timeout=True/False、耗时、计数、布尔值、判定名与固定错误类别；
    绝不输出任何文稿名称或路径（包括本脚本自己的临时路径），也不把 osascript 原始 stderr 打到终端。
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import math
import os
import plistlib
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skill" / "annotation-everything" / "scripts"

APP_NAME = "Microsoft PowerPoint"
POWERPOINT_CANDIDATES = ("/Applications/Microsoft PowerPoint.app", "~/Applications/Microsoft PowerPoint.app")
DEFAULT_BUNDLE_ID = "com.microsoft.Powerpoint"
PREFIX = "ae-"
DEFAULT_CALL_TIMEOUT = 60.0
DEFAULT_TOTAL_SECONDS = 180.0
DEFAULT_HANG_SECONDS = 60.0
CLOSE_ATTEMPTS = 4
CLOSE_RETRY_SECONDS = 0.5
QUIT_WAIT_SECONDS = 5.0
DENIED = "-1743"
OPEN_REFUSED = "-9074"
APPLE_EVENT_TIMEOUT = "-1712"

ACTUAL_FIELDS = {
    "copy_created": "copy_created",
    "copy_opened": "copy_opened",
    "export_completed": "export_completed",
    "pdf_valid": "pdf_valid",
    "own_copy_closed": "close_confirmed",
    "workdir_removed": "workdir_removed",
    "ae_open_docs_restored": "ae_open_docs_after",
    "ae_tmp_dirs_restored": "ae_tmp_dirs_after",
    "other_docs_untouched": "other_docs_delta",
    "powerpoint_running_restored": "powerpoint_running_after",
}
CHECK_NAMES = tuple(ACTUAL_FIELDS)

MAIN_STEP_NAMES = ("precheck", "state_before", "prepare_copy", "open_copy", "export_pdf", "verify_pdf")
CLEANUP_STEP_NAMES = ("close_copy", "remove_workdir", "quit_idle", "state_after")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_TIMEOUT = 2


class _StepTimeout(Exception):
    def __init__(self, step: str, kind: str = "step_limit"):
        super().__init__(step)
        self.step = step
        self.kind = kind


class _StepFailed(Exception):
    def __init__(self, step: str, code: str):
        super().__init__(step)
        self.step = step
        self.code = code


class _OsascriptError(Exception):
    def __init__(self, returncode: int, stderr: str):
        super().__init__(str(returncode))
        self.returncode = returncode
        self.stderr = stderr

    def code(self) -> str:
        if DENIED in self.stderr:
            return "permission_denied"
        if OPEN_REFUSED in self.stderr:
            return "open_refused"
        if APPLE_EVENT_TIMEOUT in self.stderr:
            return "apple_event_timeout"
        return f"exit_{self.returncode}"


class Check:
    def __init__(self, name: str, expected: object, actual: object, ok: bool):
        self.name = name
        self.expected = expected
        self.actual = actual
        self.ok = ok


def _same_value(left: object, right: object) -> bool:
    return type(left) is type(right) and left == right


def default_expectations(metrics: dict) -> dict:
    return {
        "copy_created": True,
        "copy_opened": True,
        "export_completed": True,
        "pdf_valid": True,
        "own_copy_closed": True,
        "workdir_removed": True,
        "ae_open_docs_restored": int(metrics.get("ae_open_docs_before", 0)),
        "ae_tmp_dirs_restored": int(metrics.get("ae_tmp_dirs_before", 0)),
        "other_docs_untouched": 0,
        "powerpoint_running_restored": bool(metrics.get("powerpoint_running_before", False)),
    }


def evaluate_checks(metrics: dict, expectations: dict) -> list[Check]:
    checks = []
    for name, field in ACTUAL_FIELDS.items():
        actual = metrics.get(field)
        expected = expectations[name]
        checks.append(Check(name=name, expected=expected, actual=actual, ok=_same_value(actual, expected)))
    return checks


def apply_fault_injection(expectations: dict, fault_names) -> dict:
    modified = dict(expectations)
    for name in fault_names:
        value = modified[name]
        if isinstance(value, bool):
            modified[name] = not value
        elif isinstance(value, int):
            modified[name] = value + 1
        else:
            raise ValueError(f"unsupported expectation type for {name}")
    return modified


def _initial_metrics() -> dict:
    return {
        "powerpoint_installed": False,
        "sandbox_tmp_available": False,
        "powerpoint_running_before": False,
        "docs_total_before": 0,
        "ae_open_docs_before": 0,
        "ae_tmp_dirs_before": 0,
        "copy_created": False,
        "copy_opened": False,
        "export_completed": False,
        "pdf_valid": False,
        "close_confirmed": False,
        "workdir_removed": False,
        "powerpoint_running_after": False,
        "docs_total_after": 0,
        "ae_open_docs_after": 0,
        "ae_tmp_dirs_after": 0,
        "other_docs_delta": 0,
    }


def _q(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _tell(bundle: str, body: str) -> str:
    return f"tell application id {_q(bundle)}\n{body.rstrip(chr(10))}\nend tell"


def _found(var: str = "thePres") -> str:
    return f"(|{var}| is not missing value and (count of |{var}|) > 0)"


def _match(var: str, posix: str, hfs: str = "|hfs0|", indent: str = "\t") -> str:
    return (
        f"{indent}set |{var}| to (every presentation whose full name is {_q(posix)})\n"
        f"{indent}if not {_found(var)} then set |{var}| to (every presentation whose full name is {hfs})\n"
    )


def _delay_line(delay_seconds: float) -> str:
    if delay_seconds <= 0:
        return ""
    return f"\tdelay {delay_seconds:.3f}\n"


def script_state_counts(bundle: str) -> str:
    body = (
        "\tset |allCount| to (count of presentations)\n"
        f'\tset |aeDocs| to (every presentation whose name begins with "{PREFIX}")\n'
        "\tset |aeCount| to 0\n"
        "\tif |aeDocs| is not missing value then set |aeCount| to (count of |aeDocs|)\n"
        '\treturn ("1 " & (|allCount| as text) & " " & (|aeCount| as text))\n'
    )
    return f'if not (running of application id {_q(bundle)}) then return "0 0 0"\n' + _tell(bundle, body)


def script_open_copy(bundle: str, copy: Path, delay_seconds: float = 0.0) -> str:
    posix = str(copy)
    body = (
        "\topen |file0|\n"
        "\trepeat with |i| from 1 to 40\n"
        + _match("thePres", posix, indent="\t\t")
        + f"\t\tif {_found()} then exit repeat\n"
        "\t\tdelay 0.5\n"
        "\tend repeat\n"
        + f'\tif not {_found()} then error "copy did not open"\n'
        + _delay_line(delay_seconds)
        + '\treturn "opened"\n'
    )
    refs = f"set |file0| to POSIX file {_q(posix)}\nset |hfs0| to (|file0| as text)\n"
    return refs + _tell(bundle, body)


def script_export_pdf(bundle: str, copy: Path, pdf: Path, delay_seconds: float = 0.0) -> str:
    posix = str(copy)
    body = (
        _match("thePres", posix)
        + f'\tif not {_found()} then error "copy is not open"\n'
        + _delay_line(delay_seconds)
        + "\tsave (item 1 of |thePres|) in |file1| as save as PDF\n"
        + '\treturn "saved"\n'
    )
    refs = (
        f"set |file0| to POSIX file {_q(posix)}\nset |hfs0| to (|file0| as text)\nset |file1| to POSIX file {_q(pdf)}\n"
    )
    return refs + _tell(bundle, body)


def script_close_copy(bundle: str, copy: Path) -> str:
    posix = str(copy)
    body = (
        _match("thePres", posix)
        + f'\tif not {_found()} then return "absent"\n'
        + "\tclose (item 1 of |thePres|) saving no\n"
        + _match("thePres", posix)
        + f'\tif {_found()} then return "stuck"\n'
        + '\treturn "closed"\n'
    )
    refs = f"set |file0| to POSIX file {_q(posix)}\nset |hfs0| to (|file0| as text)\n"
    return refs + _tell(bundle, body)


def script_quit_if_idle(bundle: str) -> str:
    return _tell(bundle, "\tif (count of presentations) is 0 then quit\n")


def script_running(bundle: str) -> str:
    return f"return running of application id {_q(bundle)}"


def _run_osascript(executable: str, script: str, timeout: float) -> str:
    if timeout <= 0:
        raise subprocess.TimeoutExpired([executable], max(0.0, timeout))
    proc = subprocess.Popen(
        [executable, "-e", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if hasattr(os, "killpg"):
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            proc.kill()
        proc.communicate(timeout=10)
        raise
    stdout = out.decode("utf-8", errors="replace")
    stderr = err.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        raise _OsascriptError(proc.returncode, stderr or stdout)
    return stdout


def _wrap_timeout(script: str, timeout: float) -> str:
    if timeout < 1.0:
        return script
    seconds = max(1, int(math.ceil(timeout)))
    return f"with timeout of {seconds} seconds\n{script}\nend timeout"


def _count_prefix_entries(directory: Path, prefix: str) -> int:
    if not directory.is_dir():
        return 0
    return sum(1 for name in os.listdir(directory) if name.startswith(prefix))


def _find_powerpoint(override: str | None) -> Path | None:
    candidates = (override,) if override else POWERPOINT_CANDIDATES
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if (path / "Contents" / "Info.plist").is_file():
            return path
    return None


def _bundle_id(app: Path) -> str:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as fh:
            return str(plistlib.load(fh).get("CFBundleIdentifier") or DEFAULT_BUNDLE_ID)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return DEFAULT_BUNDLE_ID


def _load_pptx_build():
    spec = importlib.util.spec_from_file_location("ae_acceptance_pptx_build", SCRIPTS_DIR / "pptx_build.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("pptx_build unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _synthetic_spec() -> dict:
    return {
        "schema": "ae-pptx-deck/1",
        "title": "ae synthetic acceptance",
        "theme": {
            "colors": {
                "dk1": "1F2933",
                "lt1": "FFFFFF",
                "dk2": "3E4C59",
                "lt2": "F5F7FA",
                "accent1": "2B6CB0",
                "accent2": "2C7A7B",
                "accent3": "B7791F",
                "accent4": "6B46C1",
                "accent5": "C05621",
                "accent6": "975FA8",
                "hlink": "2B6CB0",
                "folHlink": "805AD5",
            },
            "fonts": {
                "major": {"latin": "Helvetica Neue", "ea": "PingFang SC"},
                "minor": {"latin": "Helvetica Neue", "ea": "PingFang SC"},
            },
        },
        "slides": [
            {"key": "cover", "layout": "title", "title": "Synthetic Cover", "subtitle": "Acceptance"},
            {
                "key": "sum",
                "layout": "titleAndContent",
                "title": "Synthetic Points",
                "body": ["First point", "Second point"],
            },
        ],
    }


def _parse_delays(values: list[str]) -> dict[str, float]:
    delays: dict[str, float] = {}
    for item in values:
        if "=" not in item:
            raise ValueError("step_delay_format")
        step, raw = item.split("=", 1)
        if step not in MAIN_STEP_NAMES:
            raise ValueError("unknown_delay_step")
        seconds = float(raw)
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("invalid_delay_seconds")
        delays[step] = delays.get(step, 0.0) + seconds
    return delays


def _format_value(value: object) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)


class AcceptanceRunner:
    def __init__(self, args, out) -> None:
        self.args = args
        self.out = out
        self.osascript = args.osascript
        self.started = time.monotonic()
        self.deadline = self.started + args.total_seconds
        self.metrics = _initial_metrics()
        self.bundle = DEFAULT_BUNDLE_ID
        self.container_tmp: Path | None = None
        self.work: Path | None = None
        self.work_created = False
        self.copy: Path | None = None
        self.pdf: Path | None = None
        self.may_be_open = False
        self.was_running = False
        self.needs_double_absent = False
        self.delays = _parse_delays(args.step_delay)
        if args.hang_step:
            self.delays[args.hang_step] = self.delays.get(args.hang_step, 0.0) + args.hang_seconds
        base_timeout = args.max_call_seconds if args.max_call_seconds is not None else DEFAULT_CALL_TIMEOUT
        self.main_call_timeout = base_timeout * args.timeout_scale
        if not math.isfinite(self.main_call_timeout) or self.main_call_timeout <= 0:
            raise ValueError("invalid_max_call_seconds")
        self.cleanup_call_timeout = (
            args.cleanup_call_seconds
            if args.cleanup_call_seconds is not None
            else max(5.0, min(20.0, self.main_call_timeout))
        )
        if not math.isfinite(self.cleanup_call_timeout) or self.cleanup_call_timeout <= 0:
            raise ValueError("invalid_cleanup_call_seconds")
        self.step_seconds: dict[str, float] = {}

    def _print(self, line: str) -> None:
        print(line, file=self.out, flush=True)

    def _delay(self, step: str) -> float:
        return self.delays.get(step, 0.0)

    def _sleep_local(self, step: str, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            now = time.monotonic()
            if now >= end:
                return
            if now >= self.deadline:
                raise _StepTimeout(step, "total_deadline")
            time.sleep(min(0.05, end - now))

    def _call(self, step: str, script: str, timeout: float | None = None) -> str:
        remaining_total = self.deadline - time.monotonic()
        if remaining_total <= 0 and timeout is None:
            raise _StepTimeout(step, "total_deadline")
        call_timeout = self.main_call_timeout if timeout is None else timeout
        if timeout is None:
            call_timeout = min(call_timeout, remaining_total)
        if call_timeout <= 0:
            raise _StepTimeout(step, "step_limit" if timeout is None else "total_deadline")
        try:
            return _run_osascript(self.osascript, _wrap_timeout(script, call_timeout), call_timeout)
        except subprocess.TimeoutExpired:
            kind = "step_limit"
            if timeout is None and remaining_total <= self.main_call_timeout:
                kind = "total_deadline"
            raise _StepTimeout(step, kind) from None
        except _OsascriptError as exc:
            if APPLE_EVENT_TIMEOUT in exc.stderr:
                raise _StepTimeout(step, "apple_event_timeout") from None
            raise _StepFailed(step, exc.code()) from None
        except OSError as exc:
            raise _StepFailed(step, f"oserror_{exc.errno or 0}") from None

    def _run_step(self, step: str, fn) -> bool:
        started = time.monotonic()
        try:
            fn()
        except _StepTimeout:
            elapsed = time.monotonic() - started
            self.step_seconds[step] = elapsed
            self._print(f"step {step} ok=False timeout=True seconds={elapsed:.3f}")
            raise
        except _StepFailed as exc:
            elapsed = time.monotonic() - started
            self.step_seconds[step] = elapsed
            self._print(f"step {step} ok=False timeout=False seconds={elapsed:.3f}")
            self._print(f"error step={step} code={exc.code}")
            raise
        except Exception as exc:
            elapsed = time.monotonic() - started
            self.step_seconds[step] = elapsed
            self._print(f"step {step} ok=False timeout=False seconds={elapsed:.3f}")
            self._print(f"error step={step} code={type(exc).__name__}")
            raise _StepFailed(step, type(exc).__name__) from None
        elapsed = time.monotonic() - started
        self.step_seconds[step] = elapsed
        self._print(f"step {step} ok=True timeout=False seconds={elapsed:.3f}")
        return True

    def _step_precheck(self) -> None:
        delay = self._delay("precheck")
        if delay:
            self._sleep_local("precheck", delay)
        app = _find_powerpoint(self.args.app)
        self.metrics["powerpoint_installed"] = app is not None
        if app is None:
            raise _StepFailed("precheck", "no_powerpoint")
        self.bundle = _bundle_id(app)
        container = Path.home() / "Library" / "Containers" / self.bundle / "Data"
        if not container.is_dir():
            self.metrics["sandbox_tmp_available"] = False
            raise _StepFailed("precheck", "no_container")
        tmp_dir = container / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        self.container_tmp = tmp_dir
        self.metrics["sandbox_tmp_available"] = tmp_dir.is_dir()
        self.metrics["ae_tmp_dirs_before"] = _count_prefix_entries(tmp_dir, PREFIX)

    def _read_state_counts(self, step: str, timeout: float) -> tuple[bool, int, int]:
        out = self._call(step, script_state_counts(self.bundle), timeout=timeout).strip()
        parts = out.split()
        if len(parts) != 3:
            raise _StepFailed(step, "bad_count_reply")
        try:
            running_flag, total, ae_count = (int(part) for part in parts)
        except ValueError:
            raise _StepFailed(step, "bad_count_reply") from None
        return running_flag == 1, total, ae_count

    def _step_state_before(self) -> None:
        delay = self._delay("state_before")
        if delay:
            self._sleep_local("state_before", delay)
        running, total, ae_count = self._read_state_counts("state_before", self.main_call_timeout)
        self.metrics["powerpoint_running_before"] = running
        self.metrics["docs_total_before"] = total
        self.metrics["ae_open_docs_before"] = ae_count
        self.was_running = running

    def _step_prepare_copy(self) -> None:
        delay = self._delay("prepare_copy")
        if delay:
            self._sleep_local("prepare_copy", delay)
        if self.container_tmp is None:
            raise _StepFailed("prepare_copy", "no_container")
        token = secrets.token_hex(4)
        work = self.container_tmp / f"ae-accept-{os.getpid()}-{token}"
        work.mkdir(mode=0o700)
        self.work = work
        self.work_created = True
        copy = work / f"ae-{token}.pptx"
        _load_pptx_build().build_deck(_synthetic_spec(), copy)
        copy.chmod(0o600)
        self.copy = copy
        self.pdf = work / "export.pdf"
        self.metrics["copy_created"] = copy.is_file() and copy.stat().st_size > 0

    def _step_open_copy(self) -> None:
        if self.copy is None:
            raise _StepFailed("open_copy", "no_copy")
        self.may_be_open = True
        self._call("open_copy", script_open_copy(self.bundle, self.copy, self._delay("open_copy")))
        self.metrics["copy_opened"] = True

    def _step_export_pdf(self) -> None:
        if self.copy is None or self.pdf is None:
            raise _StepFailed("export_pdf", "no_copy")
        self._call("export_pdf", script_export_pdf(self.bundle, self.copy, self.pdf, self._delay("export_pdf")))
        self.metrics["export_completed"] = True

    def _step_verify_pdf(self) -> None:
        delay = self._delay("verify_pdf")
        if delay:
            self._sleep_local("verify_pdf", delay)
        pdf = self.pdf
        valid = False
        if pdf is not None and pdf.is_file() and pdf.stat().st_size > 0:
            with pdf.open("rb") as fh:
                valid = fh.read(5) == b"%PDF-"
        self.metrics["pdf_valid"] = valid

    def _close_copy_once(self, timeout: float) -> str:
        assert self.copy is not None
        try:
            return _run_osascript(
                self.osascript,
                _wrap_timeout(script_close_copy(self.bundle, self.copy), timeout),
                timeout,
            ).strip()
        except subprocess.TimeoutExpired:
            return "timeout"
        except (_OsascriptError, OSError):
            return "error"

    def _powerpoint_running_now(self, timeout: float) -> bool:
        try:
            out = _run_osascript(self.osascript, script_running(self.bundle), timeout).strip()
            return out == "true"
        except (subprocess.TimeoutExpired, _OsascriptError, OSError):
            return False

    def _cleanup_close(self) -> None:
        started = time.monotonic()
        timed_out = False
        attempts = 0
        if self.copy is not None and self.may_be_open:
            budget = self.cleanup_call_timeout * CLOSE_ATTEMPTS + CLOSE_RETRY_SECONDS * CLOSE_ATTEMPTS + 5.0
            close_deadline = started + budget
            if self._powerpoint_running_now(
                min(self.cleanup_call_timeout, max(0.5, close_deadline - time.monotonic()))
            ):
                absent = 0
                required_absent = 2 if self.needs_double_absent else 1
                for _ in range(CLOSE_ATTEMPTS):
                    now = time.monotonic()
                    if now >= close_deadline:
                        timed_out = True
                        break
                    attempts += 1
                    timeout = min(self.cleanup_call_timeout, max(0.1, close_deadline - now))
                    state = self._close_copy_once(timeout)
                    if state == "timeout":
                        timed_out = True
                        absent = 0
                    elif state == "closed":
                        self.metrics["close_confirmed"] = True
                        break
                    elif state == "absent":
                        absent += 1
                        if absent >= required_absent:
                            self.metrics["close_confirmed"] = True
                            break
                    else:
                        absent = 0
                    remaining = close_deadline - time.monotonic()
                    if remaining > 0:
                        time.sleep(min(CLOSE_RETRY_SECONDS, remaining))
            else:
                self.metrics["close_confirmed"] = True
        else:
            self.metrics["close_confirmed"] = True
        elapsed = time.monotonic() - started
        ok = bool(self.metrics["close_confirmed"])
        self._print(f"step close_copy ok={_format_value(ok)} timeout={_format_value(timed_out)} seconds={elapsed:.3f}")

    def _cleanup_remove(self) -> None:
        started = time.monotonic()
        removed_ok = True
        if self.work is not None and self.work.exists():
            if self.metrics["close_confirmed"]:
                try:
                    shutil.rmtree(self.work)
                except OSError:
                    pass
            removed_ok = not self.work.exists()
        self.metrics["workdir_removed"] = removed_ok
        elapsed = time.monotonic() - started
        self._print(f"step remove_workdir ok={_format_value(removed_ok)} timeout=False seconds={elapsed:.3f}")

    def _cleanup_quit_idle(self) -> None:
        started = time.monotonic()
        timed_out = False
        if not self.was_running and self.metrics["close_confirmed"] and self.copy is not None:
            try:
                _run_osascript(
                    self.osascript,
                    script_quit_if_idle(self.bundle),
                    self.cleanup_call_timeout,
                )
            except subprocess.TimeoutExpired:
                timed_out = True
            except (_OsascriptError, OSError):
                pass
            poll_deadline = time.monotonic() + QUIT_WAIT_SECONDS
            while time.monotonic() < poll_deadline:
                if not self._powerpoint_running_now(min(2.0, self.cleanup_call_timeout)):
                    break
                time.sleep(0.25)
        elapsed = time.monotonic() - started
        self._print(f"step quit_idle ok=True timeout={_format_value(timed_out)} seconds={elapsed:.3f}")

    def _cleanup_state_after(self) -> None:
        started = time.monotonic()
        timed_out = False
        if self.container_tmp is not None and self.metrics["powerpoint_installed"]:
            timeout = self.cleanup_call_timeout
            try:
                running, total, ae_count = self._read_state_counts("state_after", timeout)
                self.metrics["powerpoint_running_after"] = running
                self.metrics["docs_total_after"] = total
                self.metrics["ae_open_docs_after"] = ae_count
            except _StepTimeout:
                timed_out = True
                self.metrics["ae_open_docs_after"] = -1
                self.metrics["other_docs_delta"] = -1
            except _StepFailed:
                self.metrics["ae_open_docs_after"] = -1
            self.metrics["ae_tmp_dirs_after"] = _count_prefix_entries(self.container_tmp, PREFIX)
        else:
            self.metrics["powerpoint_running_after"] = self.metrics["powerpoint_running_before"]
            self.metrics["ae_tmp_dirs_after"] = self.metrics["ae_tmp_dirs_before"]
            self.metrics["docs_total_after"] = self.metrics["docs_total_before"]
        other_before = self.metrics["docs_total_before"] - self.metrics["ae_open_docs_before"]
        other_after = self.metrics["docs_total_after"] - self.metrics["ae_open_docs_after"]
        if not timed_out and self.metrics["ae_open_docs_after"] >= 0:
            self.metrics["other_docs_delta"] = other_after - other_before
        elapsed = time.monotonic() - started
        ok = not timed_out and self.metrics["ae_open_docs_after"] >= 0
        self._print(f"step state_after ok={_format_value(ok)} timeout={_format_value(timed_out)} seconds={elapsed:.3f}")

    def _cleanup(self) -> None:
        blocked = False
        old_mask = None
        if hasattr(signal, "pthread_sigmask") and threading.current_thread() is threading.main_thread():
            try:
                old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
                blocked = True
            except OSError:
                blocked = False
        try:
            self._cleanup_close()
            self._cleanup_remove()
            self._cleanup_quit_idle()
            self._cleanup_state_after()
        finally:
            if blocked and old_mask is not None:
                signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)

    def run(self) -> int:
        main_steps = (
            ("precheck", self._step_precheck),
            ("state_before", self._step_state_before),
            ("prepare_copy", self._step_prepare_copy),
            ("open_copy", self._step_open_copy),
            ("export_pdf", self._step_export_pdf),
            ("verify_pdf", self._step_verify_pdf),
        )
        timeout_exc: _StepTimeout | None = None
        interrupted = False
        try:
            for step, fn in main_steps:
                try:
                    self._run_step(step, fn)
                except _StepTimeout as exc:
                    timeout_exc = exc
                    if step in ("open_copy", "export_pdf"):
                        self.needs_double_absent = True
                    break
                except _StepFailed:
                    if step in ("open_copy", "export_pdf"):
                        self.needs_double_absent = True
                    break
        except KeyboardInterrupt:
            interrupted = True
            self.needs_double_absent = True
        finally:
            try:
                self._cleanup()
            except Exception:
                self.metrics["close_confirmed"] = False
        for key in (
            "powerpoint_installed",
            "sandbox_tmp_available",
            "powerpoint_running_before",
            "docs_total_before",
            "ae_open_docs_before",
            "ae_tmp_dirs_before",
            "docs_total_after",
            "ae_open_docs_after",
            "ae_tmp_dirs_after",
            "other_docs_delta",
            "powerpoint_running_after",
        ):
            self._print(f"metric {key}={_format_value(self.metrics[key])}")
        expectations = default_expectations(self.metrics)
        expectations = apply_fault_injection(expectations, self.args.inject_fault)
        checks = evaluate_checks(self.metrics, expectations)
        for check in checks:
            self._print(
                f"check {check.name} expected={_format_value(check.expected)} "
                f"actual={_format_value(check.actual)} ok={_format_value(check.ok)}"
            )
        all_ok = all(check.ok for check in checks) and not interrupted
        total_seconds = time.monotonic() - self.started
        if timeout_exc is not None:
            self._print(
                f"summary ok=False timeout=True timeout_step={timeout_exc.step} "
                f"timeout_kind={timeout_exc.kind} seconds={total_seconds:.3f}"
            )
            return EXIT_TIMEOUT
        if interrupted:
            self._print(
                f"summary ok=False timeout=False timeout_step=none timeout_kind=none seconds={total_seconds:.3f}"
            )
            return EXIT_FAILED
        self._print(
            f"summary ok={_format_value(all_ok)} timeout=False timeout_step=none timeout_kind=none seconds={total_seconds:.3f}"
        )
        return EXIT_OK if all_ok else EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PowerPoint 真机手动验收（仅 macOS + PowerPoint；只用合成稿；不进 verify.py 与 CI）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--osascript", default="osascript", help="osascript 可执行文件路径（默认 osascript）")
    parser.add_argument("--app", default=None, help="Microsoft PowerPoint.app 路径（默认自动查找）")
    parser.add_argument("--max-call-seconds", type=float, default=None, help="主流程单次调用超时上限（秒，默认 60）")
    parser.add_argument("--timeout-scale", type=float, default=1.0, help="主流程单次调用超时缩放系数（默认 1.0）")
    parser.add_argument(
        "--total-seconds", type=float, default=DEFAULT_TOTAL_SECONDS, help="主流程总期限秒数（默认 180）"
    )
    parser.add_argument(
        "--cleanup-call-seconds", type=float, default=None, help="清理阶段单次调用超时秒数（默认 5–20）"
    )
    parser.add_argument("--hang-step", choices=MAIN_STEP_NAMES, default=None, help="让指定主流程步骤额外挂住")
    parser.add_argument(
        "--hang-seconds", type=float, default=DEFAULT_HANG_SECONDS, help="--hang-step 挂住秒数（默认 60）"
    )
    parser.add_argument(
        "--step-delay", action="append", default=[], metavar="STEP=SECONDS", help="指定步骤额外等待秒数，可重复"
    )
    parser.add_argument(
        "--inject-fault", action="append", default=[], choices=CHECK_NAMES, help="把指定判定期望值改错，可重复"
    )
    parser.add_argument("--list-checks", action="store_true", help="列出全部判定名并退出（不接触 PowerPoint）")
    return parser


def main(argv: list[str] | None = None, out=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    if args.list_checks:
        for name in CHECK_NAMES:
            print(name, file=stream)
        return EXIT_OK
    if sys.platform != "darwin":
        print(f"skip platform={sys.platform} ok=True reason=non_macos", file=stream, flush=True)
        return EXIT_OK
    try:
        _parse_delays(args.step_delay)
        if not math.isfinite(args.total_seconds) or args.total_seconds <= 0:
            raise ValueError("invalid_total_seconds")
        if not math.isfinite(args.hang_seconds) or args.hang_seconds < 0:
            raise ValueError("invalid_hang_seconds")
        runner = AcceptanceRunner(args, stream)
    except ValueError as exc:
        print(f"error step=args code={exc}", file=stream, flush=True)
        return EXIT_FAILED
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())

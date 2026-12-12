"""保险箱闲置自动上锁的配置与守护进程状态管理。

所有文件均位于 AE_HOME 下，仅保存闲置时长、守护进程 PID 与解锁时间等元数据，
绝不保存任何隐私审阅的标识、名称、路径或批注信息。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fsutil  # noqa: E402
import ledger  # noqa: E402
import vault  # noqa: E402

CONFIG_FILE = "vault-config.json"
STATE_FILE = ".vault-daemon.json"
LOCK_FILE = ".vault-daemon.lock"
DEFAULT_IDLE_TIMEOUT_MINUTES = 30
DEFAULT_IDLE_TIMEOUT_SECONDS = DEFAULT_IDLE_TIMEOUT_MINUTES * 60
MIN_IDLE_TIMEOUT_MINUTES = 1
MAX_IDLE_TIMEOUT_MINUTES = 10080
IDLE_TIMEOUT_ENV = "AE_VAULT_IDLE_TIMEOUT_SECONDS"
POLL_INTERVAL_ENV = "AE_VAULT_POLL_INTERVAL_SECONDS"
DEFAULT_MAX_POLL_SECONDS = 5.0
MIN_POLL_SECONDS = 0.05


def _home(home: Path | None = None) -> Path:
    return vault._home(home)


def config_path(home: Path | None = None) -> Path:
    return _home(home) / CONFIG_FILE


def state_path(home: Path | None = None) -> Path:
    return _home(home) / STATE_FILE


def lock_path(home: Path | None = None) -> Path:
    return _home(home) / LOCK_FILE


def _valid_positive_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _normalize_seconds(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def load_config(home: Path | None = None) -> dict[str, Any]:
    """只读读取保险箱配置；配置文件不存在时返回默认值，不创建目录或文件。"""
    path = config_path(home)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"version": 1, "idleTimeoutSeconds": DEFAULT_IDLE_TIMEOUT_SECONDS}
    except OSError:
        raise vault.VaultError("config-invalid") from None
    try:
        doc = json.loads(raw)
    except ValueError:
        raise vault.VaultError("config-invalid") from None
    if not isinstance(doc, dict):
        raise vault.VaultError("config-invalid")
    seconds = _valid_positive_number(doc.get("idleTimeoutSeconds"))
    if seconds is None:
        raise vault.VaultError("config-invalid")
    return {"version": 1, "idleTimeoutSeconds": _normalize_seconds(seconds)}


def save_config(idle_timeout_seconds: int | float, home: Path | None = None) -> dict[str, Any]:
    """校验并原子写入保险箱闲置时长配置（仅含版本与秒数，权限 0600）。"""
    seconds = _valid_positive_number(idle_timeout_seconds)
    if seconds is None:
        raise vault.VaultError("invalid-idle-timeout")
    root = _home(home)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    normalized = _normalize_seconds(seconds)
    doc = {"version": 1, "idleTimeoutSeconds": normalized}
    fsutil.atomic_write(
        root / CONFIG_FILE,
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        prefix=".vault-config-",
    )
    return doc


def parse_idle_timeout_minutes(raw: str) -> int:
    """解析命令行传入的分钟数（1..10080 的十进制正整数）。"""
    text = (raw or "").strip()
    if not text.isascii() or not text.isdigit():
        raise vault.VaultError("invalid-idle-timeout")
    minutes = int(text)
    if not (MIN_IDLE_TIMEOUT_MINUTES <= minutes <= MAX_IDLE_TIMEOUT_MINUTES):
        raise vault.VaultError("invalid-idle-timeout")
    return minutes


def set_idle_timeout_minutes(minutes: int, home: Path | None = None) -> dict[str, Any]:
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise vault.VaultError("invalid-idle-timeout")
    if not (MIN_IDLE_TIMEOUT_MINUTES <= minutes <= MAX_IDLE_TIMEOUT_MINUTES):
        raise vault.VaultError("invalid-idle-timeout")
    return save_config(minutes * 60, home=home)


def _env_positive_float(name: str) -> float | None:
    if not os.environ.get("AE_HOME"):
        return None
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        return _valid_positive_number(float(raw.strip()))
    except ValueError:
        return None


def effective_idle_timeout_seconds(home: Path | None = None) -> int | float:
    """当前生效的闲置自动上锁时长（秒）。测试环境可通过环境变量注入短时长。"""
    injected = _env_positive_float(IDLE_TIMEOUT_ENV)
    if injected is not None:
        return _normalize_seconds(injected)
    return load_config(home)["idleTimeoutSeconds"]


def poll_interval_seconds(idle_timeout: float) -> float:
    """守护进程轮询周期（秒）：默认按闲置时长自适应，测试可注入。"""
    injected = _env_positive_float(POLL_INTERVAL_ENV)
    if injected is not None:
        return injected
    return min(DEFAULT_MAX_POLL_SECONDS, max(MIN_POLL_SECONDS, float(idle_timeout) / 4.0))


def config_summary(home: Path | None = None) -> dict[str, Any]:
    seconds = effective_idle_timeout_seconds(home)
    minutes: int | float = seconds // 60 if isinstance(seconds, int) and seconds % 60 == 0 else round(seconds / 60.0, 4)
    return {"idleTimeoutMinutes": minutes, "idleTimeoutSeconds": seconds}


def read_state(home: Path | None = None) -> dict[str, Any] | None:
    """只读读取守护进程状态文件（仅含 version/pid/unlockedAt/idleTimeoutSeconds）。"""
    path = state_path(home)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    pid = doc.get("pid")
    unlocked_at = doc.get("unlockedAt")
    timeout = _valid_positive_number(doc.get("idleTimeoutSeconds"))
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or isinstance(unlocked_at, bool)
        or not isinstance(unlocked_at, (int, float))
        or not math.isfinite(float(unlocked_at))
        or timeout is None
    ):
        return None
    return {
        "version": 1,
        "pid": pid,
        "unlockedAt": float(unlocked_at),
        "idleTimeoutSeconds": _normalize_seconds(timeout),
    }


def _read_lock_pid(home: Path | None = None) -> int | None:
    try:
        raw = lock_path(home).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw.isascii() or not raw.isdigit():
        return None
    pid = int(raw)
    return pid if pid > 0 else None


def _write_lock_pid(fd: int, pid: int) -> None:
    with contextlib.suppress(OSError):
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, f"{pid}\n".encode("ascii"))
        os.fsync(fd)


def _write_state(home: Path, *, pid: int, unlocked_at: float, idle_timeout_seconds: int | float) -> None:
    doc = {
        "version": 1,
        "pid": pid,
        "unlockedAt": unlocked_at,
        "idleTimeoutSeconds": _normalize_seconds(float(idle_timeout_seconds)),
    }
    fsutil.atomic_write(
        home / STATE_FILE,
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        prefix=".vault-daemon-",
    )


def _cleanup_state(home: Path, pid: int) -> None:
    state = read_state(home)
    if state is None or state["pid"] == pid:
        with contextlib.suppress(OSError):
            (home / STATE_FILE).unlink(missing_ok=True)


def is_lock_held(home: Path | None = None) -> bool:
    """无副作用探测守护进程锁是否正被存活进程持有。"""
    path = lock_path(home)
    try:
        with fsutil.flocked(path, exclusive=True, nonblocking=True, nofollow=True, create=False):
            return False
    except BlockingIOError:
        return True
    except OSError:
        return False


def status(home: Path | None = None) -> dict[str, Any]:
    """守护进程运行状态摘要（不含任何审阅信息，不创建目录或文件）。"""
    state = read_state(home)
    running = state is not None and ledger.pid_alive(state["pid"]) and is_lock_held(home)
    return {
        "running": running,
        "pid": state["pid"] if running else None,
        "unlockedAt": state["unlockedAt"] if running else None,
    }


def vault_status_payload(vault_status: vault.VaultStatus, home: Path | None = None) -> dict[str, Any]:
    """给 ae.py vault status --json 与总览首页复用的不含审阅信息的摘要。"""
    return {
        **vault_status.as_dict(),
        **config_summary(home),
        "daemon": status(home),
    }


def start(home: Path | None = None, *, unlocked_at: float | None = None, wait_timeout: float = 5.0) -> dict[str, Any]:
    """启动本机保险箱守护进程（后台独立进程，幂等）。"""
    resolved = _home(home)
    current = status(resolved)
    if current["running"]:
        return current
    start_ts = time.time() if unlocked_at is None else float(unlocked_at)
    env = {**os.environ, "AE_HOME": str(resolved)}
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "run",
        "--home",
        str(resolved),
        "--unlocked-at",
        repr(start_ts),
    ]
    try:
        proc = subprocess.Popen(
            command,
            cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        return status(resolved)
    threading.Thread(target=proc.wait, daemon=True).start()
    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        info = read_state(resolved)
        if info is not None and info["pid"] == proc.pid and is_lock_held(resolved):
            return status(resolved)
        if proc.poll() is not None:
            break
        time.sleep(0.02)
    return status(resolved)


def stop(home: Path | None = None, *, timeout: float = 5.0) -> bool:
    """停止本机保险箱守护进程并清理状态文件。守护进程自身调用时直接返回。"""
    resolved = _home(home)
    state = read_state(resolved)
    lock_pid = _read_lock_pid(resolved) if is_lock_held(resolved) else None
    target_pid = lock_pid if lock_pid is not None else (state["pid"] if state is not None else None)
    if target_pid == os.getpid():
        return True
    if target_pid is not None and is_lock_held(resolved):
        with contextlib.suppress(OSError):
            os.kill(target_pid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and is_lock_held(resolved):
            time.sleep(0.02)
        if is_lock_held(resolved) and _read_lock_pid(resolved) == target_pid:
            with contextlib.suppress(OSError):
                os.kill(target_pid, signal.SIGKILL)
            kill_deadline = time.monotonic() + 1.0
            while time.monotonic() < kill_deadline and is_lock_held(resolved):
                time.sleep(0.02)
    stopped = not is_lock_held(resolved)
    if stopped:
        with contextlib.suppress(OSError):
            (resolved / STATE_FILE).unlink(missing_ok=True)
    return stopped


def _safe_effective_timeout(home: Path, fallback: int | float) -> int | float:
    try:
        return effective_idle_timeout_seconds(home)
    except vault.VaultError:
        return fallback


def private_reviews_activity(mount: Path, home: Path) -> tuple[float | None, bool]:
    """返回卷内所有隐私审阅的 (最近活动时间戳, 是否有接收会话正在处理)。

    活动时间戳严格沿用 review_overview.last_activity 口径；
    处理状态检查 notes_store.handoff_state 与 analysis_store.agent_busy。
    """
    import analysis_store
    import notes_store
    import review_overview
    import vault_reviews

    try:
        registered = ledger.entries(root=mount)
    except (OSError, ledger.LedgerError):
        return None, False

    latest: float | None = None
    busy = False
    for entry in registered.values():
        directory = Path(entry["dir"])
        try:
            if vault_reviews.review_root(directory, home) != mount:
                continue
        except vault.VaultError:
            continue
        if not directory.is_dir():
            continue
        activity = review_overview.last_activity(directory)
        if activity is not None and (latest is None or activity > latest):
            latest = activity
        if busy:
            continue
        try:
            handoff = notes_store.handoff_state(directory, full=False)
            if (
                handoff.get("error")
                or handoff.get("claimed")
                or handoff.get("reviewing")
                or analysis_store.agent_busy(directory)
            ):
                busy = True
        except (OSError, ValueError):
            busy = True
    return latest, busy


def run_daemon(home: Path, *, unlocked_at: float | None = None) -> int:
    """守护进程主循环：监控卷解锁态并在闲置到期后走标准上锁流程。"""
    import vault_reviews

    resolved = _home(home)
    if not resolved.is_dir():
        return 0
    stop_event = threading.Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(OSError, ValueError):
            signal.signal(sig, _handle_signal)

    try:
        lock_ctx = fsutil.flocked(resolved / LOCK_FILE, exclusive=True, nonblocking=True, nofollow=True)
        lock_fd = lock_ctx.__enter__()
    except (BlockingIOError, OSError):
        return 0

    pid = os.getpid()
    start_wall = time.time() if unlocked_at is None else float(unlocked_at)
    last_active_wall = start_wall
    last_active_mono = time.monotonic() - max(0.0, time.time() - start_wall)
    idle_timeout = _safe_effective_timeout(resolved, DEFAULT_IDLE_TIMEOUT_SECONDS)
    try:
        _write_lock_pid(lock_fd, pid)
        _write_state(resolved, pid=pid, unlocked_at=start_wall, idle_timeout_seconds=idle_timeout)
        written_timeout = idle_timeout
        while not stop_event.is_set():
            if not resolved.is_dir():
                break
            idle_timeout = _safe_effective_timeout(resolved, idle_timeout)
            if idle_timeout != written_timeout:
                with contextlib.suppress(OSError):
                    _write_state(resolved, pid=pid, unlocked_at=start_wall, idle_timeout_seconds=idle_timeout)
                    written_timeout = idle_timeout
            try:
                box = vault.Vault(resolved)
                with box.operation_lock(exclusive=False):
                    st = box.status()
                    if not st.exists or not st.unlocked:
                        break
                    latest_activity, busy = private_reviews_activity(box.mount, box.home)
            except vault.VaultError as exc:
                if exc.code in ("absent", "mount-conflict", "unsupported", "unsafe-path"):
                    break
                stop_event.wait(poll_interval_seconds(float(idle_timeout)))
                continue

            now_wall = time.time()
            now_mono = time.monotonic()
            if busy:
                last_active_wall = max(last_active_wall, now_wall)
                last_active_mono = now_mono
                should_lock = False
            else:
                if latest_activity is not None and latest_activity > last_active_wall:
                    last_active_wall = latest_activity
                    age = max(0.0, now_wall - latest_activity)
                    last_active_mono = now_mono - age
                elapsed = min(now_wall - last_active_wall, now_mono - last_active_mono)
                should_lock = elapsed >= float(idle_timeout)

            if should_lock and not stop_event.is_set():
                try:
                    result = vault_reviews.lock(box)
                except vault.VaultError as exc:
                    if exc.code in ("absent", "mount-conflict", "unsupported"):
                        break
                    # 未能上锁（有审阅未完全停止或卷被占用）：保持解锁，下一个周期重试，绝不强制卸载。
                else:
                    if not result.unlocked:
                        break
            stop_event.wait(poll_interval_seconds(float(idle_timeout)))
    finally:
        _cleanup_state(resolved, pid)
        lock_ctx.__exit__(None, None, None)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vault_daemon.py")
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--home", type=Path, required=True)
    p_run.add_argument("--unlocked-at", type=float, default=None)
    args = parser.parse_args(argv)
    if args.command == "run":
        home = args.home.expanduser().resolve()
        os.environ["AE_HOME"] = str(home)
        return run_daemon(home, unlocked_at=args.unlocked_at)
    return 2


if __name__ == "__main__":
    sys.exit(main())

"""保险箱内的审阅路径、台账定位和生命周期协调。"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

import fsutil
import ledger
import vault

MATERIALS_DIR = "materials"
SERVING_LOCK = ".annotation-serving.lock"
TEMP_DIR = vault.TEMP_DIR
RECORD_FILE = "report-record.json"  # 报告旁的核验记录，总览从这里读用途与受众


def temp_dir(root: Path, home: Path | None = None) -> Path:
    """确保并返回卷内临时区 <mount>/.tmp。"""
    tmp = root / TEMP_DIR
    if not vault.contains_path(tmp, home) or tmp.is_symlink():
        raise vault.VaultError("unsafe-path")
    tmp.mkdir(mode=0o700, exist_ok=True)
    if tmp.is_symlink() or not tmp.is_dir():
        raise vault.VaultError("unsafe-path")
    return tmp


def temp_dir_for(*paths: Path | None, home: Path | None = None) -> Path | None:
    """若任一路径位于保险箱内，返回卷内临时区；否则返回 None（走系统默认临时目录）。"""
    in_vault = False
    for item in paths:
        if item is not None and vault.contains_path(Path(item), home):
            in_vault = True
    if not in_vault:
        return None
    mount = vault.mount_path(home)
    if not mount.is_dir() or mount.is_symlink():
        raise vault.VaultError("vault-locked")
    return temp_dir(mount, home=home)


def subprocess_temp_env(temp_root: Path, base: dict[str, str] | None = None) -> dict[str, str]:
    """返回把 TMPDIR/TEMP/TMP 全指向卷内临时区的环境变量字典。"""
    env = dict(os.environ if base is None else base)
    target = str(temp_root)
    env["TMPDIR"] = target
    env["TEMP"] = target
    env["TMP"] = target
    return env


def review_root(path: Path, home: Path | None = None) -> Path | None:
    """识别审阅台账根，即使卷处于上锁状态；拒绝将卷根和内部目录作为审阅。"""
    if not vault.contains_path(path, home):
        return None
    mount = vault.mount_path(home)
    try:
        relative = Path(path).expanduser().resolve().relative_to(mount)
    except ValueError:
        raise vault.VaultError("unsafe-path") from None
    if not relative.parts or relative.parts[0].casefold() in {
        MATERIALS_DIR,
        TEMP_DIR,
        ledger.LEDGER_FILE,
        ledger.LOCK_FILE,
        ".metadata_never_index",
    }:
        raise vault.VaultError("unsafe-path")
    return mount


@contextlib.contextmanager
def operation(path: Path):
    """Hold the vault open while admitting work or accessing private review files."""
    root = review_root(path)
    if root is None:
        yield None
        return
    if not vault.has_artifacts():
        raise vault.VaultError("vault-locked")
    box = vault.Vault()
    with box.operation_lock(exclusive=False):
        if not box.status().unlocked:
            raise vault.VaultError("vault-locked")
        if review_root(path) != root:
            raise vault.VaultError("unsafe-path")
        yield root


def unlocked_root(home: Path | None = None) -> Path | None:
    """Return the vault ledger root only after verifying the mount."""
    if not vault.supported() or not vault.has_artifacts(home):
        return None
    box = vault.Vault(home)
    return box.mount if box.status().unlocked else None


@contextlib.contextmanager
def lifecycle_read():
    """Prevent mounting, unmounting or moving reviews during a short multi-step operation."""
    if vault.supported() and vault.has_artifacts():
        with vault.Vault().operation_lock(exclusive=False):
            yield
    else:
        yield


def entries() -> dict:
    """Read both ledgers when unlocked, keeping the ordinary entry for an identical ID."""
    normal = ledger.entries()
    root = unlocked_root()
    return {**ledger.entries(root=root), **normal} if root is not None else normal


def get(rid: str) -> dict | None:
    normal = ledger.get(rid)
    if normal is not None:
        return normal
    root = unlocked_root()
    return ledger.get(rid, root=root) if root is not None else None


def forget(key: str) -> tuple[str, dict]:
    """Forget a review entry from the ordinary ledger, or from the vault ledger when unlocked."""
    # 上锁和闲置判断都靠卷内台账找到要协调的审阅。检查与遗忘之间不能再准入服务或等待进程。
    with contextlib.ExitStack() as stack:
        if vault.supported() and vault.has_artifacts():
            stack.enter_context(vault.Vault().operation_lock())
        normal = ledger.entries()
        root = unlocked_root()
        vault_items = ledger.entries(root=root) if root is not None else {}
        available = {**vault_items, **normal}
        try:
            rid = ledger.match_entries(key, available)
        except ledger.UnknownReview as exc:
            if vault.supported() and vault.has_artifacts():
                raise ledger.UnknownReview(f"{exc} {ledger.T('vault.review.unlockHint')}") from None
            raise
        target_root = None if rid in normal else root
        if target_root is not None:
            import serve

            entry = vault_items[rid]
            directory = Path(entry["dir"])
            if review_root(directory) != target_root:
                raise vault.VaultError("unsafe-path")
            try:
                if directory.is_dir():
                    manifest = ledger.read_manifest(directory)
                    if manifest.get("reviewId") == rid:
                        _state, _pid, busy = activity(directory, manifest)
                    else:
                        # 清单损坏或被替换时仍有可能存在活跃服务和等待者。
                        busy = _service_pid(directory) is not None or serve.read_wait(directory)
                    if busy or serving(directory):
                        raise vault.VaultError("forget-active")
                if _port_active(entry):
                    raise vault.VaultError("forget-active")
            except (OSError, OverflowError, TypeError, ValueError):
                raise vault.VaultError("forget-active") from None
        return ledger.forget(rid, root=target_root)


def resolve_dir(arg: str | Path) -> Path:
    """Resolve a path or a unique review ID without exposing locked review metadata."""
    raw = str(arg)
    path = Path(raw).expanduser()
    if fsutil.is_unc_or_device_path(raw, allow_local_extended=True):
        return ledger.resolve_dir(raw)  # 保留命令原有的路径错误。
    if path.exists() or os.sep in raw or "/" in raw or raw.startswith((".", "~")):
        return path
    prefix = raw.strip().lower()
    if not ledger.RID_PREFIX.fullmatch(prefix):
        return path
    available = entries()
    try:
        return Path(available[ledger.match_entries(prefix, available)]["dir"])
    except ledger.UnknownReview as exc:
        if vault.supported() and vault.has_artifacts():
            raise ledger.UnknownReview(f"{exc} {ledger.T('vault.review.unlockHint')}") from None
        raise


def plan_materials(
    report: Path | None,
    script: Path | None,
    *,
    asset_root: Path | None = None,
    assets: set[Path] | None = None,
    pptx_pdf: Path | None = None,
) -> tuple[dict[Path, Path], dict[str, Path], Path | None]:
    """Lay out originals for a copy, keeping the report's relative paths to its assets.

    Returns {relative target: source}, relative paths by manifest key and the asset root. A verification record
    next to the report travels with it.
    """
    files: dict[Path, Path] = {}
    paths: dict[str, Path] = {}
    root_at = None
    if report is not None:
        report = report.resolve()
        assets_from = asset_root.resolve() if asset_root is not None else report.parent
        common = Path(os.path.commonpath((assets_from, report.parent)))
        record = report.with_name(RECORD_FILE)
        companions = {record} if record.is_file() and not record.is_symlink() else set()
        for source in sorted({report, *companions, *(assets or ())}):
            files[Path("report") / source.relative_to(common)] = source
        paths["report"] = Path("report") / report.relative_to(common)
        root_at = Path("report") / assets_from.relative_to(common) if asset_root is not None else None
    for kind, path in (("script", script), ("pptxPdf", pptx_pdf)):
        if path is not None:
            paths[kind] = Path(kind) / path.name
            files[paths[kind]] = path
    return files, paths, root_at


COPY_RECORD = ".material-copies.json"


def material_inventory(directory: Path, relative_paths) -> dict:
    """只认创建副本时写入的文件。目录被重用或原件被替换后，不能再据此清理。"""
    return {
        "version": 1,
        "directory": directory.lstat().st_ino,
        "files": {str(path): (directory / path).lstat().st_ino for path in sorted(relative_paths)},
    }


def record_material_copies(directory: Path, relative_paths) -> None:
    import json

    data = material_inventory(directory, relative_paths)
    fsutil.atomic_write(directory / COPY_RECORD, json.dumps(data, ensure_ascii=False) + "\n", prefix=".material-")


def copy_materials(
    root: Path,
    report: Path,
    script: Path | None,
    *,
    asset_root: Path | None = None,
    assets: set[Path] | None = None,
    pptx_pdf: Path | None = None,
) -> tuple[Path, Path | None, Path | None, Path | None, bool]:
    """Copy external originals and used assets, retaining the report's relative paths."""
    if any(path is not None and not path.is_file() for path in (report, script, pptx_pdf)):
        raise vault.VaultError("material-missing")
    copy_report = not vault.contains_path(report) or (asset_root is not None and not vault.contains_path(asset_root))
    copy_script = script is not None and not vault.contains_path(script)
    copy_pdf = pptx_pdf is not None and not vault.contains_path(pptx_pdf)
    if not copy_report and not copy_script and not copy_pdf:
        return report, script, asset_root, pptx_pdf, False
    materials = root / MATERIALS_DIR
    if not vault.contains_path(materials) or materials.is_symlink():
        raise vault.VaultError("unsafe-path")
    materials.mkdir(mode=0o700, exist_ok=True)
    files, paths, root_at = plan_materials(
        report if copy_report else None,
        script if copy_script else None,
        asset_root=asset_root,
        assets=assets,
        pptx_pdf=pptx_pdf if copy_pdf else None,
    )
    copy_root = Path(tempfile.mkdtemp(prefix="review-", dir=materials))
    try:
        for relative, source in files.items():
            target = copy_root / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        record_material_copies(copy_root, files)
    except BaseException:
        shutil.rmtree(copy_root)
        raise
    if "report" in paths:
        report = copy_root / paths["report"]
        asset_root = copy_root / root_at if root_at is not None else None
    if "script" in paths:
        script = copy_root / paths["script"]
    if "pptxPdf" in paths:
        pptx_pdf = copy_root / paths["pptxPdf"]
    return report, script, asset_root, pptx_pdf, True


def require_materials(review_dir: Path, manifest: dict | None = None, *, home: Path | None = None) -> None:
    """Refuse to register a directory as a private review when its original material is not inside the vault."""
    if review_root(review_dir, home) is None:
        return
    data = manifest if manifest is not None else ledger.read_manifest(review_dir)
    if not isinstance(data, dict) or not data:
        raise vault.VaultError("material-missing")
    if (data.get("format") or {}).get("report") == "video":
        import video_review

        version_id = str((data.get("video") or {}).get("currentVersionId") or "V1")
        try:
            media = video_review.media_path(review_dir, data, version_id)
        except video_review.MediaError:
            raise vault.VaultError("material-missing") from None
        if not media.is_file() or not vault.contains_path(media, home):
            raise vault.VaultError("material-missing")
        return
    if "sourcesRel" in data:
        rel, absolute = data.get("sourcesRel") or {}, data.get("sources") or {}
    else:
        rel, absolute = data.get("sources") or {}, data.get("sourcesAbs") or {}
    if not isinstance(rel, dict):
        rel = {}
    if not isinstance(absolute, dict):
        absolute = {}

    def _resolve_in_vault(kind: str) -> Path | None:
        candidates: list[Path] = []
        if isinstance(rel.get(kind), str) and rel[kind]:
            candidates.append(review_dir / rel[kind])
        if isinstance(absolute.get(kind), str) and absolute[kind]:
            candidates.append(Path(absolute[kind]))
        if not candidates:
            return None
        for candidate in candidates:
            if candidate.is_file() and vault.contains_path(candidate, home):
                return candidate.resolve()
        raise vault.VaultError("material-missing")

    if _resolve_in_vault("report") is None:
        raise vault.VaultError("material-missing")
    _resolve_in_vault("script")
    if (data.get("pptx") or {}).get("renderer", {}).get("source") == "external-pdf":
        if _resolve_in_vault("pptxPdf") is None:
            raise vault.VaultError("material-missing")


def serving(directory: Path) -> bool:
    """状态文件丢失时，临时端口上的服务也会持有审阅目录的共享锁。"""
    try:
        with fsutil.flocked(directory / SERVING_LOCK, exclusive=True, nonblocking=True, create=False, nofollow=True):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _port_active(entry: dict) -> bool:
    """服务状态文件丢失时仍须检查台账专属端口，避免把运行中的服务遗忘或卸载。"""
    import serve

    port = entry.get("port")
    return type(port) is int and serve.probe(port) is not None


def _service_pid(directory: Path) -> int | None:
    import serve

    pid = (serve.read_status(directory) or {}).get("pid")
    if type(pid) is int and pid >= 2**31:
        raise ValueError("invalid-service-pid")
    return pid if type(pid) is int and ledger.pid_alive(pid) else None


def activity(directory: Path, manifest: dict) -> tuple[str, int | None, bool]:
    """Report the review's stop state, its live service pid, and whether any work still needs a coordinated stop."""
    import analysis_store
    import notes_store
    import review_stop
    import serve

    state = review_stop.status(directory, manifest=manifest)["state"]
    pid = _service_pid(directory)
    handoff = notes_store.handoff_state(directory, full=False, manifest=manifest)
    busy = (
        state in ("stopping", "incomplete")
        or pid is not None
        or serve.read_wait(directory)
        or handoff.get("error")
        or handoff.get("claimed")
        or handoff.get("reviewing")
        or analysis_store.agent_busy(directory)
    )
    return state, pid, bool(busy)


def wait_for_exit(pid: int, timeout: float) -> bool:
    """Wait briefly for a service that has already acknowledged its stop."""
    deadline = time.monotonic() + timeout
    while ledger.pid_alive(pid):
        if time.monotonic() >= deadline:
            # 服务由别的进程启动，父进程可能还没 wait。僵尸不能继续访问卷。
            try:
                result = subprocess.run(
                    ["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, timeout=1
                )
            except (OSError, subprocess.TimeoutExpired):
                return False
            return result.stdout.strip().startswith("Z") or not ledger.pid_alive(pid)
        time.sleep(0.02)
    return True


def lock(box: vault.Vault, *, timeout: float = 10.0, still_idle: Callable[[], bool] | None = None) -> vault.VaultStatus:
    """Coordinate all private reviews before detaching. Reuse this for manual and idle locking."""
    import review_stop
    import serve
    import vault_daemon

    with box.operation_lock():
        status = box.status()
        if not status.unlocked:
            result = box.lock()
        elif still_idle is not None and not still_idle():
            return status
        else:
            failed: list[dict] = []
            try:
                registered = ledger.entries(root=box.mount)
            except (OSError, ledger.LedgerError):
                raise vault.VaultError("review-ledger-unavailable") from None
            for rid, entry in registered.items():
                directory = Path(entry["dir"])
                name = rid
                try:
                    if review_root(directory, box.home) != box.mount:
                        raise vault.VaultError("unsafe-path")
                    if not directory.is_dir():
                        if _port_active(entry):
                            raise ValueError("service-status-unavailable")
                        continue  # Forgettable ledger entry. No directory can be stopped.
                    manifest = ledger.read_manifest(directory)
                    name = ledger.review_name(manifest) or rid
                    if manifest.get("reviewId") != rid:
                        raise ValueError("review identity mismatch")
                    _state, pid, busy = activity(directory, manifest)
                    if pid is None and (serving(directory) or _port_active(entry)):
                        raise ValueError("service-status-unavailable")
                    if not busy:
                        continue
                    state = serve._stop_review_from_cli(directory, timeout, wait_for_exit=True)
                    if state["state"] != "stopped":
                        reasons = review_stop.public_snapshot(state)["incompleteReasons"]
                        failed.append(
                            {"reviewId": rid, "name": name, "reasons": reasons or {"request": "stop-incomplete"}}
                        )
                    elif pid is not None and not wait_for_exit(pid, min(2.0, timeout)):
                        failed.append({"reviewId": rid, "name": name, "reasons": {"http": "http-status-unconfirmed"}})
                except (OSError, OverflowError, TypeError, ValueError, vault.VaultError):
                    failed.append({"reviewId": rid, "name": name, "reasons": {"request": "review-stop-unavailable"}})
            if failed:
                raise vault.VaultError("reviews-not-stopped", reviews=failed)
            result = box.lock()
    if still_idle is None:  # 自动上锁时调用方本身就是守护进程
        vault_daemon.stop(box.home)
    return result

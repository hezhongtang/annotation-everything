"""保险箱内的审阅路径、台账定位和生命周期协调。"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import time
from pathlib import Path

import fsutil
import ledger
import vault

MATERIALS_DIR = "materials"
TEMP_DIR = vault.TEMP_DIR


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
    with lifecycle_read():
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


def copy_materials(
    root: Path, report: Path, script: Path | None, *, asset_root: Path | None = None, assets: set[Path] | None = None
) -> tuple[Path, Path | None, Path | None, bool]:
    """Copy external originals and used assets, retaining the report's relative paths."""
    if not report.is_file() or (script is not None and not script.is_file()):
        raise vault.VaultError("material-missing")
    copy_report = not vault.contains_path(report) or (asset_root is not None and not vault.contains_path(asset_root))
    copy_script = script is not None and not vault.contains_path(script)
    if not copy_report and not copy_script:
        return report, script, asset_root, False
    materials = root / MATERIALS_DIR
    if not vault.contains_path(materials) or materials.is_symlink():
        raise vault.VaultError("unsafe-path")
    materials.mkdir(mode=0o700, exist_ok=True)
    copy_root = Path(tempfile.mkdtemp(prefix="review-", dir=materials))
    try:
        if copy_report:
            report = report.resolve()
            assets_from = asset_root.resolve() if asset_root is not None else report.parent
            common = Path(os.path.commonpath((assets_from, report.parent)))
            target_root = copy_root / "report"
            for source in sorted({report, *(assets or ())}):
                target = target_root / source.relative_to(common)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            report = target_root / report.relative_to(common)
            asset_root = target_root / assets_from.relative_to(common) if asset_root is not None else None
        if copy_script:
            target = copy_root / "script" / script.name
            target.parent.mkdir(mode=0o700)
            shutil.copyfile(script, target)
            script = target
    except BaseException:
        shutil.rmtree(copy_root)
        raise
    return report, script, asset_root, True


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


def lock(box: vault.Vault, *, timeout: float = 10.0) -> vault.VaultStatus:
    """Coordinate all private reviews before detaching. Reuse this for manual and idle locking."""
    import analysis_store
    import notes_store
    import review_stop
    import serve
    import vault_daemon

    with box.operation_lock():
        if not box.status().unlocked:
            result = box.lock()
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
                        continue  # Forgettable ledger entry. No directory can be stopped.
                    manifest = ledger.read_manifest(directory)
                    name = ledger.review_name(manifest) or rid
                    if manifest.get("reviewId") != rid:
                        raise ValueError("review identity mismatch")
                    state = review_stop.status(directory, manifest=manifest)
                    info = serve.read_status(directory) or {}
                    running = type(info.get("pid")) is int and ledger.pid_alive(info["pid"])
                    handoff = notes_store.handoff_state(directory, full=False, manifest=manifest)
                    if (
                        state["state"] not in ("stopping", "incomplete")
                        and not running
                        and not serve.read_wait(directory)
                        and not handoff.get("error")
                        and not handoff.get("claimed")
                        and not handoff.get("reviewing")
                        and not analysis_store.agent_busy(directory)
                    ):
                        continue
                    state = serve._stop_review_from_cli(directory, timeout, wait_for_exit=True)
                    if state["state"] != "stopped":
                        reasons = review_stop.public_snapshot(state)["incompleteReasons"]
                        failed.append(
                            {"reviewId": rid, "name": name, "reasons": reasons or {"request": "stop-incomplete"}}
                        )
                    elif running:
                        exit_deadline = time.monotonic() + min(2.0, timeout)
                        while ledger.pid_alive(info["pid"]) and time.monotonic() < exit_deadline:
                            time.sleep(0.02)
                except (OSError, ValueError, vault.VaultError):
                    failed.append({"reviewId": rid, "name": name, "reasons": {"request": "review-stop-unavailable"}})
            if failed:
                raise vault.VaultError("reviews-not-stopped", reviews=failed)
            result = box.lock()
    vault_daemon.stop(box.home)
    return result

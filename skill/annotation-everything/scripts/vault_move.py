"""把整份审阅移进或移出保险箱。

两个方向走同一个流程：确认审阅已停止，取得它的全部写入锁，复制审阅目录和材料原件，逐文件校验大小和
哈希，改写记录里的路径，再在两个台账之间转登记。转登记完成前的任何失败都退回移动前的状态，只撤销这次新建
的内容；完成后才删除来源，复制之后又有改动的文件留在原处并告诉审阅人。
"""

from __future__ import annotations

import contextlib
import contextvars
import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import build_viewer
import fsutil
import i18n
import ledger
import notes_store
import review_stop
import serve
import vault
import vault_reviews
import wakeup

try:
    import fcntl
except ImportError:  # Windows 没有保险箱，只需能导入
    fcntl = None

LOCK_WAIT = 5.0
EXIT_WAIT = 2.0
CHUNK = 1024 * 1024
PENDING_FILE = ".move-pending.json"  # 在保险箱内。记录可能因强行中断而留在卷外的明文目录
_cancel: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("vault_move_cancel", default=None)
RESERVED_NAMES = {
    vault_reviews.MATERIALS_DIR,
    vault_reviews.TEMP_DIR,
    ledger.LEDGER_FILE,
    ledger.LOCK_FILE,
    ".metadata_never_index",
}


@dataclass
class Moved:
    """一次成功移动的结果。路径只交给发起移动的审阅人，不写日志。"""

    review_id: str
    name: str
    directory: Path
    port: int
    previous_port: int | None
    originals: list[Path] = field(default_factory=list)  # 移进后仍留在卷外的材料原件
    leftovers: list[Path] = field(default_factory=list)  # 来源位置没能删除或仍需保留的内容
    changed: list[Path] = field(default_factory=list)  # 复制之后又被改动或新增的来源文件，留在原处


@dataclass
class _Review:
    rid: str
    directory: Path
    manifest: dict
    port: int | None
    ledger_root: Path | None  # None 为审阅台账，否则为保险箱台账

    @property
    def name(self) -> str:
        return ledger.review_name(self.manifest) or self.rid[:8]


@dataclass
class _Layout:
    """要复制的文件，以及报告、讲稿和资源根在新位置的路径。"""

    files: dict[Path, Path] = field(default_factory=dict)  # 目标 → 来源
    folders: dict[Path, Path] = field(default_factory=dict)
    sources: dict[str, Path | None] = field(default_factory=lambda: {"report": None, "script": None})
    asset_root: Path | None = None
    aliases: dict[str, str] = field(default_factory=dict)
    originals: list[Path] = field(default_factory=list)
    trees: set[Path] = field(default_factory=set)
    skipped: set[Path] = field(default_factory=set)
    written: dict[Path, tuple[int, ...]] = field(default_factory=dict)

    def rewrite(self, path: Path, text: str) -> None:
        """只改写本次复制的文件。原子替换成功后按新的文件身份校验和回滚。"""
        if self.written.get(path) != _fingerprint(path.lstat()):
            raise vault.VaultError("move-verify-failed")
        fsutil.atomic_write(path, text, prefix=".move-")
        self.written[path] = _fingerprint(path.lstat())

    def rewrite_json(self, path: Path, value) -> None:
        self.rewrite(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def add_tree(self, source: Path, target: Path, *, skip=()) -> None:
        if source in self.trees:
            return
        self.trees.add(source)
        self.skipped.update(skip)
        files, folders = _scan(source, skip)
        self.folders[target] = source
        self.folders.update({target / path.relative_to(source): path for path in folders})
        self.files.update({target / path.relative_to(source): path for path in files})


def _within(path: Path, tree: Path) -> bool:
    """path 是否就是 tree 或在它里面。大小写不敏感的文件系统上按实际位置比较。"""
    return path.is_relative_to(tree) or any(vault._same_location(item, tree) for item in (path, *path.parents))


def _check_cancel() -> None:
    event = _cancel.get()
    if event is not None and event.is_set():
        raise vault.VaultError("cancelled")


def _transient(name: str) -> bool:
    """服务状态和等待标记描述的是原位置上的进程，停止后即使残留也不搬。"""
    return name == ledger.STATUS_FILE or (
        name.startswith(ledger.WAIT_PREFIX) and name.endswith(".json") and name[len(ledger.WAIT_PREFIX) : -5].isdigit()
    )


def _scan(root: Path, skip=()) -> tuple[list[Path], list[Path]]:
    """列出目录里的普通文件和子目录。符号链接和特殊文件无法原样搬走，直接拒绝。"""
    if root.resolve() != root:
        raise vault.VaultError("move-unsupported-file")

    def fail(error):
        raise error

    files, folders = [], []
    for current, names, leaves in os.walk(root, onerror=fail):
        for name in sorted(names + leaves):
            path = Path(current) / name
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                folders.append(path)
            elif stat.S_ISREG(mode):
                if path not in skip:
                    files.append(path)
            else:
                raise vault.VaultError("move-unsupported-file")
    return files, folders


def _skipped(directory: Path) -> set[Path]:
    return {path for path in directory.iterdir() if _transient(path.name) and path.is_file()}


def _find(key: str | Path, *, private: bool, mount: Path) -> _Review:
    root, other_root = (mount, None) if private else (None, mount)
    entries, others = ledger.entries(root=root), ledger.entries(root=other_root)

    def match(items):
        raw = str(key)
        if ledger.RID_PREFIX.fullmatch(raw.strip().lower()):
            try:
                return ledger.match_entries(raw, items)
            except ledger.LedgerError:
                return None
        if fsutil.is_unc_or_device_path(raw):
            return None
        path = Path(raw).expanduser().resolve()
        return next((rid for rid, entry in items.items() if Path(entry["dir"]) == path), None)

    rid = match(entries)
    if rid is None:
        if match(others) is None:
            raise vault.VaultError("move-unknown-review")
        raise vault.VaultError("already-private" if not private else "not-private")
    if rid in others:
        raise vault.VaultError("move-conflict")
    entry = entries[rid]
    directory = Path(entry["dir"])
    # 登记的是解析后的绝对路径。锁定前后都要拒绝后来被替换成软链接的根或父目录。
    if directory.resolve() != directory:
        raise vault.VaultError("move-unsupported-file")
    if ledger.entry_state(rid, entry) != "ok" or vault.contains_path(directory) != private:
        raise vault.VaultError("move-review-unavailable")
    return _Review(rid, directory, ledger.read_manifest(directory), entry.get("port"), root)


def _assert_stopped(review: _Review) -> None:
    """两种移动都要求先停止。已确认停止的服务可能还要片刻才退出，短暂等一下。"""
    state, pid, busy = vault_reviews.activity(review.directory, review.manifest)
    if state == "stopped" and pid is not None and vault_reviews.wait_for_exit(pid, EXIT_WAIT):
        pid = None
    if pid is None and type(review.port) is int and 1024 <= review.port <= 65535:
        if serve.overview_health(serve.probe(review.port), review.rid, review.directory, review.port):
            raise vault.VaultError("move-not-stopped")
    if (
        pid is not None
        or vault_reviews.serving(review.directory)
        or (busy and state != "stopped")
        or serve.read_wait(review.directory)
    ):
        raise vault.VaultError("move-not-stopped")


@contextlib.contextmanager
def _quiet(review: _Review):
    """持有审阅的启停、投递、批注和元数据锁，移动期间不接受任何写入。"""
    directory, deadline = review.directory, time.monotonic() + LOCK_WAIT
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(review_stop.operation(directory, deadline=deadline))
            _assert_stopped(review)
            stack.enter_context(wakeup.dispatch_lock(directory, deadline=deadline))
            stack.enter_context(notes_store.locked(directory, deadline=deadline))
            stack.enter_context(
                fsutil.flocked(directory / ledger.METADATA_LOCK_FILE, exclusive=True, nofollow=True, deadline=deadline)
            )
        except (review_stop.OperationBusy, BlockingIOError):
            raise vault.VaultError("move-busy") from None
        yield


def _others(review: _Review, mount: Path) -> list[_Review]:
    """两个台账里其余仍在的审阅。"""
    found = []
    for root in (None, mount):
        for rid, entry in ledger.entries(root=root).items():
            directory = Path(entry["dir"])
            if rid != review.rid and directory.is_dir():
                found.append(_Review(rid, directory, ledger.read_manifest(directory), entry.get("port"), root))
    return found


def _uses(other: _Review, tree: Path) -> bool:
    """包括资源根在上级目录、只引用了 tree 中一张图片的情形。"""
    build = other.manifest.get("build") or {}
    root = build.get("assetRoot")
    root = Path(root).resolve() if isinstance(root, str) and root else None
    report = _recorded(other, "report")
    paths = [other.directory, report, _recorded(other, "script"), _recorded(other, "pptxPdf"), root]
    if any(path is not None and _within(path, tree) for path in paths):
        return True
    if report is None or not _within(tree, root or report.parent) or not build_viewer.is_html_report(report):
        return False
    try:
        aliases = build.get("assetAliases")
        scanner = build_viewer.capture_assets(report, root, aliases if isinstance(aliases, dict) else None)
    except (SystemExit, OSError, ValueError, build_viewer.BuildError):
        return True  # 资源根覆盖待删目录，无法确认归属就保留
    return any(_within(path, tree) for path in scanner.files)


def _refuse_shared_directory(review: _Review, others: list[_Review], home: Path) -> None:
    """移动会搬走并删除整个审阅目录。其他审阅或项目也在用它时，不能一起搬走。"""
    directory = review.directory
    if (
        os.path.lexists(directory / ".git")
        or _within(home, directory)
        or _within(Path.home().resolve(), directory)
        or any(_uses(other, directory) for other in others)
    ):
        raise vault.VaultError("move-shared-directory")


def _refuse_source_project(review: _Review) -> None:
    """隐私审阅不支持源工程：改稿会写到保险箱外。已关联的审阅移进去后既不能交付，也会继续指向卷外。"""
    video = review.manifest.get("video")
    if isinstance(video, dict) and video.get("sourceProject") is not None:
        raise vault.VaultError("move-source-project")


def _recorded(review: _Review, kind: str) -> Path | None:
    """review.json 记录的材料原件。视频审阅在原件已删除时仍可工作，这里返回 None。"""
    manifest, old = review.manifest, "sourcesRel" in review.manifest
    relative = manifest.get("sourcesRel" if old else "sources")
    absolute = manifest.get("sources" if old else "sourcesAbs")
    for base, names in ((review.directory, relative), (Path(), absolute)):
        name = names.get(kind) if isinstance(names, dict) else None
        if isinstance(name, str) and name and (base / name).is_file():
            return (base / name).resolve()
    return None


def _materials(review: _Review) -> tuple[dict[str, Path | None], Path | None, bool]:
    try:
        found = build_viewer.resolve_sources(review.directory, review.manifest, include_pptx_pdf=True)
    except build_viewer.BuildError:
        raise vault.VaultError("move-material-missing") from None
    video = ledger.report_format(review.manifest)[0] == "video"
    report = _recorded(review, "report") if video else found["report"]
    if report is None and not video:
        raise vault.VaultError("move-material-missing")
    recorded_root = (review.manifest.get("build") or {}).get("assetRoot")
    asset_root = Path(recorded_root).resolve() if isinstance(recorded_root, str) and recorded_root else None
    found["report"] = report
    return found, asset_root, video


def _retirable_copies(layout: _Layout, area: Path, others) -> None:
    """只有实际使用的材料与创建副本时的清单完全相符，且没有其他使用者或文件，才清理副本目录。

    只比较清单，不按其中的路径取文件。清单缺失或归属不明时，卷内原件留给审阅人处理。
    """
    candidates: dict[Path, set[Path]] = {}
    for path in layout.originals:
        if path.is_relative_to(area) and len(parts := path.relative_to(area).parts) > 1:
            candidates.setdefault(area / parts[0], set()).add(path)
    for tree, paths in candidates.items():
        record = tree / vault_reviews.COPY_RECORD
        try:
            data = json.loads(fsutil.read_private_text(record, max_bytes=4 * 1024 * 1024))
            if data != vault_reviews.material_inventory(tree, (path.relative_to(tree) for path in paths)):
                continue
            files, folders = _scan(tree)
            if set(files) != paths | {record} or any(_uses(other, tree) for other in others):
                continue
            if any(not any(path.is_relative_to(folder) for path in paths) for folder in folders):
                continue
        except (OSError, ValueError, vault.VaultError):
            continue
        layout.trees.add(tree)
        layout.skipped.add(record)
        layout.originals = [path for path in layout.originals if path not in paths]


def _plan(review: _Review, destination: Path, materials: Path, *, owned_area: Path | None = None, others=()) -> _Layout:
    """审阅目录随行。材料区只带走报告、引用资源、核验记录、讲稿和画面 PDF。"""
    layout = _Layout()
    layout.add_tree(review.directory, destination, skip=_skipped(review.directory))
    if any(path.name == ".git" for path in (*layout.folders.values(), *layout.files.values())):
        raise vault.VaultError("move-shared-directory")
    sources, asset_root, video = _materials(review)
    report = sources["report"]
    aliases = (review.manifest.get("build") or {}).get("assetAliases")
    if isinstance(aliases, dict):
        layout.aliases = {key: value for key, value in aliases.items() if isinstance(value, str)}

    loose: dict[str, Path] = {}
    for kind, path in sources.items():
        root = asset_root if kind == "report" else None
        if path is None:
            continue
        if not path.is_relative_to(review.directory) or (
            root is not None and not root.is_relative_to(review.directory)
        ):
            loose[kind] = path
        else:
            layout.sources[kind] = destination / path.relative_to(review.directory)
            if root is not None:
                layout.asset_root = destination / root.relative_to(review.directory)

    used: set[Path] = set()
    if report is not None and not video and build_viewer.is_html_report(report):
        # 用绝对路径引用的资源换了位置就找不到，按资源根内的相对位置重新记一遍
        try:
            scanner = build_viewer.capture_assets(report, asset_root, layout.aliases)
        except (SystemExit, OSError, ValueError, build_viewer.BuildError):
            raise vault.VaultError("move-material-unreadable") from None
        used, layout.aliases = scanner.files, scanner.aliases

    if loose:
        files, paths, root_at = vault_reviews.plan_materials(
            loose.get("report"),
            loose.get("script"),
            pptx_pdf=loose.get("pptxPdf"),
            asset_root=asset_root if "report" in loose else None,
            assets=used if "report" in loose else None,
        )
        if any(vault.contains_path(source) != (owned_area is not None) for source in files.values()):
            raise vault.VaultError("unsafe-path")
        layout.files.update({materials / relative: source for relative, source in files.items()})
        layout.originals = sorted(path for path in set(files.values()) if not path.is_relative_to(review.directory))
        if owned_area is not None:
            _retirable_copies(layout, owned_area, others)
        layout.sources.update({kind: materials / path for kind, path in paths.items()})
        if "report" in paths:
            layout.asset_root = materials / root_at if root_at is not None else None
    if video and layout.sources["report"] is None:
        media = build_viewer.resolve_sources(review.directory, review.manifest)["report"]
        layout.sources["report"] = destination / media.relative_to(review.directory.resolve())
    return layout


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return *_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _copy_file(source: Path, target: Path) -> tuple[int, str, tuple[int, int]]:
    """复制一个文件，保留权限和修改时间，返回读到的大小和哈希。"""
    digest, size = hashlib.sha256(), 0
    created = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(source, flags), "rb") as reader:
            info = os.fstat(reader.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise vault.VaultError("move-unsupported-file")
            with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as writer:
                fd = writer.fileno()
                created = _identity(os.fstat(fd))
                while block := reader.read(CHUNK):
                    _check_cancel()
                    digest.update(block)
                    size += len(block)
                    writer.write(block)
                writer.flush()
                os.fchmod(fd, info.st_mode & 0o777)
                os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))
                os.fsync(fd)
        return size, digest.hexdigest(), created
    except BaseException:
        if created is not None:
            with contextlib.suppress(FileNotFoundError):
                if _identity(target.lstat()) == created:
                    target.unlink()
        raise


def _matches(path: Path, size: int, expected: str) -> bool:
    digest = hashlib.sha256()
    with path.open("rb") as reader:
        while block := reader.read(CHUNK):
            _check_cancel()
            digest.update(block)
    return path.stat().st_size == size and digest.hexdigest() == expected


class _Transfer:
    """一次复制的账目：来源各文件的指纹，和这次新建的文件、目录。回滚只撤销后者，清理只删前者。"""

    def __init__(self, layout: _Layout, staged):
        self.layout, self.staged = layout, staged
        self.seen: dict[Path, tuple[int, ...]] = {}
        self.source_dirs: dict[Path, tuple[int, int]] = {}
        self.folders: dict[Path, tuple[int, int]] = {}

    def make_folder(self, path: Path) -> None:
        missing = []
        while path.is_symlink() or not path.is_dir():
            if os.path.lexists(path):
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))
            missing.append(path)
            path = path.parent
        if path.resolve() != path:
            raise vault.VaultError("unsafe-path")
        for item in reversed(missing):
            item.mkdir(mode=0o700)
            self.folders[item] = _identity(item.lstat())

    def copy(self) -> None:
        """按布局复制并逐文件校验，再确认来源在此期间没有任何改动。"""
        layout = self.layout
        self.seen = {source: _fingerprint(source.lstat()) for source in set(layout.files.values()) | layout.skipped}
        self.source_dirs = {path: _identity(path.lstat()) for tree in layout.trees for path in (tree, *_scan(tree)[1])}
        copied: list[tuple[Path, int, str]] = []
        for target in sorted(layout.folders):
            self.make_folder(self.staged(target))
        for target, source in layout.files.items():
            _check_cancel()
            place = self.staged(target)
            self.make_folder(place.parent)
            size, digest, created = _copy_file(source, place)
            info = place.lstat()
            if _identity(info) != created:
                raise vault.VaultError("move-verify-failed")
            layout.written[place] = _fingerprint(info)
            copied.append((place, size, digest))
        if not all(_matches(*item) for item in copied):
            raise vault.VaultError("move-verify-failed")
        self.assert_unchanged()

    def assert_unchanged(self) -> None:
        try:
            present = {path for tree in self.layout.trees for path in _scan(tree)[0]}
            changed = present - self.seen.keys() or any(
                _fingerprint(path.lstat()) != seen for path, seen in self.seen.items()
            )
            if not self.destination_intact():
                raise vault.VaultError("move-verify-failed")
        except FileNotFoundError:
            changed = True
        if changed:
            raise vault.VaultError("move-source-changed")

    def destination_intact(self) -> bool:
        return all(_fingerprint(path.lstat()) == value for path, value in self.layout.written.items())

    def restore_folder_modes(self) -> None:
        created = set(self.folders)
        for target, source in sorted(self.layout.folders.items(), reverse=True):
            if (place := self.staged(target)) in created:
                os.chmod(place, (source.stat().st_mode & 0o777) | stat.S_IRWXU)

    def place(self, source: Path, destination: Path) -> None:
        """卷内临时目录改名后，仍只跟踪此次创建的内容。"""
        if os.path.lexists(destination):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))
        source.rename(destination)
        for records in (self.layout.written, self.folders):
            for path in list(records):
                if path.is_relative_to(source):
                    records[destination / path.relative_to(source)] = records.pop(path)

    def undo(self) -> None:
        """撤销这次写入的内容。目标目录里别的程序或审阅人放进来的文件原样保留。"""
        for path, fingerprint in self.layout.written.items():
            with contextlib.suppress(OSError):
                if _fingerprint(path.lstat()) == fingerprint:
                    path.unlink()
        for path in reversed(self.folders):
            with contextlib.suppress(OSError):
                if _identity(path.lstat()) == self.folders[path]:
                    path.rmdir()
        if any(os.path.lexists(path) for path in self.layout.written):
            raise vault.VaultError("move-rollback-failed")

    def retire(self, trees: list[Path]) -> tuple[list[Path], list[Path]]:
        """删除已经搬走的来源目录，返回（没能删除的目录，复制之后又被改动或新增而保留的文件）。"""
        leftovers, changed = [], []
        for tree in trees:
            stuck = False
            if tree.resolve() != tree or _identity(tree.lstat()) != self.source_dirs[tree]:
                leftovers.append(tree)
                continue
            for current, names, leaves in os.walk(tree, topdown=False):
                for name in leaves + names:
                    path = Path(current) / name
                    try:
                        info = path.lstat()
                        if stat.S_ISDIR(info.st_mode) and self.source_dirs.get(path) == _identity(info):
                            path.rmdir()
                        elif self.seen.get(path) == _fingerprint(info):
                            path.unlink()
                        elif not stat.S_ISDIR(info.st_mode) or not any(item.is_relative_to(path) for item in changed):
                            changed.append(path)
                    except OSError:
                        stuck = stuck or not path.is_dir()  # 目录删不掉，是因为里面还有上面记下的文件
            with contextlib.suppress(OSError):
                tree.rmdir()
            if os.path.lexists(tree) and (stuck or not any(path.is_relative_to(tree) for path in changed)):
                leftovers.append(tree)
        return leftovers, changed


def _settle(path: Path) -> None:
    """删除来源前把副本落到介质上。macOS 的 fsync 只到磁盘缓存，再补一次整盘刷写。"""
    flush = getattr(fcntl, "F_FULLFSYNC", None) if fcntl is not None else None
    if flush is not None:
        with contextlib.suppress(OSError), path.open("rb") as handle:
            fcntl.fcntl(handle.fileno(), flush)


def _rewrite(review: _Review, layout: _Layout, destination: Path, place: Path, *, private: bool) -> None:
    """把副本里的路径改到新位置，并让对照页带上或去掉隐私标记。"""
    manifest = dict(review.manifest)
    manifest["reviewDir"] = str(destination)
    old = "sourcesRel" in manifest
    manifest["sourcesRel" if old else "sources"] = {
        kind: os.path.relpath(path, destination) if path is not None else None for kind, path in layout.sources.items()
    }
    manifest["sources" if old else "sourcesAbs"] = {
        kind: str(path) if path is not None else None for kind, path in layout.sources.items()
    }
    if isinstance(manifest.get("build"), dict):
        manifest["build"] = {
            **manifest["build"],
            "assetRoot": str(layout.asset_root) if layout.asset_root is not None else None,
            **({"assetAliases": layout.aliases} if layout.aliases else {}),
        }
    layout.rewrite_json(place / "review.json", manifest)

    _rewrite_word_keys(review, layout, place)
    binding_file = place / wakeup.BINDING_FILE
    if binding_file.is_file():
        # 绑定文件已经损坏时原样带走，接收方那边会照旧报错并要求重新绑定。
        with contextlib.suppress(ValueError):
            binding = json.loads(binding_file.read_text(encoding="utf-8"))
            if isinstance(binding, dict) and binding.get("reviewDir") == str(review.directory):
                layout.rewrite_json(binding_file, {**binding, "reviewDir": str(destination)})

    page = place / "index.html"
    if page.is_file():
        text = page.read_text(encoding="utf-8")
        if private:
            locale = i18n.resolve_locale(manifest.get("locale"), system_languages=i18n.system_languages())
            text = serve.private_page(text, locale)
        else:
            text = serve.public_page(text, str(manifest.get("title") or review.name))
        layout.rewrite(page, text)


def _rewrite_word_keys(review: _Review, layout: _Layout, place: Path) -> None:
    """Word 的批次和修订记录用文档路径的哈希认文档。路径变了，改成新路径的哈希，移出后仍能接着用。"""
    old, new = _recorded(review, "report"), layout.sources["report"]
    if old is None or new is None or ledger.report_format(review.manifest)[0] != "docx":
        return
    import word_revisions
    import word_taskpane

    canonical, forms = word_taskpane.document_keys(old)
    stale, current = {canonical, *forms}, word_taskpane.document_keys(new)[0]

    def moved(value):
        if isinstance(value, list):
            return [moved(item) for item in value]
        if not isinstance(value, dict):
            return value
        return {
            key: current
            if key in ("document", "documentKey") and isinstance(item, str) and item in stale
            else moved(item)
            for key, item in value.items()
        }

    for name in (notes_store.HANDOFF_FILE, word_revisions.FILE):
        with contextlib.suppress(FileNotFoundError, ValueError):  # 已损坏的记录原样带走，照旧由读取方报错
            before = json.loads((place / name).read_text(encoding="utf-8"))
            after = moved(before)
            if after != before:
                layout.rewrite_json(place / name, after)


def _write_json(path: Path, value: dict) -> None:
    fsutil.atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", prefix=".move-")


def _reregister(review: _Review, destination: Path, *, ledger_root: Path | None) -> int:
    """先登记到新台账并分配端口，再从原台账移除。任一步失败都恢复两个台账。"""
    if ledger.get(review.rid, root=review.ledger_root) != {"dir": str(review.directory), "port": review.port}:
        raise vault.VaultError("move-conflict")
    removing_source = False
    try:
        port = ledger.assign_port(
            review.rid,
            destination,
            is_free=vault._port_is_free,
            root=ledger_root,
            port_pool=ledger.vault_port_range() if ledger_root is not None else None,
            require_new=True,
        )
        removing_source = True
        ledger.forget(review.rid, root=review.ledger_root, expected_dir=review.directory)
        return port
    except ledger.CopiedDir:
        raise vault.VaultError("move-conflict") from None
    except BaseException:
        restored = True
        try:
            if removing_source and ledger.get(review.rid, root=review.ledger_root) is None:
                if review.port is None:
                    ledger.register(review.rid, review.directory, root=review.ledger_root, require_new=True)
                else:
                    restored_port = ledger.assign_port(
                        review.rid,
                        review.directory,
                        prefer=review.port,
                        require_new=True,
                        is_free=vault._port_is_free,
                        root=review.ledger_root,
                        port_pool=ledger.vault_port_range() if review.ledger_root is not None else None,
                    )
                    restored = restored_port == review.port
        except (OSError, ledger.LedgerError):
            restored = False
        try:
            entry = ledger.get(review.rid, root=ledger_root)
            if entry is not None and Path(entry["dir"]) == destination:
                ledger.forget(review.rid, root=ledger_root, expected_dir=destination)
        except (OSError, ledger.LedgerError):
            restored = False
        if not restored:
            raise vault.VaultError("move-rollback-failed") from None
        raise


def _committed(review: _Review, destination: Path, ledger_root: Path | None) -> int | None:
    """中断可能正好落在转登记之后。以两个台账为准：已经转走就返回新端口，不再回滚。"""
    try:
        entry = ledger.get(review.rid, root=ledger_root)
        if ledger.get(review.rid, root=review.ledger_root) is None and entry and Path(entry["dir"]) == destination:
            return entry.get("port")
    except (OSError, ledger.LedgerError):
        pass
    return None


@contextlib.contextmanager
def _move_errors():
    """对外只给固定原因。进到这里时目标位置和台账已经恢复。"""
    try:
        yield
    except ledger.VaultPortsUnavailable:
        raise vault.VaultError("review-ports-exhausted") from None
    except OSError as exc:
        full = exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
        raise vault.VaultError("move-no-space" if full else "move-failed") from None
    except (ledger.LedgerError, ValueError, build_viewer.BuildError):
        raise vault.VaultError("move-failed") from None


def _finish(review: _Review, transfer: _Transfer, trees: list[Path], moved: Moved, clean_up) -> Moved:
    """登记已经转走，只剩清理来源。这里的中断和错误不再算移动失败，没清完的如实列出。"""
    try:
        if transfer.destination_intact():
            leftovers, moved.changed = transfer.retire(trees)
        else:
            leftovers = trees
        clean_up()
        # 移动期间别的命令可能又按旧位置登记了一次
        entry = ledger.get(review.rid, root=review.ledger_root)
        if entry is not None and Path(entry["dir"]) == review.directory:
            ledger.forget(review.rid, root=review.ledger_root, expected_dir=review.directory)
    except (OSError, ledger.LedgerError, KeyboardInterrupt):
        leftovers = [tree for tree in trees if os.path.lexists(tree)]
    moved.leftovers = [*leftovers, *moved.leftovers]
    return moved


def _pending(mount: Path) -> list[dict]:
    try:
        records = json.loads((mount / PENDING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []


def _record_pending(mount: Path, review: _Review, path: Path) -> None:
    item = {"reviewId": review.rid, "path": str(path), "moveOut": review.ledger_root is not None}
    _save_pending(mount, [*_pending(mount), item])


def _clear_pending(mount: Path, path: Path) -> None:
    with contextlib.suppress(OSError):
        _save_pending(mount, [item for item in _pending(mount) if item.get("path") != str(path)])


def _save_pending(mount: Path, records: list[dict]) -> None:
    if records:
        _write_json(mount / PENDING_FILE, records)
    else:
        (mount / PENDING_FILE).unlink(missing_ok=True)


def interrupted(mount: Path) -> list[Path]:
    """移动被强行中断（断电、强制结束）或没能清完时，仍留在保险箱外的明文目录。

    卷外已有正式登记的目录不算残留。改用另一目录重试移出后，先前中断留下的明文仍要提醒。"""
    found = []
    private = ledger.entries(root=mount)
    reused = {entry["dir"] for rid, entry in ledger.entries(root=None).items() if rid not in private}
    for item in _pending(mount):
        path = item.get("path")
        if not isinstance(path, str) or path in reused:
            continue
        if not item.get("moveOut") and item.get("reviewId") not in private:
            continue
        with contextlib.suppress(OSError):
            if _occupants(Path(path)):
                found.append(Path(path))
    return found


def _require_unlocked(box: vault.Vault) -> None:
    status = box.status()
    if not status.exists:
        raise vault.VaultError("absent")
    if not status.unlocked:
        raise vault.VaultError("vault-locked")


def _free_name(parent: Path, name: str, fallback: str) -> str:
    taken = {child.name.casefold() for child in parent.iterdir()} | RESERVED_NAMES
    base = fallback if not name or name.startswith(".") or name.casefold() in RESERVED_NAMES else name
    candidate, number = base, 2
    while candidate.casefold() in taken or os.path.lexists(parent / candidate):
        candidate, number = f"{base}-{number}", number + 1
    return candidate


def _drop_start_lock(review: _Review, root: Path) -> None:
    """总览代启动时，会在台账根留一个以审阅标识命名的锁文件。"""
    with contextlib.suppress(OSError):
        (root / f".overview-start.{review.rid}.lock").unlink(missing_ok=True)


def _drop_render_evidence(review: _Review, home: Path) -> None:
    """源工程渲染凭据记着成片哈希，留在卷外就能认出移进来的成片。删掉后，别处最多重新渲染一次。"""
    video = review.manifest.get("video")
    versions = video.get("versions") if isinstance(video, dict) else None
    digests = {item.get("sha256") for item in versions or () if isinstance(item, dict)} - {None}
    if not digests:
        return
    with contextlib.suppress(OSError):
        for record in (home / ledger.VIDEO_RENDERS_DIR).glob("*.json"):
            with contextlib.suppress(OSError, ValueError):
                evidence = json.loads(fsutil.read_private_text(record, max_bytes=32 * 1024))
                if isinstance(evidence, dict) and evidence.get("sha256") in digests:
                    record.unlink()


@contextlib.contextmanager
def _settled_review(key: str | Path, box: vault.Vault, *, private: bool):
    """取得审阅的全部锁后重新读取一遍。等锁期间的更新（新版成片、重建）都以这时为准。"""
    with _move_errors():
        found = _find(key, private=private, mount=box.mount)
        with _quiet(found):
            review = _find(found.rid, private=private, mount=box.mount)
            if review.directory != found.directory:
                raise vault.VaultError("move-busy")
            others = _others(review, box.mount)
            _refuse_shared_directory(review, others, box.home)
            yield review, others


@contextlib.contextmanager
def _cancellable(event: threading.Event | None):
    token = _cancel.set(event)
    try:
        yield
    finally:
        _cancel.reset(token)


def move_in(key: str | Path, *, cancel: threading.Event | None = None) -> Moved:
    """把一份已停止的普通审阅移进保险箱。cancel 置位后尽快停下并回滚。"""
    box = vault.Vault()
    with box.operation_lock(), _cancellable(cancel):
        _require_unlocked(box)
        with _settled_review(key, box, private=False) as (review, _):
            _refuse_source_project(review)
            return _move_in(review, box.mount, box.home)


def _move_in(review: _Review, mount: Path, home: Path) -> Moved:
    area = mount / vault_reviews.MATERIALS_DIR
    if area.is_symlink():
        raise vault.VaultError("unsafe-path")
    area.mkdir(mode=0o700, exist_ok=True)
    destination = mount / _free_name(mount, review.directory.name, f"review-{review.rid[:8]}")
    materials = area / _free_name(area, f"review-{review.rid[:8]}", "")
    # 先在卷内临时区备齐，再一次改名到位。中途断电只会留下下次解锁时清空的临时文件。
    stage = Path(tempfile.mkdtemp(prefix="move-", dir=vault_reviews.temp_dir(mount)))

    def staged(path: Path) -> Path:
        for final, name in ((destination, "review"), (materials, "materials")):
            if path.is_relative_to(final):
                return stage / name / path.relative_to(final)
        raise vault.VaultError("unsafe-path")

    transfer = None
    try:
        layout = _plan(review, destination, materials)
        transfer = _Transfer(layout, staged)
        transfer.copy()
        _rewrite(review, layout, destination, stage / "review", private=True)
        transfer.restore_folder_modes()
        if (stage / "materials").is_dir():
            vault_reviews.record_material_copies(
                stage / "materials",
                (path.relative_to(materials) for path in layout.files if path.is_relative_to(materials)),
            )
            record = stage / "materials" / vault_reviews.COPY_RECORD
            layout.written[record] = _fingerprint(record.lstat())
            transfer.place(stage / "materials", materials)
        transfer.place(stage / "review", destination)
        vault_reviews.require_materials(destination)
        _settle(destination / "review.json")
        _record_pending(mount, review, review.directory)
        transfer.assert_unchanged()
        port = _reregister(review, destination, ledger_root=mount)
    except BaseException:
        port = _committed(review, destination, mount)
        if port is None:
            _clear_pending(mount, review.directory)
            if transfer is not None:
                transfer.undo()
            shutil.rmtree(stage, ignore_errors=True)
            raise

    def clean_up():
        shutil.rmtree(stage, ignore_errors=True)
        _drop_start_lock(review, home)
        _drop_render_evidence(review, home)

    moved = Moved(review.rid, review.name, destination, port, review.port, originals=layout.originals)
    moved = _finish(review, transfer, [review.directory], moved, clean_up)
    if not moved.leftovers and not moved.changed:
        _clear_pending(mount, review.directory)
    return moved


def check_target(target: str | Path, home: Path) -> Path:
    """移出的目标必须是新目录或空目录，上级目录已存在，且不在保险箱和台账目录里。"""
    invalid = vault.VaultError("move-target-invalid")
    raw = os.fspath(target)
    if not raw or "\0" in raw or fsutil.is_unc_or_device_path(raw):
        raise invalid
    try:
        path = Path(os.path.abspath(Path(raw).expanduser()))
        if not path.name or path.is_symlink() or not path.parent.is_dir():
            raise invalid
        path = path.parent.resolve() / path.name
        if vault.contains_path(path, home) or _within(path, home):
            raise invalid
        if os.path.lexists(path) and (not path.is_dir() or _occupants(path)):
            raise invalid
    except (OSError, RuntimeError):
        raise invalid from None
    return path


def _occupants(directory: Path) -> list[Path]:
    """访达打开过的空文件夹会留下 .DS_Store，不算内容。"""
    return [child for child in directory.iterdir() if child.name != ".DS_Store"]


def check_move_out(key: str | Path, target: str | Path) -> tuple[str, str, Path]:
    """确认前的检查，不做任何改动。返回审阅标识、审阅名和实际的目标目录。"""
    box = vault.Vault()
    with box.operation_lock(exclusive=False):
        _require_unlocked(box)
        with _move_errors():
            review = _find(key, private=True, mount=box.mount)
            _assert_stopped(review)
            _refuse_shared_directory(review, _others(review, box.mount), box.home)
            return review.rid, review.name, check_target(target, box.home)


def move_out(key: str | Path, target: str | Path, *, cancel: threading.Event | None = None) -> Moved:
    """把一份已停止的隐私审阅移出到 target。调用方必须已取得审阅人的两次确认。"""
    box = vault.Vault()
    with box.operation_lock(), _cancellable(cancel):
        _require_unlocked(box)
        with _settled_review(key, box, private=True) as (review, others):
            return _move_out(review, others, check_target(target, box.home), box.mount)


def _move_out(review: _Review, others: list[_Review], destination: Path, mount: Path) -> Moved:
    area = mount / vault_reviews.MATERIALS_DIR
    names = {path.name.casefold() for path in review.directory.iterdir()}
    folder, number = vault_reviews.MATERIALS_DIR, 2
    while folder in names:
        folder, number = f"{vault_reviews.MATERIALS_DIR}-{number}", number + 1
    layout = _plan(review, destination, destination / folder, owned_area=area, others=others)
    transfer = _Transfer(layout, lambda path: path)
    try:
        # 直接写进审阅人指定的目录。万一断电，残留的明文就在这个目录里，不会散落在别处。
        _record_pending(mount, review, destination)
        transfer.copy()
        _rewrite(review, layout, destination, destination, private=False)
        transfer.restore_folder_modes()
        build_viewer.resolve_sources(destination, include_pptx_pdf=True)
        _settle(destination / "review.json")
        transfer.assert_unchanged()
        port = _reregister(review, destination, ledger_root=None)
    except BaseException:
        port = _committed(review, destination, None)
        if port is None:
            transfer.undo()
            _clear_pending(mount, destination)
            raise
    # 仍留在卷内的材料：与其他隐私审阅共用的副本，按所在的副本目录列出
    shared = {
        area / path.relative_to(area).parts[0] if path.is_relative_to(area) else path for path in layout.originals
    }
    moved = Moved(review.rid, review.name, destination, port, review.port, leftovers=sorted(shared))
    trees = [review.directory, *sorted(layout.trees - {review.directory})]
    moved = _finish(review, transfer, trees, moved, lambda: _drop_start_lock(review, mount))
    _clear_pending(mount, destination)
    return moved

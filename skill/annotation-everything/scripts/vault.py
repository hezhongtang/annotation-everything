"""保险箱的固定位置、生命周期和加密卷后端。"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import plistlib
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

import fsutil
import i18n

IMAGE_NAME = "vault.sparsebundle"
MOUNT_NAME = "mount.noindex"
LOCK_NAME = ".vault.lock"
TEMP_DIR = ".tmp"
DESTROY_PHRASE = "DESTROY VAULT"
NOTICE_KEYS = (
    "vault.notice.modelProvider",
    "vault.notice.agentHistory",
    "vault.notice.externalApps",
    "vault.notice.noRecovery",
    "vault.notice.noSecureErase",
)


class VaultError(Exception):
    """语言无关的保险箱错误。异常只携带固定原因，不携带后端输出。"""

    def __init__(self, code: str, *, reviews: list[dict] | None = None):
        self.code = code
        self.reviews = reviews or []
        super().__init__(code)

    def message(self) -> str:
        return i18n.T(f"vault.err.{self.code}")


@dataclass(frozen=True)
class VaultStatus:
    exists: bool
    unlocked: bool

    def as_dict(self) -> dict[str, bool]:
        return {"exists": self.exists, "unlocked": self.unlocked}

    def message_key(self) -> str:
        if not self.exists:
            return "vault.status.absent"
        return "vault.status.unlocked" if self.unlocked else "vault.status.locked"


def _home(home: Path | None = None) -> Path:
    if home is None:
        from ledger import home as ledger_home

        home = ledger_home()
    return Path(home).expanduser().resolve()


def image_path(home: Path | None = None) -> Path:
    return _home(home) / IMAGE_NAME


def mount_path(home: Path | None = None) -> Path:
    return _home(home) / MOUNT_NAME


def has_artifacts(home: Path | None = None) -> bool:
    root = _home(home)
    return any(os.path.lexists(root / name) for name in (IMAGE_NAME, MOUNT_NAME))


def _under_mount(path: Path, mount: Path, *, reserved: bool = False) -> bool:
    for ancestor in (path, *path.parents):
        if _same_location(ancestor, mount):
            return True
        name = ancestor.name.casefold() if reserved else ancestor.name
        if name == MOUNT_NAME and _same_location(ancestor.parent, mount.parent):
            return True
    return False


def contains_path(path: Path, home: Path | None = None) -> bool:
    """识别挂载命名空间（也用于上锁时拒绝写入）。链接或其他卷逃逸时拒绝。"""
    try:
        mount = mount_path(home)
        path = Path(path).expanduser()
        resolved = path.resolve()
        if not _under_mount(resolved, mount):
            if _under_mount(path.absolute(), mount, reserved=True):
                raise VaultError("unsafe-path")
            return False
        if _directory_exists(mount):
            device = mount.stat().st_dev
            for ancestor in (resolved, *resolved.parents):
                try:
                    existing = ancestor.stat()
                except (FileNotFoundError, NotADirectoryError):
                    continue
                if existing.st_dev != device:
                    raise VaultError("unsafe-path")
                break
        return True
    except (OSError, RuntimeError):
        raise VaultError("unsafe-path") from None


def supported() -> bool:
    """真实后端仅支持 macOS。POSIX 上可对显式 AE_HOME 启用测试后端。"""
    return sys.platform == "darwin" or (
        os.name == "posix" and os.environ.get("AE_VAULT_BACKEND") == "fake" and bool(os.environ.get("AE_HOME"))
    )


def _directory_exists(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise VaultError("unsafe-path")
    return True


def clear_temp(mount: Path) -> None:
    """清空卷内临时区 .tmp（每次解锁和上锁时调用）。它若是符号链接，只删链接本身，绝不跟进目标。"""
    tmp = mount / TEMP_DIR
    try:
        info = tmp.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        shutil.rmtree(tmp)
    else:
        tmp.unlink()


def _same_location(path: Path, other: Path) -> bool:
    if path == other:
        return True
    try:
        return path.samefile(other)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _password_bytes(password: str) -> bytes:
    if not password or "\0" in password:
        raise VaultError("invalid-password")
    try:
        return password.encode("utf-8")
    except UnicodeError:
        raise VaultError("invalid-password") from None


def _port_is_free(port: int) -> bool:
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


class _FakeVolume:
    """合成测试中用目录移动模拟挂载，文件中只有合成口令的加盐派生值。"""

    PASSWORD_FILE = ".fake-verifier"
    CONTENTS = "contents"

    def create(self, image: Path, password: bytes) -> None:
        image.mkdir(mode=0o700)
        (image / self.CONTENTS).mkdir(mode=0o700)
        self._write_verifier(image, password)

    def _write_verifier(self, image: Path, password: bytes) -> None:
        salt = secrets.token_bytes(16)
        verifier = self._password_hash(password, salt)
        fsutil.atomic_write_bytes(image / self.PASSWORD_FILE, salt + verifier, prefix=".fake-")

    @staticmethod
    def _password_hash(password: bytes, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password, salt, 200_000)

    def attached(self, image: Path, mount: Path) -> bool:
        verifier = image / self.PASSWORD_FILE
        if verifier.is_symlink() or not verifier.is_file():
            raise VaultError("unsafe-path")
        attached = _directory_exists(mount)
        if attached == _directory_exists(image / self.CONTENTS):
            raise VaultError("mount-conflict")
        return attached

    def _authenticate(self, image: Path, password: bytes) -> None:
        verifier = (image / self.PASSWORD_FILE).read_bytes()
        if len(verifier) != 48:
            raise VaultError("unsafe-path")
        salt, expected = verifier[:16], verifier[16:]
        if not hmac.compare_digest(self._password_hash(password, salt), expected):
            raise VaultError("wrong-password")

    def attach(self, image: Path, mount: Path, password: bytes) -> None:
        self._authenticate(image, password)
        (image / self.CONTENTS).rename(mount)

    def detach(self, image: Path, mount: Path) -> None:
        if os.environ.get("AE_VAULT_FAKE_BUSY") == "1":
            raise VaultError("busy")
        mount.rename(image / self.CONTENTS)

    def change_password(self, image: Path, old_password: bytes, new_password: bytes) -> None:
        self._authenticate(image, old_password)
        self._write_verifier(image, new_password)


class _MacVolume:
    """与系统磁盘映像工具交互，原始输出只在内存中用于判定结果。"""

    @staticmethod
    def _run(executable: str, *args: str, password: bytes | None = None, error: str) -> bytes:
        try:
            result = subprocess.run(
                [executable, *args],
                input=password,
                stdin=subprocess.DEVNULL if password is None else None,
                capture_output=True,
                start_new_session=True,
                env={**os.environ, "LC_ALL": "C"},
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise VaultError(error) from None
        if result.returncode != 0:
            if password is not None and b"Authentication error" in result.stderr:
                raise VaultError("wrong-password")
            if error == "lock-failed" and (result.returncode == 16 or b"Resource busy" in result.stderr):
                raise VaultError("busy")
            raise VaultError(error)
        return result.stdout

    def _hdiutil(self, *args: str, password: bytes | None = None, error: str = "operation-failed") -> bytes:
        return self._run("/usr/bin/hdiutil", *args, password=password, error=error)

    def _query(self, *args: str) -> dict:
        output = self._hdiutil(*args, "-plist")
        try:
            result = plistlib.loads(output)
        except (plistlib.InvalidFileException, ValueError, ExpatError):
            raise VaultError("operation-failed") from None
        if not isinstance(result, dict):
            raise VaultError("operation-failed")
        return result

    def _check_encryption(self, image: Path) -> None:
        if self._query("isencrypted", str(image)).get("encrypted") is not True:
            raise VaultError("unsafe-path")

    def create(self, image: Path, password: bytes) -> None:
        self._hdiutil(
            "create",
            "-size",
            "20g",
            "-type",
            "SPARSEBUNDLE",
            "-fs",
            "APFS",
            "-volname",
            "Data",
            "-encryption",
            "AES-256",
            "-stdinpass",
            str(image),
            password=password + b"\0",
        )
        image.chmod(0o700)

    def attached(self, image: Path, mount: Path) -> bool:
        images = self._query("info").get("images")
        if not isinstance(images, list):
            raise VaultError("operation-failed")
        attached = False
        for item in images:
            if not isinstance(item, dict):
                raise VaultError("operation-failed")
            image_name = item.get("image-path")
            ours = isinstance(image_name, str) and _same_location(Path(image_name), image)
            for entity in item.get("system-entities", []):
                point = entity.get("mount-point")
                if not isinstance(point, str):
                    continue
                here = _same_location(Path(point), mount)
                if ours != here:
                    raise VaultError("mount-conflict")
                attached = attached or here
            if ours:
                if not attached:
                    raise VaultError("mount-conflict")
                if item.get("image-encrypted") is not True:
                    raise VaultError("unsafe-path")
        if mount.is_mount() != attached:
            raise VaultError("mount-conflict")
        if not attached:
            # 正被系统占用时，isencrypted 无法打开映像。挂载态取同一个映像的 info 字段。
            self._check_encryption(image)
        return attached

    def attach(self, image: Path, mount: Path, password: bytes) -> None:
        mount.mkdir(mode=0o700, exist_ok=True)
        if any(mount.iterdir()):
            raise VaultError("mount-conflict")
        try:
            self._hdiutil(
                "attach",
                "-stdinpass",
                "-nobrowse",
                "-noautoopen",
                "-mountpoint",
                str(mount),
                "-mount",
                "required",
                "-plist",
                str(image),
                password=password + b"\0",
                error="unlock-failed",
            )
            if not self.attached(image, mount):
                raise VaultError("unlock-failed")
            self._disable_indexing(mount)
        except (VaultError, OSError, KeyboardInterrupt) as exc:
            if isinstance(exc, VaultError) and exc.code == "wrong-password":
                self._remove_empty_mount(mount)
            else:
                self._rollback_attach(image, mount)
            raise

    def _disable_indexing(self, mount: Path) -> None:
        marker = mount / ".metadata_never_index"
        try:
            marker.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            if not stat.S_ISREG(marker.lstat().st_mode):
                raise VaultError("unlock-failed") from None
        self._run("/usr/bin/mdutil", "-i", "off", str(mount), error="indexing-failed")
        status = self._run("/usr/bin/mdutil", "-s", str(mount), error="indexing-failed")
        if b"Indexing and searching disabled" not in status and b"Indexing disabled" not in status:
            raise VaultError("indexing-failed")

    @staticmethod
    def _remove_empty_mount(mount: Path) -> None:
        with contextlib.suppress(OSError):
            mount.rmdir()

    def _rollback_attach(self, image: Path, mount: Path) -> None:
        try:
            if self.attached(image, mount):
                self.detach(image, mount)
            self._remove_empty_mount(mount)
        except (VaultError, OSError):
            raise VaultError("unlock-cleanup-failed") from None

    def detach(self, image: Path, mount: Path) -> None:
        self._hdiutil("detach", str(mount), error="lock-failed")
        if mount.is_mount():
            raise VaultError("lock-failed")
        self._remove_empty_mount(mount)

    def change_password(self, image: Path, old_password: bytes, new_password: bytes) -> None:
        self._hdiutil(
            "chpass",
            str(image),
            "-oldstdinpass",
            "-newstdinpass",
            password=b"\0".join((old_password, new_password, b"")),
            error="change-password-failed",
        )


class Vault:
    def __init__(self, home: Path | None = None):
        if not supported():
            raise VaultError("unsupported")
        self.home = _home(home)
        self.image = self.home / IMAGE_NAME
        self.mount = self.home / MOUNT_NAME
        self._held = threading.local()
        backend = os.environ.get("AE_VAULT_BACKEND", "hdiutil")
        if backend == "fake" and os.environ.get("AE_HOME"):
            self._volume = _FakeVolume()
        elif backend == "hdiutil":
            self._volume = _MacVolume()
        else:
            raise VaultError("invalid-backend")

    @contextlib.contextmanager
    def operation_lock(self, *, exclusive: bool = True):
        """串行化同一 AE_HOME 的生命周期操作。持锁期间复用当前线程的同一个 Vault 实例。"""
        pid = os.getpid()
        if getattr(self._held, "pid", None) == pid:
            if exclusive and not self._held.exclusive:
                raise VaultError("operation-failed")
            yield
            return
        with contextlib.ExitStack() as stack:
            try:
                self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
                stack.enter_context(fsutil.flocked(self.home / LOCK_NAME, exclusive=exclusive, nofollow=True))
            except OSError:
                raise VaultError("operation-failed") from None
            self._held.pid = pid
            self._held.exclusive = exclusive
            try:
                yield
            finally:
                self._held.pid = None

    def status(self) -> VaultStatus:
        try:
            exists = _directory_exists(self.image)
            mount_exists = _directory_exists(self.mount)
            if not exists:
                if mount_exists:
                    raise VaultError("mount-conflict")
                return VaultStatus(False, False)
            return VaultStatus(True, self._volume.attached(self.image, self.mount))
        except OSError:
            raise VaultError("operation-failed") from None

    def create(self, password: str) -> VaultStatus:
        import ledger

        secret = _password_bytes(password)
        with self.operation_lock():
            if self.status().exists:
                raise VaultError("already-exists")
            try:
                with tempfile.TemporaryDirectory(prefix=".vault-create-", dir=self.home) as directory:
                    staged = Path(directory) / IMAGE_NAME
                    self._volume.create(staged, secret)
                    ledger.reserve_vault_ports(is_free=_port_is_free, root=self.home)
                    try:
                        staged.rename(self.image)
                    except OSError:
                        ledger.release_vault_ports(root=self.home)
                        raise
            except ledger.VaultPortsUnavailable:
                raise VaultError("ports-unavailable") from None
            except (OSError, ledger.LedgerError):
                raise VaultError("operation-failed") from None
            return VaultStatus(True, False)

    def unlock(self, password: str) -> VaultStatus:
        import vault_daemon

        secret = _password_bytes(password)
        with self.operation_lock():
            status = self.status()
            if not status.exists:
                raise VaultError("absent")
            if status.unlocked:
                raise VaultError("already-unlocked")
            try:
                self._volume.attach(self.image, self.mount, secret)
            except OSError:
                raise VaultError("unlock-failed") from None
            try:
                clear_temp(self.mount)
                # 在准入第一份审阅之前确认本次解锁启动的守护进程已就绪。子进程先登记，
                # 再等待生命周期锁，故这里可以一直持有独占锁，失败时也不会与服务启动竞争。
                if not vault_daemon.start(self.home)["running"]:
                    raise VaultError("daemon-start-failed")
            except (OSError, VaultError, KeyboardInterrupt) as error:
                try:
                    self._volume.detach(self.image, self.mount)
                except (OSError, VaultError):
                    raise VaultError("unlock-cleanup-failed") from None
                vault_daemon.retire(self.home)
                if isinstance(error, (VaultError, KeyboardInterrupt)):
                    raise
                raise VaultError("unlock-failed") from None
        return VaultStatus(True, True)

    def lock(self) -> VaultStatus:
        import vault_daemon

        with self.operation_lock():
            status = self.status()
            if not status.exists:
                raise VaultError("absent")
            if not status.unlocked:
                already_locked = True
            else:
                already_locked = False
                # 临时区清不掉不拦上锁：卸载后它只剩密文，下次解锁会再清一遍。
                with contextlib.suppress(OSError):
                    clear_temp(self.mount)
                try:
                    self._volume.detach(self.image, self.mount)
                except OSError:
                    raise VaultError("lock-failed") from None
            vault_daemon.retire(self.home)
        if getattr(self._held, "pid", None) is None:
            vault_daemon.stop(self.home)
        return status if already_locked else VaultStatus(True, False)

    def require_locked(self) -> VaultStatus:
        status = self.status()
        if not status.exists:
            raise VaultError("absent")
        if status.unlocked:
            raise VaultError("lock-required")
        return status

    def change_password(self, old_password: str, new_password: str) -> VaultStatus:
        old_secret, new_secret = _password_bytes(old_password), _password_bytes(new_password)
        with self.operation_lock():
            status = self.require_locked()
            try:
                self._volume.change_password(self.image, old_secret, new_secret)
            except OSError:
                raise VaultError("change-password-failed") from None
            return status

    def destroy(self) -> VaultStatus:
        import ledger
        import vault_daemon

        with self.operation_lock():
            self.require_locked()
            try:
                if _directory_exists(self.mount):
                    self.mount.rmdir()
                shutil.rmtree(self.image)
                ledger.release_vault_ports(root=self.home)
                vault_daemon.retire(self.home)
            except (OSError, ledger.LedgerError):
                raise VaultError("destroy-failed") from None
        if getattr(self._held, "pid", None) is None:
            vault_daemon.stop(self.home)
        return VaultStatus(False, False)

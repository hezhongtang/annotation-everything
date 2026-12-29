"""用本机 PowerPoint 导出 PPTX 的画面 PDF（仅 macOS，须显式启用）。

只在审阅人以 --pptx-renderer powerpoint 启用后操作 PowerPoint：把稿件复制进 PowerPoint 的沙箱
容器目录，按唯一文件名打开、导出、只关闭这一份。要关的副本按全路径让 PowerPoint 自己匹配，不用
活动文稿或文稿序号，两者都会随审阅人的操作变化；不读审阅人打开的其他文稿内容，也不用 PowerPoint 改稿。
成功、失败、超时或 Ctrl+C 之后都先关闭副本再删目录；关闭不了时保留目录并报告副本名称。
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import plistlib
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import fsutil

POWERPOINT_CANDIDATES = ("/Applications/Microsoft PowerPoint.app", "~/Applications/Microsoft PowerPoint.app")
DEFAULT_BUNDLE_ID = "com.microsoft.Powerpoint"
QUERY_TIMEOUT = 20  # 查询运行状态与已打开文稿、关闭副本
EXPORT_TIMEOUT = 180  # 整次导出的总预算：首次启动 PowerPoint 并导出大稿件
OSASCRIPT_GRACE = 5  # 让 osascript 在 AE 判定超时前先报出自己的错误
DENIED = "-1743"  # errAEEventNotPermitted：没有授予自动化权限
OPEN_REFUSED = "-9074"  # PowerPoint 拒绝打开副本：多半正显示对话框或等待授权
LOCK_PREFIX = "~$"  # Office 打开文稿时在同目录留下的锁文件
CLOSE_ATTEMPTS = 4  # 确认副本已关闭的最多尝试次数；用尽后仍开着就保留目录并报告
CLOSE_RETRY_SECONDS = 0.5  # 两次确认之间的间隔：被中断的打开可能要这么久才完成


class PowerpointError(Exception):
    """导出不了的 PPTX。code 给本地化诊断用：powerpointUnsupported / noPowerpoint / noContainer /
    copyFailed / powerpointDenied / powerpointOpenRefused / powerpointFailed / timeout / sourceOpen /
    sourceChanged / powerpointLeftOpen。left_open 是 (副本文件名, 保留的目录)：没能从 PowerPoint 关掉的副本。"""

    def __init__(self, code: str, detail: str = "", *, left_open: tuple[str, str] | None = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail, self.left_open = code, detail, left_open


class _ScriptFailure(Exception):
    def __init__(self, returncode: int, stderr: str):
        super().__init__(stderr)
        self.returncode, self.stderr = returncode, stderr


def supported() -> bool:
    return sys.platform == "darwin"


def find_powerpoint() -> str | None:
    """本机 Microsoft PowerPoint.app；没有返回 None。"""
    for candidate in POWERPOINT_CANDIDATES:
        path = Path(candidate).expanduser()
        if (path / "Contents" / "Info.plist").is_file():
            return str(path)
    return None


def version(app: str) -> str:
    try:
        with (Path(app) / "Contents" / "Info.plist").open("rb") as fh:
            return str(plistlib.load(fh).get("CFBundleShortVersionString") or "")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ""


def bundle_id(app: str) -> str:
    try:
        with (Path(app) / "Contents" / "Info.plist").open("rb") as fh:
            return str(plistlib.load(fh).get("CFBundleIdentifier") or DEFAULT_BUNDLE_ID)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return DEFAULT_BUNDLE_ID


def container_dir(bundle: str) -> Path:
    """PowerPoint 沙箱的可写容器（Data 目录）。读写容器外的文件可能弹出授权框，副本必须放在这里。"""
    return Path.home() / "Library" / "Containers" / bundle / "Data"


def _quote(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _osascript(script: str, timeout: float) -> str:
    """运行一段 AppleScript，返回 stdout。非零退出抛 _ScriptFailure，超时抛 subprocess.TimeoutExpired。"""
    done = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if done.returncode != 0:
        raise _ScriptFailure(done.returncode, (done.stderr or done.stdout or "").strip()[:200])
    return done.stdout


def _tell(bundle: str, body: str) -> str:
    return f"tell application id {_quote(bundle)}\n{body.rstrip(chr(10))}\nend tell"


def running(bundle: str) -> bool:
    """`running` 由系统回答，不会启动 PowerPoint。"""
    return _osascript(f"return running of application id {_quote(bundle)}", QUERY_TIMEOUT).strip() == "true"


def open_presentations(bundle: str) -> list[str]:
    """审阅人当前打开的文稿全路径；拿不到路径的文稿跳过。"""
    # tell 块里的变量名一律用 |竖线|：裸标识符先按应用的词典解析，out、in 这类词是 PowerPoint 的枚举，会编译失败。
    # 按序号逐个读路径：`repeat with p in presentations` 要 PowerPoint 交出整个文稿集合，真机上一直不回复。
    script = _tell(
        bundle,
        (
            "set |paths| to {}\n"
            "repeat with |i| from 1 to (count of presentations)\n"
            "\ttry\n"
            "\t\tset end of |paths| to (full name of presentation |i| as text)\n"
            "\tend try\n"
            "end repeat\n"
            "set AppleScript's text item delimiters to linefeed\n"
            "return |paths| as text"
        ),
    )
    return [line for line in _osascript(script, QUERY_TIMEOUT).splitlines() if line.strip()]


def _norm_path(value: str) -> str:
    """PowerPoint 的 full name 可能是 POSIX 路径，也可能是 HFS 路径（卷名:目录:文件）；统一成 POSIX 再比较。"""
    value = value.strip()
    if "/" not in value and ":" in value:
        value = "/" + value.split(":", 1)[1].replace(":", "/")
    return os.path.normcase(os.path.normpath(value)).rstrip("/")


def _same_path(left: str, right: str) -> bool:
    left, right = _norm_path(left), _norm_path(right)
    if left == right:
        return True
    # 同一个文件可由 /tmp 与 /private/tmp、链接或大小写变体指向。
    try:
        return os.path.isabs(left) and os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def matches_file(path: Path, fingerprint: str) -> bool:
    """导出、渲染与发布分开执行，提交前再核对原稿和复用的缓存。"""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return False
    return digest.hexdigest() == fingerprint


def _found(var: str) -> str:
    """tell 块内：|var| 里有没有匹配的文稿。`every … whose` 没匹配到时是 missing value，对它取 count 也是。"""
    return f"|{var}| is not missing value and (count of |{var}|) > 0"


def _match(var: str, posix: str, hfs: str = "|hfs0|") -> str:
    """tell 块内：让 PowerPoint 按全路径找出副本，存进 |var|；找不到时是 missing value 或空列表。

    匹配交给 PowerPoint 在一个事件里完成。真机（PowerPoint 16.118）上 `repeat with p in presentations`
    一直不回复；按序号读完路径再关，两次事件之间审阅人开关别的文稿就会关错。判断有没有找到只能用这个
    形式：`exists (first … whose …)` 只要有文稿开着就返回 true，`first … whose` 找不到时直接报错。
    PowerPoint 16 返回 POSIX 路径，更早的版本返回 HFS 路径，两种都比对。"""
    return (
        f"\tset |{var}| to (every presentation whose full name is {_quote(posix)})\n"
        f"\tif not ({_found(var)}) then set |{var}| to (every presentation whose full name is {hfs})\n"
    )


def _file_refs(*paths: Path) -> tuple[str, str, str]:
    """tell 块外：把路径转成文件引用与 HFS 形式。文件相关的表达式统一放在块外，块内只出现 |竖线| 变量：
    块内的裸词按 PowerPoint 的词典解析。返回 (脚本行, 第一个文件的引用变量, 第一个文件的 HFS 变量)。"""
    lines = []
    for index, path in enumerate(paths):
        lines.append(f"set |file{index}| to POSIX file {_quote(path)}")
        lines.append(f"set |hfs{index}| to (|file{index}| as text)")
    return "\n".join(lines) + "\n", "|file0|", "|hfs0|"


def _quit_if_idle(bundle: str) -> None:
    """PowerPoint 是这次导出启动的：关闭副本后没有其他文稿才退出，恢复到导出前的状态。退不出去也无妨。"""
    with contextlib.suppress(OSError, subprocess.SubprocessError, _ScriptFailure):
        _osascript(_tell(bundle, "\tif (count of presentations) is 0 then quit\n"), QUERY_TIMEOUT)


def _close_copy(bundle: str, copy: Path) -> str:
    """只关这一份副本：按全路径匹配到才关。返回 absent（文稿列表里没有它）、closed（这次关掉了）
    或 stuck（关闭请求发了，副本还开着）。"""
    refs, _deck, hfs = _file_refs(copy)
    found = _found("thePres")
    body = (
        _match("thePres", str(copy), hfs)
        + f'\tif not ({found}) then return "absent"\n'
        + "\tclose (item 1 of |thePres|) saving no\n"
        + _match("thePres", str(copy), hfs)  # 关闭之后重新匹配：确认它真的不在了
        + f'\tif {found} then return "stuck"\n'
        + '\treturn "closed"\n'
    )
    return _osascript(refs + _tell(bundle, body), QUERY_TIMEOUT).strip()


def _cleanup(bundle: str, work: Path, copy: Path, opened: bool, opening: bool) -> str | None:
    """确认副本已经不在 PowerPoint 的文稿列表里，再删目录。顺序反过来会留下一份开在 PowerPoint 里、
    文件却已不存在的文稿。opened：副本打开过。opening：osascript 是被超时或 Ctrl+C 中断的，PowerPoint
    可能还在打开副本，第一次没看到不算数，要连续两次都不在。
    清理期间不响应 Ctrl+C（由 export 持有 fsutil.deferred_interrupts）；关不掉时返回副本文件名，目录保留。"""
    try:
        if not work.is_dir():
            return None
        if opened and running(bundle):
            absent = 0
            for _ in range(CLOSE_ATTEMPTS):
                state = _close_copy(bundle, copy)
                absent = absent + 1 if state == "absent" else 0
                if state == "closed" or (state == "absent" and not (opening and absent < 2)):
                    break
                time.sleep(CLOSE_RETRY_SECONDS)
            else:
                return copy.name
        shutil.rmtree(work)
    except (OSError, subprocess.SubprocessError, _ScriptFailure):
        return copy.name
    return None


def _report_leftover(name: str, work: Path) -> None:
    """把残留副本挂到正在传播的异常上；没有异常时（导出成功但没清理掉）单独报错。"""
    pending = sys.exc_info()[1]
    if pending is None:
        raise PowerpointError("powerpointLeftOpen", left_open=(name, str(work)))
    if isinstance(pending, PowerpointError):
        pending.left_open = (name, str(work))
    else:  # KeyboardInterrupt 等：原样传播，由命令行入口按这个属性补一句提示
        pending.ae_left_open = (name, str(work))


def _script_error(exc: _ScriptFailure) -> PowerpointError:
    """osascript 的失败 → 可诊断的原因。自动化权限被拒与 PowerPoint 拒绝打开时副本从未打开。"""
    text = exc.stderr
    if DENIED in text:
        return PowerpointError("powerpointDenied", text)
    if "-1712" in text or "timed out" in text.lower():
        return PowerpointError("timeout", "PowerPoint")
    if OPEN_REFUSED in text:
        return PowerpointError("powerpointOpenRefused", text)
    return PowerpointError("powerpointFailed", text)


def export(pptx: Path) -> bytes:
    """用本机 PowerPoint 把 PPTX 导出成 PDF，返回 PDF 字节。稿件正在 PowerPoint 中打开时拒绝。"""
    pptx = Path(pptx)
    if not supported():
        raise PowerpointError("powerpointUnsupported")
    app = find_powerpoint()
    if not app:
        raise PowerpointError("noPowerpoint")
    bundle = bundle_id(app)
    container = container_dir(bundle)
    if not container.is_dir():
        raise PowerpointError("noContainer")
    if pptx.with_name(LOCK_PREFIX + pptx.name).exists():
        raise PowerpointError("sourceOpen", pptx.name)
    source = pptx.read_bytes()
    try:
        was_running = running(bundle)
        if was_running and any(_same_path(item, str(pptx.resolve())) for item in open_presentations(bundle)):
            raise PowerpointError("sourceOpen", pptx.name)
    except _ScriptFailure as exc:
        raise _script_error(exc) from None
    except subprocess.TimeoutExpired:
        raise PowerpointError("timeout", "PowerPoint") from None
    work = container / "tmp" / f"ae-{secrets.token_hex(6)}"
    name = f"ae-{secrets.token_hex(8)}.pptx"
    copy = work / name
    pdf = work / "export.pdf"
    opened = False  # 主脚本跑过之后副本才可能打开过；权限被拒、拒绝打开或 osascript 没跑起来时没有
    opening = False  # osascript 被超时或 Ctrl+C 中断，或事件没有应答：PowerPoint 可能还在打开副本
    try:
        work.mkdir(mode=0o700, parents=True)
    except OSError as exc:
        # 目录创建失败不能进入下方清理，尤其不能删除碰巧重名的已有目录。
        raise PowerpointError("copyFailed", exc.strerror or type(exc).__name__) from None
    try:
        try:
            copy.write_bytes(source)
            copy.chmod(0o600)
        except OSError as exc:
            raise PowerpointError("copyFailed", exc.strerror or type(exc).__name__) from None
        # 文件引用与 HFS 形式在 tell 块外构造；AppleScript 自己的超时放宽到 AE 的时限，由 AE 判定超时。
        refs, deck_ref, hfs = _file_refs(copy, pdf)
        match = _match("thePres", str(copy), hfs)
        found = _found("thePres")
        script = (
            refs
            + f"with timeout of {int(EXPORT_TIMEOUT)} seconds\n"
            + _tell(
                bundle,
                f"\topen {deck_ref}\n"
                "\trepeat with |i| from 1 to 40\n"
                + match  # 等副本出现在文稿列表里；不用 exists，真机上只要有文稿开着它就返回 true
                + f"\t\tif {found} then exit repeat\n"
                + "\t\tdelay 0.5\n"
                + "\tend repeat\n"
                + f'\tif not ({found}) then error "copy did not open"\n'
                + "\tsave (item 1 of |thePres|) in |file1| as save as PDF\n"
                + match  # 保存要花时间，审阅人可能开关过别的文稿：关闭前重新匹配
                + f"\tif {found} then close (item 1 of |thePres|) saving no\n",
            )
        )
        script += "\nend timeout"
        try:
            _osascript(script, EXPORT_TIMEOUT + OSASCRIPT_GRACE)
        except subprocess.TimeoutExpired:
            opened = opening = True
            raise PowerpointError("timeout", "PowerPoint") from None
        except _ScriptFailure as exc:
            error = _script_error(exc)
            opened = error.code not in ("powerpointDenied", "powerpointOpenRefused")
            opening = error.code == "timeout"
            raise error from None
        except BaseException:
            opened = opening = True  # Ctrl+C：osascript 结束了，PowerPoint 里的副本未必
            raise
        opened = True
        data = pdf.read_bytes() if pdf.is_file() else b""
        if not data.startswith(b"%PDF-"):
            raise PowerpointError("powerpointFailed", "no PDF" if not data else "not a PDF")
        if not matches_file(pptx, _digest(source)):
            raise PowerpointError("sourceChanged", pptx.name)
        return data
    finally:
        # 关副本、删目录、退出 PowerPoint 期间不响应 Ctrl+C，做完再响应第二次按键
        with fsutil.deferred_interrupts():
            leftover = _cleanup(bundle, work, copy, opened, opening)
            if opened and not was_running:
                _quit_if_idle(bundle)  # 成功、失败都恢复到导出前的状态：这次导出启动的 PowerPoint 没有其他文稿时退出
            if leftover:
                _report_leftover(leftover, work)

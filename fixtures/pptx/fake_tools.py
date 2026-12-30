"""为 PPTX 管线测试生成可直接启动的合成工具。"""

import os
import struct
import sys
import zlib
from pathlib import Path


def blank_pdf(sizes=((960, 540), (960, 540))) -> bytes:
    """合成指定页数与比例的空白 PDF，可直接交给 Poppler。"""
    kids = " ".join(f"{n} 0 R" for n in range(3, len(sizes) + 3))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(sizes)} >>",
        *(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] /Resources <<>> >>" for w, h in sizes),
    ]
    return _pdf(objects)


def text_pdf(*, cropped: bool = False, rotated: bool = False) -> bytes:
    """两页合成 PDF。首个文本框内两行，框外有一段仅在 PDF 中出现的文字。"""
    content = "BT /F1 16 Tf 80 450 Td (AB) Tj 0 -24 Td (CD) Tj 500 -200 Td (PDF-ONLY) Tj ET\n"
    frame = "/MediaBox [0 0 1920 1080] /CropBox [0 0 960 540]" if cropped else "/MediaBox [0 0 960 540]"
    if rotated:
        # 反转内容，抵消页面旋转，让字框位置仍和原文匹配。
        frame += " /Rotate 180"
        content = f"q -1 0 0 -1 960 540 cm {content}Q\n"
    return _pdf(
        [
            "<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
            f"<< /Type /Page /Parent 2 0 R {frame} /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 960 540] /Resources <<>> >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            f"<< /Length {len(content)} >>\nstream\n{content}endstream",
        ]
    )


def _pdf(objects: list[str]) -> bytes:
    raw = bytearray(b"%PDF-1.4\n%synthetic\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(raw))
        raw.extend(f"{n} 0 obj\n{obj}\nendobj\n".encode())
    xref, size = len(raw), len(objects) + 1
    raw.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        raw.extend(f"{offset:010d} 00000 n \n".encode())
    raw.extend(f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(raw)


def solid_png(width: int = 16, height: int = 9) -> bytes:
    """供假 pdftoppm 输出指定比例的单色 PNG。"""

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = (b"\0" + b"\xff" * width) * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


def write_python_tool(bin_dir: Path, name: str, body: str) -> Path:
    if os.name == "nt":
        (bin_dir / f"{name}.py").write_text(body + "\n", encoding="utf-8")
        launcher = bin_dir / f"{name}.cmd"
        launcher.write_bytes(f'@echo off\r\n"{sys.executable}" "%~dp0{name}.py" %*\r\n'.encode("utf-8"))
        return launcher
    launcher = bin_dir / name
    launcher.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


# 伪造 osascript 的脚本体。@@FIXTURES@@、@@SCENE@@ 由 write_fake_osascript 替换成字面量。
FAKE_OSASCRIPT = r"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, @@FIXTURES@@)
import fake_tools  # noqa: E402

scene_path = Path(@@SCENE@@) / "scene.json"
scene = json.loads(scene_path.read_text(encoding="utf-8")) if scene_path.exists() else {}
scripts = [sys.argv[i + 1] for i, arg in enumerate(sys.argv) if arg == "-e"]
text = "\n".join(scripts)


def log(branch):
    # 每次调用的脚本文本记进 calls.log，前面标上识别到的分支
    with (scene_path.parent / "calls.log").open("a", encoding="utf-8") as handle:
        handle.write("[" + branch + "] " + text.replace("\n", "\\n") + "\n")


def save():
    scene_path.write_text(json.dumps(scene), encoding="utf-8")


def fail(message):
    sys.stderr.write("execution error: Microsoft PowerPoint got an error: " + message + "\n")
    sys.exit(1)


# ---- 真机（PowerPoint 16.118）上确认过的行为：脚本踩到就照实报错 ----
if re.search(r"repeat with \|\w+\| in presentations", text):
    fail("`repeat with p in presentations` gets no answer from the real PowerPoint")
if "active presentation" in text or re.search(r"\b(close|save) (active presentation|presentation \d)", text):
    fail("closing or saving by active presentation or bare index can hit the wrong deck (-1)")
if "exists (" in text and " whose " in text:
    fail("`exists (first … whose …)` is true on the real PowerPoint whenever any deck is open")

# ---- 分支：运行状态 / 已打开文稿 / 关闭副本 / 退出 / 导出 ----
closing = any("close (item 1 of |thePres|) saving no" in s and "as save as PDF" not in s for s in scripts)
if "running of application" in text:
    branch = "running"
elif closing:
    branch = "close"
elif "as save as PDF" not in text and "full name of presentation |i|" in text:
    branch = "list"
elif "count of presentations" in text:
    branch = "quit"
else:
    branch = "export"
log(branch)
if branch == "running":
    print("true" if scene.get("running") else "false")
elif branch == "close":
    deck = re.search(r'POSIX file "([^"]+\.pptx)"', text).group(1)
    if f'whose full name is "{deck}"' not in text:
        fail("close must match the copy by full path")
    if scene.get("late_open"):  # 被中断的打开这时才完成：在文稿列表里了，但这一次还关不掉
        scene["late_open"] = False
        scene["open"] = scene.get("open", []) + [deck]
        save()
        print("stuck")
        sys.exit(0)
    mode = scene.get("on_close", "ok")
    if mode == "hang":
        time.sleep(60)
    elif mode == "fail":
        fail("presentation is busy (-1)")
    if deck not in scene.get("open", []):
        print("absent")
        sys.exit(0)
    if mode == "stuck":  # 关闭请求没报错，副本却还开着
        print("stuck")
        sys.exit(0)
    scene["open"] = [item for item in scene["open"] if item != deck]
    save()
    print("closed")
elif branch == "list":
    print("\n".join(scene.get("open", [])))
elif branch == "quit":
    if scene.get("on_quit") == "fail":
        fail("quit was refused (-1)")
    if not scene.get("open"):
        scene["running"] = False
        save()
else:
    mode = scene.get("mode", "ok")
    deck = re.search(r'POSIX file "([^"]+\.pptx)"', text).group(1)
    if f'whose full name is "{deck}"' not in text:
        fail("the export must locate the copy by full path")
    if mode == "hang":  # 导出卡住；late_open 时副本要等清理阶段才「打开完成」
        scene["running"] = True
        if not scene.get("late_open"):
            scene["open"] = scene.get("open", []) + [deck]
        save()
        time.sleep(60)
    if mode == "deny":
        sys.stderr.write(
            "execution error: Not authorized to send Apple events to Microsoft PowerPoint. (-1743)\n"
        )
        sys.exit(1)
    if mode == "event-timeout":
        fail("AppleEvent timed out. (-1712)")
    if mode == "refuse":
        fail("An error of type -9074 has occurred. (-9074)")  # 正显示对话框或等待授权，打不开副本
    if mode == "fail":
        fail("boom (-1)")
    target = re.search(r'POSIX file "([^"]+\.pdf)"', text).group(1)
    sizes = scene.get("pdf") or [(960, 540), (960, 540)]
    Path(target).write_bytes(b"not a pdf" if mode == "not-pdf" else fake_tools.blank_pdf(sizes))
    scene["running"] = True
    scene["open"] = scene.get("open", []) + [deck]
    if mode == "edit-source":
        Path(scene["edit"]).write_bytes(Path(scene["edit"]).read_bytes() + b"\0edited")
    if mode != "leave-open":  # 主脚本末尾重新定位并关闭
        scene["open"] = [item for item in scene["open"] if item != deck]
    save()
"""


def write_fake_osascript(bin_dir: Path, scene_dir: Path) -> Path:
    """伪造 osascript：按 scene_dir/scene.json 模拟 PowerPoint 的运行状态、已打开文稿与导出结果。

    每次调用把识别到的分支名与脚本文本追加到 scene_dir/calls.log。场景字段：running、open（已打开文稿的全路径）、
    mode（ok / deny / refuse / event-timeout / fail / hang / not-pdf / edit-source / leave-open）、edit、
    on_close（ok / fail / hang / stuck）、on_quit（fail）、late_open（被中断的打开到清理阶段才完成）、
    pdf（导出 PDF 各页的宽高列表，默认两页 16:9）。
    """
    scene_dir.mkdir(parents=True, exist_ok=True)
    body = FAKE_OSASCRIPT.replace("@@FIXTURES@@", repr(str(Path(__file__).resolve().parent)))
    body = body.replace("@@SCENE@@", repr(str(scene_dir)))
    return write_python_tool(bin_dir, "osascript", body)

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

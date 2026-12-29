#!/usr/bin/env python3
"""PPTX 渲染辅助（issue #180）：调用可选本机工具把演示文稿渲染成逐页图片。

这是逐页视觉检查的前半段：探测本机的 LibreOffice（soffice）与 poppler
（pdftoppm），把 .pptx 转成 PDF 再转成逐页 PNG，并写出 `ae-pptx-render/1`
渲染清单（工具与版本、逐页图片哈希、被渲染文件的 sha256）。看图由宿主
Agent 执行——生成图片或跑完检测不等于已经逐页看图。

工具是可选依赖：缺失或失败时如实给状态与诊断，不动 HTML 审阅；探测顺序为
AE_SOFFICE / AE_PDFTOPPM 环境变量，再 PATH，再 macOS 的 LibreOffice 安装
位置。只用 Python 标准库。

用法：
    python3 pptx_render.py deck.pptx --out-dir pages/ [--locale zh-CN] [--json]

退出码：0 渲染成功；1 工具缺失或转换失败；2 输入或用法错误。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fsutil
import i18n
import vault
import vault_reviews

RENDER_SCHEMA = "ae-pptx-render/1"

# 渲染 DPI：150 在 1280×720 画布上得到清晰可读的逐页图。
RENDER_DPI = 150
_SOFFICE_MAC_CANDIDATES = ("/Applications/LibreOffice.app/Contents/MacOS/soffice",)
_IMAGE_RE = re.compile(r"page-(\d+)\.png$")


def _t(loc: str, key: str, **params: object) -> str:
    return i18n.translate(i18n.catalog(loc), key, **params)


def _version_of(binary: Path, flag: str, *, env: dict[str, str] | None = None) -> str:
    """仅记录成功探测到的版本号，避免把错误信息当作工具版本。"""
    try:
        done = subprocess.run([str(binary), flag], capture_output=True, text=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    first = (done.stdout or done.stderr).strip().splitlines()
    if done.returncode or not first:
        return ""
    matched = re.search(r"\d+(\.\d+)+", first[0])
    return matched.group(0) if matched else ""


def _probe(env_var: str, name: str, mac_candidates: tuple[str, ...] = ()) -> Path | None:
    override = os.environ.get(env_var, "").strip()
    if override:
        candidate = Path(override)
        return candidate if candidate.is_file() else None
    found = shutil.which(name)
    if found:
        return Path(found)
    for path in mac_candidates:
        candidate = Path(path)
        if candidate.is_file():
            return candidate
    return None


def _diagnose_missing(loc: str, which: str, env_var: str) -> str:
    return _t(loc, "pptxrender.reason.missingTool", tool=which, env=env_var)


def render_deck(path: Path, out_dir: Path, locale: str | None = None) -> dict:
    """渲染演示文稿为逐页 PNG；返回 ae-pptx-render/1 清单（含不可用状态）。"""
    path = Path(path)
    loc = i18n.resolve_locale(locale, system_languages=i18n.system_languages())
    pptx_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest: dict = {
        "schema": RENDER_SCHEMA,
        "file": path.name,
        "pptxSha256": pptx_sha,
        "status": "unavailable",
        "renderer": {},
        "pages": [],
        "diagnosis": [],
        "outDir": out_dir.name,
    }
    out_dir = Path(out_dir)
    temp_root = vault_reviews.temp_dir_for(path, out_dir)
    version_env = vault_reviews.subprocess_temp_env(temp_root) if temp_root is not None else None
    soffice = _probe("AE_SOFFICE", "soffice", _SOFFICE_MAC_CANDIDATES)
    pdftoppm = _probe("AE_PDFTOPPM", "pdftoppm")
    if soffice is None:
        manifest["diagnosis"].append(_diagnose_missing(loc, "soffice", "AE_SOFFICE"))
    else:
        version = _version_of(soffice, "--version", env=version_env)
        manifest.update(tool="LibreOffice soffice", version=version)
        manifest["renderer"]["soffice"] = {"name": "LibreOffice", "version": version, "path": soffice.name}
    if pdftoppm is None:
        manifest["diagnosis"].append(_diagnose_missing(loc, "pdftoppm", "AE_PDFTOPPM"))
    else:
        version = _version_of(pdftoppm, "-v", env=version_env)
        manifest["renderer"]["pdftoppm"] = {"name": "poppler pdftoppm", "version": version, "path": pdftoppm.name}
    if soffice is None or pdftoppm is None:
        return manifest

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ae-pptx-render-", dir=temp_root) as workdir:
        work = Path(workdir)
        proc_env = None
        if temp_root is not None:
            sub_tmp = work / "tmp"
            sub_tmp.mkdir(mode=0o700, exist_ok=True)
            proc_env = vault_reviews.subprocess_temp_env(sub_tmp)
        profile = (work / "lo-profile").as_uri()
        try:
            done = subprocess.run(
                [
                    str(soffice),
                    "--headless",
                    f"-env:UserInstallation={profile}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(work),
                    str(path),
                ],
                capture_output=True,
                text=True,
                env=proc_env,
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            manifest["status"] = "failed"
            manifest["diagnosis"].append(_t(loc, "pptxrender.reason.timeout"))
            return manifest
        pdf = work / (path.stem + ".pdf")
        if done.returncode or not pdf.is_file():
            manifest["status"] = "failed"
            detail = (done.stderr or done.stdout or "").strip().splitlines()
            manifest["diagnosis"].append(
                _t(loc, "pptxrender.reason.conversionFailed", detail=detail[0][:200] if detail else "")
            )
            return manifest
        try:
            render = subprocess.run(
                [str(pdftoppm), "-png", "-r", str(RENDER_DPI), str(pdf), str(work / "page")],
                capture_output=True,
                text=True,
                env=proc_env,
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            manifest["status"] = "failed"
            manifest["diagnosis"].append(_t(loc, "pptxrender.reason.timeout"))
            return manifest
        if render.returncode != 0:
            manifest["status"] = "failed"
            manifest["diagnosis"].append(_t(loc, "pptxrender.reason.pageRenderFailed", code=render.returncode))
            return manifest
        pages = []
        for image in sorted(work.glob("page-*.png")):
            matched = _IMAGE_RE.fullmatch(image.name)
            if not matched:
                continue
            pages.append(
                {
                    "page": int(matched.group(1)),
                    "image": image.name,
                    "sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                }
            )
        pages.sort(key=lambda entry: entry["page"])
        if not pages:
            manifest["status"] = "failed"
            manifest["diagnosis"].append(_t(loc, "pptxrender.reason.noPages"))
            return manifest
        # 只有本次转换成功的页图进入清单；缩短文稿时移除上一轮多出的页图。
        current_names = {entry["image"] for entry in pages}
        for entry in pages:
            shutil.copyfile(work / entry["image"], out_dir / entry["image"])
        for image in out_dir.glob("page-*.png"):
            if _IMAGE_RE.fullmatch(image.name) and image.name not in current_names and image.is_file():
                image.unlink()
    manifest["status"] = "ok"
    manifest["pages"] = pages
    return manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="把 PPTX 渲染成逐页 PNG 并写渲染清单（可选工具：soffice + pdftoppm）")
    parser.add_argument("pptx", help="要渲染的 .pptx 文件")
    parser.add_argument("--out-dir", required=True, help="逐页图片输出目录")
    parser.add_argument("--locale")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    fsutil.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        loc = i18n.resolve_locale(args.locale, system_languages=i18n.system_languages())
    except i18n.LocaleError as exc:
        print(_t("zh-CN", "pptxrender.badLocale", locale=exc.params.get("locale", "")), file=sys.stderr)
        print(_t("en", "pptxrender.badLocale", locale=exc.params.get("locale", "")), file=sys.stderr)
        return 2
    path = Path(args.pptx)
    if not path.is_file():
        print(_t(loc, "pptxrender.fileMissing", path=str(path)), file=sys.stderr)
        return 2
    try:
        manifest = render_deck(path, Path(args.out_dir), locale=loc)
    except vault.VaultError as exc:
        print(f"{exc.code}: {_t(loc, f'vault.err.{exc.code}')}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(manifest, ensure_ascii=False))
    else:
        print(
            _t(
                loc,
                "pptxrender.summary",
                file=manifest["file"],
                status=manifest["status"],
                pages=len(manifest["pages"]),
            )
        )
        for line in manifest["diagnosis"]:
            print(f"  - {line}")
    return 0 if manifest["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())

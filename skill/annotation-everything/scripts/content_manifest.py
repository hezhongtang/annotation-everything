"""技能副本的内容指纹：保留目录和软链接，不跟随软链接。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat


# 自动更新与手动升级共用的最低运行条件。
REQUIRED_FILES = (
    "scripts/serve.py",
    "scripts/notes.py",
    "scripts/notes_store.py",
    "scripts/analysis_store.py",
    "scripts/build_viewer.py",
    "scripts/viewer_template.html",
    "scripts/skill_sources.py",
    "scripts/report_check.py",
    "scripts/report_freshness.py",
    "scripts/docx_review.py",
    "scripts/docx_edit.py",
    "scripts/word_context.py",
    "scripts/word_revisions.py",
    "scripts/word_taskpane.py",
    "scripts/export_format.py",
    "scripts/pptx_reader.py",
    "scripts/pptx_build.py",
    "scripts/pptx_powerpoint.py",
    "scripts/pptx_render.py",
    "scripts/pptx_edit.py",
    "scripts/check_pptx_fonts.py",
    "scripts/pptx_report.py",
    "scripts/pptx_check.py",
    "scripts/match.py",
    "scripts/listener.py",
    "scripts/wakeup.py",
    "scripts/vault.py",
    "scripts/vault_daemon.py",
    "scripts/vault_move.py",
    "scripts/vault_reviews.py",
    "scripts/video_review.py",
    "scripts/video_engines.py",
    "scripts/video_source.py",
    "SKILL.md",
    "references/agent-mechanisms.en.md",
    "references/agent-mechanisms.zh-CN.md",
    "references/analysis.en.md",
    "references/analysis.zh-CN.md",
    "references/formats.en.md",
    "references/formats.md",
    "references/generation-pptx.en.md",
    "references/generation-pptx.zh-CN.md",
    "references/generation.en.md",
    "references/generation.zh-CN.md",
    "references/protocol.md",
    "references/receiver-binding.en.md",
    "references/receiver-binding.zh-CN.md",
    "references/report-base.css",
    "references/word-native.en.md",
    "references/word-native.zh-CN.md",
    "references/workflow.en.md",
    "references/workflow.zh-CN.md",
    "scripts/update.py",
    "scripts/content_manifest.py",
    "scripts/i18n.py",
    "scripts/ledger.py",
    "scripts/fsutil.py",
    "scripts/review_overview.py",
    "scripts/review_stop.py",
    "scripts/review_save.py",
    "locales/zh-CN.json",
    "locales/en.json",
    "word-taskpane/context.pane.html",
    "word-taskpane/icon-16.png",
    "word-taskpane/icon-32.png",
    "word-taskpane/icon-80.png",
    "word-taskpane/index.html",
    "word-taskpane/manifest.xml",
    "word-taskpane/revision-batch.pane.html",
    "word-taskpane/revisions.pane.html",
    "word-taskpane/word-evidence.js",
)


def missing_required(root: Path) -> list[str]:
    return [name for name in REQUIRED_FILES if not (root / name).is_file() or (root / name).is_symlink()]


# 正式安装与更新排除的顶层目录：只按传入技能根下的顶层路径排除，不波及嵌套同名目录。
TOP_LEVEL_EXCLUDED_DIRS = ("evals",)


def _excluded_key(rel: str) -> bool:
    return rel.split("/", 1)[0] in TOP_LEVEL_EXCLUDED_DIRS


def snapshot(root: Path, include_evals: bool = False) -> dict:
    """目录内容快照；默认排除顶层 evals/（与正式分发一致），include_evals=True 时保留。

    只跳过传入 root 直属的 evals 条目；若 root 本身就是 evals/ 目录，其内部照常登记。
    """
    return _snapshot(root, include_evals)


def without_evals(tree: dict) -> dict:
    """去掉快照或安装记录 tree 里顶层评测目录的条目，统一两侧的分发范围口径。"""
    return {key: value for key, value in tree.items() if not _excluded_key(key)}


def matches_installed_tree(root: Path, expected: dict) -> bool:
    """核对安装副本与安装记录 tree 是否一致，同时保护旧副本里的 evals/ 本地改动。

    非评测部分在两侧同时剔除 evals 条目后精确比对。评测部分：旧记录登记过 evals/ 时，
    要求磁盘上的 evals/ 与旧记录完全一致（无本地修改、删除或混入未知文件）才允许退出；
    记录不含 evals/ 时，副本里也不得多出 evals/ 内容。
    """
    actual = _snapshot(root, True)
    if without_evals(actual) != without_evals(expected):
        return False
    expected_evals = {key: value for key, value in expected.items() if _excluded_key(key)}
    actual_evals = {key: value for key, value in actual.items() if _excluded_key(key)}
    if expected_evals:
        return actual_evals == expected_evals
    return not actual_evals


def _snapshot(root: Path, include_evals: bool) -> dict:
    result = {".": ["dir", stat.S_IMODE(root.stat().st_mode)]}

    def visit(directory: Path) -> None:
        with os.scandir(directory) as items:
            for item in sorted(items, key=lambda entry: entry.name):
                path = Path(item.path)
                rel = path.relative_to(root).as_posix()
                if not include_evals and _excluded_key(rel):
                    continue
                if rel == ".install-record.json" or item.name == ".DS_Store":
                    continue
                if item.is_symlink():
                    result[rel] = ["link", os.readlink(path)]
                elif item.is_dir(follow_symlinks=False):
                    if item.name != "__pycache__":
                        result[rel] = ["dir", stat.S_IMODE(item.stat(follow_symlinks=False).st_mode)]
                        visit(path)
                elif item.is_file(follow_symlinks=False) and path.suffix not in (".pyc", ".pyo"):
                    result[rel] = [
                        "file",
                        stat.S_IMODE(item.stat(follow_symlinks=False).st_mode),
                        hashlib.sha256(path.read_bytes()).hexdigest(),
                    ]
                else:
                    result[rel] = ["other"]

    visit(root)
    return result

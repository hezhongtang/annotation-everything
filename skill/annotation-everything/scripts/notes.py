#!/usr/bin/env python3
"""批注命令行：给 Claude 读批注、标已处理、导入旧批注用。服务开着也能安全使用（共用同一把文件锁）。

用法：
  python3 notes.py show <审阅目录> [--all] [--page 7] [--json]   # 默认只列未处理，按页分组的 Markdown
  python3 notes.py resolve <审阅目录> <id> [<id> ...] --note "改了什么"
  python3 notes.py reopen <审阅目录> <id> [<id> ...]
  python3 notes.py import <审阅目录> <文件> [--force]   # 页面导出的 JSON（含别处救回的未保存改动），或旧版 Markdown；
                                                       # JSON 带的审阅标识与目录不同时拒绝，确认要导就加 --force
  python3 notes.py wait <审阅目录> [--timeout 秒]   # 阻塞到用户点「交给 Agent」，输出提交内容与未处理批注
  python3 notes.py confirm <审阅目录> [--seq N]   # 绑定会话确认接手当前处理中的批次，再次打印工作；不重新认领
  python3 notes.py claim <审阅目录>   # 不等待：有等待接收的提交就接收（输出 JSON，退出码 0），没有返回 3
  python3 notes.py done <审阅目录> --summary "处理摘要"   # 收尾这一批：记下解决了哪些、页面显示摘要
  python3 notes.py batches <审阅目录> [--last 3] [--json]   # 处理记录：每批解决了几条、处理摘要
  python3 notes.py review <审阅目录> <id> ... --ok | --revise | --return [--note "理由"]   # 复核结论
  python3 notes.py diff <审阅目录> [--batch N] [--to current] [--page 7]   # 看初改动了源文件的哪些地方
  python3 notes.py skills <审阅目录> [--set "名称=说明" ...] [--add ...] [--remove ...] [--clear]
                    [--always "名称=范围" ...] [--always-add ...] [--always-remove 名称 ...] [--always-clear]
                                                   # 常驻技能：每条批注（按范围：全部/报告/讲稿/风格优化）都先调用
                                                   # 维护技能目录：页面「技能」输入栏的候选

<审阅目录> 处也可以写审阅标识（或至少 4 位前缀），从本机审阅台账查目录。

退出码：0 成功（wait：收到提交；confirm：已写下或已有本绑定的接手回执）；1 部分 id 不存在；2 参数、目录或绑定不对；3 wait 超时，或 confirm 没有可确认的批次；4 审阅停止（不要重新挂起）；5 confirm 有多个处理中的批次。
处理人默认记为 claude（在 Claude Code 里运行时）或 agent，可用 --by 指定。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docx_review  # noqa: E402
import export_format as ef  # noqa: E402
import fsutil  # noqa: E402
import i18n  # noqa: E402
import ledger  # noqa: E402
import notes_store as store  # noqa: E402
import pptx_reader  # noqa: E402
import review_stop  # noqa: E402
import vault  # noqa: E402
import vault_reviews  # noqa: E402
import video_review  # noqa: E402
import video_source  # noqa: E402
import wakeup  # noqa: E402
import listener  # noqa: E402
import analysis_store  # noqa: E402
from build_viewer import (
    BuildError,
    FIELD_LABEL,
    field_name,
    find_pages,
    page_heads,  # noqa: E402
    resolve_sources,
    strip_tags,
    write_private,
)
import difflib  # noqa: E402
import match  # noqa: E402
import report_freshness  # noqa: E402


def _inherited_update_lock(value: str | None) -> bool:
    """重启后的进程只信任仍指向当前技能副本协调锁的文件描述符。"""
    try:
        fd = int(value or "")
        held = os.fstat(fd)
        current = ledger.update_lock_path().stat()
        if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
            return False
        fsutil.lock_fd(fd, exclusive=False)
        return True
    except (OSError, ValueError):
        return False


def _interpreter_options() -> list[str]:
    """重启前保留解释器隔离和运行选项；Python 3.9 没有 sys.orig_argv。"""
    original = getattr(sys, "orig_argv", None)
    if original:
        options = []
        index = 1
        while index < len(original):
            token = original[index]
            if token in ("-", "--") or token.startswith(("-c", "-m")) or not token.startswith("-"):
                break
            options.append(token)
            if token in ("-W", "-X", "--check-hash-based-pycs") and index + 1 < len(original):
                index += 1
                options.append(original[index])
            index += 1
        return options
    flags = sys.flags
    options = []
    if flags.isolated:
        options.append("-I")
    else:
        if flags.ignore_environment:
            options.append("-E")
        if flags.no_user_site:
            options.append("-s")
    for name, option in (
        ("no_site", "-S"),
        ("dont_write_bytecode", "-B"),
        ("inspect", "-i"),
        ("quiet", "-q"),
        ("safe_path", "-P"),
    ):
        if getattr(flags, name, False) and not (name == "safe_path" and flags.isolated):
            options.append(option)
    for name, option in (("optimize", "O"), ("bytes_warning", "b"), ("verbose", "v"), ("debug", "d")):
        count = getattr(flags, name, 0)
        if count:
            options.append("-" + option * count)
    for warning in sys.warnoptions:
        options.extend(("-W", warning))
    for key, value in getattr(sys, "_xoptions", {}).items():
        options.extend(("-X", key if value is True else f"{key}={value}"))
    return options


def load_manifest(review_dir: Path) -> dict[str, Any]:
    return ledger.read_manifest(review_dir)  # 读不了或不是 JSON 对象都返回 {}


def _serving_url(review_dir: Path, suffix: str) -> str | None:
    """本机服务在线时给出可直开的绝对 URL；读不到运行状态就只报相对路径。"""
    try:
        info = json.loads(ledger.status_file(review_dir).read_text(encoding="utf-8"))
        port = info.get("port") if isinstance(info, dict) else None
    except (OSError, ValueError):
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        return None
    return f"http://127.0.0.1:{port}{suffix}"


def handoff_claim_payload(d: Path, item: dict[str, Any], manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """claim JSON 的完整负载：自含批次范围与每条批注的交接材料，不用再读 show --batch。

    每条材料带原话、视频定位（版本、帧或区间、可选点/框）与可访问证据（媒体 URL 与审阅内
    私有路径）；视频审阅已绑定源工程时另带引擎、工程根、入口与对准的成片版本。
    """
    manifest = manifest if manifest is not None else load_manifest(d)
    out = {k: v for k, v in item.items() if k not in ("openIds", "videoSubmission")}
    submitted = item.get("videoSubmission") or {}
    out["noteIds"] = list(item.get("openIds") or [])
    out["reviewId"] = manifest.get("reviewId")
    video = submitted.get("video", manifest.get("video"))
    if not isinstance(video, dict):
        return out
    out["video"] = video_review.public_manifest({**manifest, "video": video})
    brief = video_source.agent_brief(video)
    if brief is not None:
        out["sourceProject"] = brief
    notes = submitted["notes"] if submitted else store.load(d)["notes"]
    by_id = {n.get("id"): n for n in notes}
    materials = []
    for nid in out["noteIds"]:
        note = by_id.get(nid)
        if not isinstance(note, dict):
            continue
        material: dict[str, Any] = {"noteId": nid, "text": str(note.get("text") or "")}
        if note.get("quote"):
            material["quote"] = str(note["quote"])
        anchor = note.get("video") if isinstance(note.get("video"), dict) else None
        if isinstance(anchor, dict) and anchor.get("v") == 1 and anchor.get("versionId"):
            keys = (
                "versionId",
                "fps",
                "timebase",
                "frames",
                "videoWidth",
                "videoHeight",
                "frame",
                "startFrame",
                "endFrame",
                "mark",
            )
            material["video"] = {k: anchor[k] for k in keys if anchor.get(k) is not None}
            version_id = str(anchor["versionId"])
            try:
                version = video_review.registered_version({"video": video}, version_id)
            except video_review.VideoError:
                version = {}
            if version:
                media: dict[str, Any] = {"url": video_review.media_url(manifest["reviewId"], version_id)}
                if version.get("path"):
                    media["path"] = version["path"]
                if version.get("sha256"):
                    media["sha256"] = version["sha256"]
                absolute = _serving_url(d, media["url"])
                if absolute:
                    media["absoluteUrl"] = absolute
                material["media"] = media
        if isinstance(note.get("videoReview"), dict):
            material["videoReview"] = note["videoReview"]
        materials.append(material)
    out["materials"] = materials
    return out


def stored_locale(review_dir: Path, manifest: dict[str, Any] | None = None) -> str | None:
    """审阅里保存的语言选择；没有（旧审阅）返回 None。

    manifest：调用方已读好的 review.json（不重复打开同一份文件时传入）；不传就自己读。"""
    value = (manifest if manifest is not None else load_manifest(review_dir)).get("locale")
    return value if isinstance(value, str) else None


def cli_locale(explicit: object, review_dir: Path, manifest: dict[str, Any] | None = None) -> str:
    """命令行的语言：--locale 优先于 AE_LOCALE，再优先于审阅设置，最后中文。"""
    return i18n.resolve_locale(
        i18n.effective_choice(explicit, os.environ.get("AE_LOCALE"), stored_locale(review_dir, manifest)),
        system_languages=i18n.system_languages(),
    )


def default_agent() -> str:
    return "claude" if os.environ.get("CLAUDECODE") else "agent"


# 批次状态、痕迹动作、阶段与批注状态：存储值 → 界面消息 key（存储值本身不随语言改写）
STATUS_KEY = {
    "pending": "cli.batch.status.pending",
    "claimed": "cli.batch.status.claimed",
    "drafted": "cli.batch.status.drafted",
    "review": "cli.batch.status.review",
    "reviewing": "cli.batch.status.reviewing",
    "done": "cli.batch.status.done",
}
NOTE_STATUS_KEY = {"open": "cli.status.open", "drafted": "cli.status.drafted", "resolved": "cli.status.resolved"}
ACTION_KEY = {
    "drafted": "cli.batch.trail.action.drafted",
    "resolved": "cli.batch.trail.action.resolved",
    "finalized": "cli.batch.trail.action.finalized",
    "approved": "cli.batch.trail.action.approved",
    "revised": "cli.batch.trail.action.revised",
    "returned": "cli.batch.trail.action.returned",
    "reopened": "cli.batch.trail.action.reopened",
    "accepted": "cli.batch.trail.action.accepted",
    "missing_evidence": "cli.batch.trail.action.missingEvidence",
    "question": "cli.batch.trail.action.question",
    "replied": "cli.batch.trail.action.replied",
    "relocate": "cli.batch.trail.action.relocate",
    "relocated": "cli.batch.trail.action.relocated",
    "failed": "cli.batch.trail.action.failed",
}
STAGE_KEY = {"draft": "cli.batch.stageName.draft", "review": "cli.batch.stageName.review"}
# 人读命令遵循同一语言优先级；claim 的原始 JSON 与技能设置另有归属。
LOCALIZED_CMDS = (
    "ensure-wait",
    "confirm",
    "show",
    "wait",
    "batches",
    "done",
    "review",
    "video-receipt",
    "diff",
    "resolve",
    "reopen",
    "import",
    "export",
    "analysis",
    "analysis-writeback",
    "suggest-analysis",
    "analysis-check",
    "analysis-redecide",
    "analysis-note",
    "analysis-history",
    "analysis-line",
    "analysis-refute",
)
# 常驻技能的范围：存储值 → 界面显示的消息 key（存储值本身不随语言改写）
ALWAYS_SCOPE_KEY = {
    "all": "viewer.hand.scope.all",
    "报告": "viewer.hand.scope.report",
    "讲稿": "viewer.hand.scope.script",
    "style": "viewer.hand.scope.style",
}


def cli_text(lang: str | None):
    """按当前语言取命令行文案；缺译时回退到另一种语言（词典自检保证两种语言齐备）。"""
    catalogs = i18n.load_all()  # 读一次缓存住：处理记录可能几百批，不能每条消息都读一遍文件
    cat = cli_catalog(lang)

    def t(msg: str, **params: object) -> str:
        return i18n.translate(cat, msg, catalogs=catalogs, **params)

    return t


def cli_catalog(lang: str | None) -> dict:
    """按语言取词典（读一次缓存住）；语言不在支持列表时退回中文。"""
    catalogs = i18n.load_all()
    return catalogs.get(lang or i18n.DEFAULT_LOCALE) or catalogs[i18n.DEFAULT_LOCALE]


def label(t, key: str, fallback: object = "") -> str:
    """词典里有这条消息才用；旧数据里的未知取值按原文显示，不猜。"""
    try:
        return t(key)
    except i18n.MissingMessageError:
        return str(fallback or "")


def always_text(t, items: object) -> str:
    """常驻技能摘要：名称保持原文，范围只改显示（导出与存储的写法不变）。"""
    out = []
    for x in items or []:
        if not isinstance(x, dict):
            continue
        scope = ALWAYS_SCOPE_KEY.get(x.get("scope"))
        out.append(
            t(
                "cli.hand.alwaysItem",
                name=str(x.get("name") or ""),
                scope=label(t, scope) if scope else str(x.get("scope") or ""),
            )
        )
    return t("cli.hand.itemSep").join(out)


def trail_text(n: dict[str, Any], last: int = 4, lang: str | None = None) -> str:
    """处理痕迹（最近几步）：谁、哪个阶段、做了什么、理由。执行者名称与理由保持原文。"""
    t = cli_text(lang)
    parts = []
    for e in (n.get("trail") or [])[-last:]:
        if not isinstance(e, dict):
            continue
        who = t("cli.batch.trail.whoPage") if e.get("by") == "page" else str(e.get("by") or "")
        action = label(t, ACTION_KEY.get(e.get("action"), ""), e.get("action"))
        batch = t("cli.batch.trailBatch", batch=e["batch"]) if e.get("batch") else ""
        note = t("cli.batch.trailNote", note=str(e.get("note"))[:80]) if e.get("note") else ""
        parts.append(t("cli.batch.trailEntry", action=action, who=who, batch=batch, note=note))
    return " → ".join(parts)


def target_text(h: dict[str, Any], lang: str | None = None, *, video: bool = False) -> str:
    """这批的要求：做到定稿还是停在待复核、能不能派子代理、要不要全量勾稽。"""
    t = cli_text(lang)
    review_required = video or h.get("videoStats") is not None or h.get("target") == "review"
    out = t("cli.hand.target.review" if review_required else "cli.hand.target.final")
    out += t("cli.hand.subagents.ok" if h.get("allowSubagents") else "cli.hand.subagents.no")
    if h.get("fullCheck"):
        out += t("cli.hand.fullCheck")
    return out


def handoff_error_text(error: store.NoteError, lang: str | None = None) -> str:
    """只翻译已知交接错误；中文和未知错误保留原始诊断，不解析异常字符串。"""
    if isinstance(error, store.VideoCommitError):
        return error.localized(cli_text(lang))
    messages = i18n.HANDOFF_ERROR_KEYS
    protection_codes = (
        "analysis-locked",
        "bad-option",
        "draft-basis-changed",
        "note-not-changed",
        "bad-updates",
        "updates-required",
        "update-not-pending",
        "update-source-changed",
        "round-not-answerable",
    )
    if isinstance(error, store.HandoffError) and error.code in protection_codes:
        return cli_text(lang)("cli.analysis.protect.error." + error.code)
    if isinstance(error, store.HandoffError) and error.code in (
        "checkpoint-not-found",
        "line-not-found",
        "analysis-pending-rounds",
        "analysis-closed",
    ):
        return cli_text(lang)("cli.analysis.history.error." + error.code)
    if isinstance(error, store.HandoffError) and error.code in (
        "assumption-not-found",
        "bad-dead-ends",
        "dead-end-option",
        "dead-end-line",
        "dead-end-obsolete",
    ):
        t = cli_text(lang)
        params = dict(error.params)
        if error.code in ("dead-end-option", "dead-end-line"):
            params["assumptions"] = " / ".join(params.get("assumptions", [])) or t(
                "cli.analysis.resolution.noAssumptions"
            )
        return t("cli.analysis.resolution.error." + error.code, **params)
    if lang != "en" or not isinstance(error, store.HandoffError) or error.code not in messages:
        return str(error)
    t = cli_text(lang)
    params = dict(error.params)
    if error.code == "unreviewed":
        params.update(count=len(params["ids"]), ids=t("cli.hand.itemSep").join(params["ids"]))
    elif error.code == "incomplete-video-receipt":
        params["ids"] = t("cli.hand.itemSep").join(params["ids"])
    elif error.code == "receipt-batch-mismatch" and isinstance(params.get("batches"), list):
        params["batches"] = t("cli.hand.itemSep").join(str(n) for n in params["batches"])
    if error.code == "ambiguous-batches":
        params["batches"] = t("cli.hand.itemSep").join(
            t("cli.hand.error.batchState", seq=seq, status=label(t, STATUS_KEY.get(status, ""), status))
            for seq, status in params["batches"]
        )
    if "status" in params:
        params["status"] = label(t, STATUS_KEY.get(params["status"], ""), params["status"])
    if error.code == "note-in-progress" and not params.get("by"):
        params["by"] = t("cli.hand.agentFallback")  # 批次还没记下是谁领的
    if error.code == "note-not-reviewing":
        params["batch"] = (
            t("cli.hand.error.batchState", seq=params["seq"], status=params["status"])
            if params["seq"] is not None and params["status"]
            else t("cli.hand.error.noReviewBatch")
        )
    return t(messages[error.code], **params)


def handoff_lines(state: dict[str, Any] | None, lang: str | None = None, *, video: bool = False) -> list[str]:
    """「交给 Agent」提交的摘要行（附言是用户在页面上写给代理的话）。"""
    t = cli_text(lang)
    if not state or not state.get("latest"):
        return []
    h = state["latest"]
    out = [
        t(
            "cli.hand.latest",
            seq=h["seq"],
            status=label(t, STATUS_KEY.get(h.get("status"), ""), h.get("status")),
            at=h.get("at"),
            count=h.get("openCount"),
        )
    ]
    if message := store.handoff_user_message(h):
        out.append(t("cli.hand.userMessage", message=message))
    if h.get("status") == "done":
        out.append(
            t("cli.hand.resolvedCount", count=h.get("resolvedCount", 0))
            + (t("cli.hand.summary", summary=h["summary"]) if h.get("summary") else "")
        )
    if state.get("total"):
        out.append(t("cli.hand.history", count=state["total"]))
    if state.get("pending") or state.get("claimed") or state.get("review") or state.get("reviewing"):
        out.append(
            t(
                "cli.hand.inFlight",
                pending=state.get("pending", 0),
                claimed=state.get("claimed", 0),
                review=state.get("review", 0),
                reviewing=state.get("reviewing", 0),
            )
        )
    if state.get("drafted"):
        out.append(t("cli.hand.videoDrafted" if video else "cli.hand.drafted", count=state["drafted"]))
    for b in state.get("open") or []:
        out.append(
            t(
                "cli.hand.open",
                seq=b["seq"],
                status=label(t, STATUS_KEY.get(b.get("status"), ""), b.get("status")),
                target=target_text(b, lang, video=video),
            )
            + (t("cli.hand.unclaimed") if b.get("status") in ("pending", "review") else "")
        )
    return out


def mark_numbers(notes: list[dict[str, Any]]) -> dict[str, int]:
    """与页面一致：同一页带标注（点或框）的批注按出现顺序编号 1、2、3…（实现在 export_format，导出双方共用）"""
    return ef.mark_numbers(notes)


def batches_text(
    state: dict[str, Any], notes: list[dict[str, Any]], *, limit: int | None = None, lang: str | None = None
) -> str:
    """处理记录：每次「交给 Agent」算一批，列出提交、接收、收尾、这批解决了哪些批注和处理摘要（新的在前）。"""
    t = cli_text(lang)
    sep = t("cli.hand.itemSep")
    hist = state.get("history") or []
    by_id = {n.get("id"): n for n in notes}
    counts = t(
        "cli.batch.counts", done=state.get("done", 0), claimed=state.get("claimed", 0), pending=state.get("pending", 0)
    )
    for k in ("drafted", "review", "reviewing"):
        if state.get(k):
            counts += t("cli.batch.countsMore", status=label(t, STATUS_KEY.get(k, ""), k), count=state[k])
    out = [t("cli.batch.title", total=len(hist), counts=counts, count=len(hist))]
    for h in hist[:limit] if limit else hist:
        who = h.get("doneBy") or h.get("claimedBy") or ""
        out.append(
            t(
                "cli.batch.item",
                seq=h.get("seq"),
                status=label(t, STATUS_KEY.get(h.get("status"), ""), h.get("status")),
                who=t("cli.batch.who", who=who) if who else "",
            )
        )
        out.append(
            t("cli.batch.submitted", at=h.get("at"), count=h.get("openCount"))
            + (t("cli.batch.pages", pages=sep.join(map(str, h.get("pages") or []))) if h.get("pages") else "")
            + (t("cli.batch.updates", count=h["updates"]) if h.get("updates") else "")
        )
        if message := store.handoff_user_message(h):
            out.append(t("cli.hand.userMessage", message=message))
        if "target" in h:
            out.append(t("cli.batch.requirement", target=target_text(h, lang)))
        if h.get("alwaysSkills"):
            out.append(t("cli.batch.alwaysLine", list=always_text(t, h["alwaysSkills"])))
        stages = [e for e in h.get("stages") or [] if isinstance(e, dict)]
        if not stages and h.get("claimedAt"):
            out.append(
                t("cli.batch.claimedAt", at=h["claimedAt"])
                + (t("cli.batch.doneAt", at=h["doneAt"]) if h.get("doneAt") else "")
            )
        two = store.two_stage(h)
        for e in stages:
            if e.get("stage") == "accept":
                out.append(t("cli.batch.acceptLine", count=e.get("count", 0), at=e.get("at")))
                continue
            # 单段流程不叫「初改」，就叫处理
            name = (
                label(t, STAGE_KEY.get(e.get("stage"), ""), e.get("stage"))
                if two or e.get("stage") != "draft"
                else t("cli.batch.stageName.single")
            )
            line = t("cli.batch.stage", stage=name, by=e.get("by") or "") + t(
                "cli.batch.stageClaim", at=e.get("claimedAt") or "—"
            )
            line += t("cli.batch.stageDone", at=e["doneAt"]) if e.get("doneAt") else t("cli.batch.stageLive")
            if two and e.get("stage") == "draft" and "draftedIds" in e and e.get("doneAt"):
                line += t("cli.batch.stageDrafted", count=len(e["draftedIds"]))
            if e.get("stage") == "review" and e.get("doneAt"):
                line += t(
                    "cli.batch.stageReviewed",
                    ok=e.get("approved", 0),
                    revised=e.get("revised", 0),
                    returned=e.get("returned", 0),
                    resolved=e.get("resolved", 0),
                )
            out.append(line)
            if e.get("verification"):
                import report_check

                detail = report_check.verification_text(e["verification"], lang)
                if detail:
                    out.append(detail)
            if e.get("summary") and e["summary"] != h.get("summary"):
                out.append(t("cli.batch.stageSummary", stage=name, summary=e["summary"]))
        if h.get("reviewMessage"):
            out.append(t("cli.batch.reviewNote", message=h["reviewMessage"]))
        for nid in h.get("videoWithdrawals") or {}:
            out.append(t("viewer.batch.videoWithdrawn", id=nid))
        unhandled = (h.get("videoStageRecovery") or {}).get("unhandledIds")
        if unhandled:
            out.append(t("viewer.batch.videoRecoveryUnprocessed", ids=sep.join(unhandled)))
        if "resolvedCount" in h:
            pages = sep.join(map(str, h.get("resolvedPages") or []))
            note = t("cli.batch.live") if h.get("live") else t("cli.batch.estimated") if h.get("estimated") else ""
            out.append(
                t("cli.batch.resolved", count=h["resolvedCount"])
                + (t("cli.batch.resolvedPages", pages=pages) if pages else "")
                + (t("cli.batch.leftOpen", count=h["leftOpen"]) if h.get("leftOpen") else "")
                + note
            )
        if h.get("summary"):
            out.append(t("cli.batch.summary", summary=h["summary"]))
        if h.get("draftedCount"):
            out.append(
                t(
                    "cli.batch.drafted",
                    count=h["draftedCount"],
                    list=sep.join(t("cli.batch.draftedItem", id=x) for x in h.get("draftedIds") or []),
                )
            )
        vs = h.get("videoStats")
        if isinstance(vs, dict):
            out.append(
                t(
                    "cli.batch.videoStats",
                    pending=vs.get("pendingReviewCount", 0),
                    reply=vs.get("needsReplyCount", 0),
                    replied=vs.get("repliedCount", 0),
                    relocate=vs.get("needsRelocateCount", 0),
                    missing=vs.get("missingEvidenceCount", 0),
                    failed=vs.get("failedCount", 0),
                    unsubmitted=vs.get("unsubmittedCount", 0),
                )
            )
            if vs.get("approvedCount") or vs.get("returnedCount"):
                out.append(
                    t(
                        "cli.batch.videoDecisions",
                        approved=vs.get("approvedCount", 0),
                        returned=vs.get("returnedCount", 0),
                    )
                )
        for vrec in h.get("videoReceipts") or []:
            if not isinstance(vrec, dict):
                continue
            if isinstance(vrec.get("failure"), dict):
                out.append(
                    t(
                        "cli.batch.videoReceiptFailure",
                        receiptId=vrec.get("receiptId") or "",
                        reason=vrec["failure"].get("reason") or "",
                    )
                )
            elif vrec.get("versionId"):
                out.append(
                    t(
                        "cli.batch.videoReceiptVersion",
                        receiptId=vrec.get("receiptId") or "",
                        version=vrec["versionId"],
                        count=len(vrec.get("items") or []),
                    )
                )
        for nid in h.get("resolvedIds") or []:
            n = by_id.get(nid)
            if not n:
                out.append(t("cli.batch.deleted", id=nid))
                continue
            body = str(n.get("text", "")).replace("\n", " ")
            line = t(
                "cli.batch.noteLine",
                id=nid,
                page=n.get("page"),
                target=_en_target(cli_catalog(lang), n.get("target")),
                body=body[:60] + ("…" if len(body) > 60 else ""),
            )
            if n.get("status") != "resolved":
                line += t("cli.batch.reopened")
            elif n.get("resolution"):
                line += t("cli.batch.resolution", text=n["resolution"])
            if n.get("trail"):
                line += t("cli.batch.trail", text=trail_text(n, lang=lang))
            out.append(line)
    if not hist:
        out.append(t("cli.batch.empty"))
    return "\n".join(out) + "\n"


def side_texts(sources: dict[str, Path | None] | None) -> dict[str, dict[int, str]]:
    """两侧逐页纯文本：报告取各页 section 的文字，讲稿取各页 Markdown（去掉字段名与加粗符号）。读不到就返回空。"""
    out: dict[str, dict[int, str]] = {"报告": {}, "讲稿": {}}
    if not sources:
        return out
    try:  # 报告与讲稿分开容错：一侧读不了，另一侧照样给出对应句
        if sources.get("report") and not video_review.is_mp4(sources["report"]):
            import docx_review
            import pptx_report

            if docx_review.is_word_like(sources["report"]):
                out["报告"] = docx_review.page_texts(sources["report"])
            elif pptx_report.is_pptx(sources["report"]):
                out["报告"] = pptx_report.slide_texts(sources["report"])
            else:
                for sct in find_pages(sources["report"].read_text(encoding="utf-8")):
                    out["报告"][sct["n"]] = strip_tags(
                        re.sub(r"<(script|style)\b.*?</\1\s*>", " ", sct["html"], flags=re.S | re.I)
                    )
    except (OSError, ValueError, BuildError):
        out["报告"] = {}
    try:
        if sources.get("script"):
            md = sources["script"].read_text(encoding="utf-8")
            heads = page_heads(md)  # 中英页头都认，与界面语言无关
            for k, h in enumerate(heads):
                body = md[h.end() : heads[k + 1].start() if k + 1 < len(heads) else len(md)]
                # 只删认得出来的字段名：认不出的按正文显示（与对照页一致），不然对应句提示会对不上
                body = FIELD_LABEL.sub(lambda m: "\n" if field_name(m.group(1)) else m.group(0), body).replace("**", "")
                out["讲稿"][int(h.group(1))] = h.group(2) + "\n" + body
    except (OSError, ValueError, BuildError):
        pass
    return out


def mark_tag(n: dict[str, Any], no: int | None, lang: str | None = None) -> str:
    """报告上的标注：点写坐标，框写左上角坐标与宽高（都是相对页面的百分比）。
    中文标注格式与导出 Markdown 共用 export_format 里的唯一定义；英文走界面词典。"""
    if lang == "en":
        t = cli_text(lang)
        out = ""
        if n.get("pin"):
            out += t("cli.show.pin", no=no, x=n["pin"]["x"], y=n["pin"]["y"])
        rg = store.region_of(n)
        if rg:
            out += t("cli.show.region", no=no, **{k: rg.get(k) for k in ("x", "y", "w", "h")})
        return out
    out = ""  # 0.3 留下的批注可能点和框都有：两个都列出
    if n.get("pin"):
        out += ef.PIN_ZH.format(no=no, x=n["pin"]["x"], y=n["pin"]["y"])
    rg = store.region_of(n)
    if rg:
        out += ef.REGION_ZH.format(no=no, **{k: rg.get(k) for k in ("x", "y", "w", "h")})
    return out


def _match_word(t, lang: str | None, kind: object) -> str:
    """对应句匹配词：英文沿用界面词典；中文走 show 词典（导出文法里是同一对值）。"""
    if lang == "en":
        return t("viewer.pairSame" if kind == "exact" else "viewer.pairSimilar")
    return t("cli.show.pairSame" if kind == "exact" else "cli.show.pairSimilar")


def pair_lines(n: dict[str, Any], texts: dict[str, dict[int, str]], lang: str | None = None) -> list[str]:
    """另一侧也要改的提示：用户勾选了「同时改」的直接列出；没勾选、但另一侧同一页有相同或相近句子的，作为提醒列出。"""
    t = cli_text(lang)
    cat = cli_catalog(lang)
    pr = n.get("pair") if isinstance(n.get("pair"), dict) else None
    if pr:
        return [
            "  "
            + t(
                "cli.show.pairRequired",
                side=_en_target(cat, pr.get("side")),
                match=_match_word(t, lang, pr.get("match")),
                text=pr.get("text", ""),
            )
        ]
    side = n.get("target")
    if n.get("status") == "resolved" or side not in ("报告", "讲稿"):
        return []
    ed = n.get("edit") if isinstance(n.get("edit"), dict) else None
    probe = (ed or {}).get("from") or n.get("quote")
    other = "讲稿" if side == "报告" else "报告"
    hay = texts.get(other, {}).get(int(n.get("page", 0) or 0), "")
    got = match.counterpart(probe, hay) if probe else None
    if not got:
        return []
    return [
        "  "
        + t(
            "cli.show.pairSuggested",
            side=_en_target(cat, other),
            page=n.get("page"),
            match=_match_word(t, lang, got[0]),
            text=got[1],
        )
    ]


def _en_target(cat: dict, value: object) -> str:
    key = {"报告": "viewer.target.report", "讲稿": "viewer.target.script", "报告和讲稿": "viewer.target.both"}.get(
        str(value or "")
    )
    if key:
        return i18n.translate(cat, key)
    if value:
        return str(value)
    return i18n.translate(cat, "viewer.target.unset")


def _mark_hint(t, lang: str | None) -> str:
    """标注说明句：中文与导出 Markdown 共用 export_format 的定义；英文走界面词典。"""
    return t("cli.show.markHint") if lang == "en" else ef.HEAD_NOTE


def _style_chip(t, lang: str | None, scope: str) -> str:
    """风格优化标签：范围标签英文取界面词典，中文与导出共用 export_format 的定义；
    中文版式（无空格的「·风格优化·」）是 show 自己的，英文沿用界面词典的样式行。"""
    if lang == "en":
        return t("cli.show.markSep") + t("viewer.styleChip", scope=t("viewer.style." + scope))
    return t("cli.show.markSep") + t("cli.show.styleChip", scope=ef.STYLE_LABEL_ZH.get(scope, "整页"))


def _always_head(t, lang: str | None, always: list[dict[str, str]], scope_label: Callable[[str], str]) -> str:
    """常驻技能行：中英各取自己那条消息与范围标签（英文那套只服务于英文输出，换成中文那条会改英文措辞）；
    中文的 cli.hand.alwaysHead 与英文的 cli.skills.agentAlways 在中文下逐字相同，仍各走各的写法。"""
    if lang == "en":
        return t(
            "cli.skills.agentAlways",
            list=t("cli.skills.listSep").join(
                t("viewer.always.scopeItem", name=a["name"], scope=scope_label(a["scope"])) for a in always
            ),
        )
    return t("cli.hand.alwaysHead", list=always_text(t, always))


def pptx_lines(n: dict[str, Any], manifest: dict[str, Any], t: Any) -> list[str]:
    """批注的 PPT 幻灯片定位（show / wait 的阅读输出）：版本、幻灯片与元素身份、文本选区或
    归一化坐标、只读限制，以及定位是否对着当前版本的源文件。"""
    a = n.get("pptx")
    if not isinstance(a, dict):
        return []
    if not store.usable_pptx_anchor(a):
        return [t("cli.show.pptx.unsupported", version=a.get("v"), supported=pptx_reader.ANCHOR_VERSION)]
    sep = t("cli.show.pptx.listSep")
    # 每项一行、各是词典里的一整句（不拿片段拼）
    out = [t("cli.show.pptx.head", v=a["v"], kind=t(f"cli.show.pptx.kind.{a['kind']}"), slide=a["slide"])]
    elements = a.get("elements") or []
    if elements:
        items = [
            t(
                "cli.show.pptx.element",
                name=e.get("name") or e.get("key") or "",
                kind=t(f"viewer.pptx.kind.{e['kind']}"),
                id=e.get("id") or "",
            )
            for e in elements
        ]
        out.append(t("cli.show.pptx.elements", count=len(items), list=sep.join(items)))
        limited = [e for e in elements if e.get("ro")]
        if limited:
            ro_items = [
                t(
                    "cli.show.pptx.roItem",
                    name=e.get("name") or e.get("key") or "",
                    ro=sep.join(t(f"viewer.pptx.ro.{x}") for x in e["ro"]),
                )
                for e in limited
            ]
            out.append(t("cli.show.pptx.ro", list=sep.join(ro_items)))
    text = a.get("text") if isinstance(a.get("text"), dict) else None
    if text is not None:
        if text.get("start") is not None and text.get("end") is not None:
            out.append(
                t(
                    "cli.show.pptx.text",
                    para=text.get("para", 0) + 1,
                    start=text["start"],
                    end=text["end"],
                    quote=text.get("quote", ""),
                )
            )
        else:
            out.append(t("cli.show.pptx.textPara", para=text.get("para", 0) + 1, quote=text.get("quote", "")))
    if isinstance(a.get("point"), dict):
        out.append(
            t("cli.show.pptx.point", x=round(a["point"].get("x", 0) * 100), y=round(a["point"].get("y", 0) * 100))
        )
    if isinstance(a.get("region"), dict):
        rg = a["region"]
        out.append(
            t(
                "cli.show.pptx.region",
                x=round(rg.get("x", 0) * 100),
                y=round(rg.get("y", 0) * 100),
                w=round(rg.get("w", 0) * 100),
                h=round(rg.get("h", 0) * 100),
            )
        )
    out.append(t(f"cli.show.pptx.via.{a.get('via')}"))
    current = (manifest.get("pptx") or {}).get("fingerprint") if isinstance(manifest.get("pptx"), dict) else None
    if n.get("orphan"):
        out.append(t("cli.show.pptx.orphan"))
    elif a.get("changed"):
        out.append(t("cli.show.pptx.changed"))
    elif current and a.get("fp") != current:
        out.append(t("cli.show.pptx.outdated"))
    return out


def _format_vr_target(tgt: dict[str, Any], ver: str, t: Any) -> str | None:
    kind = tgt.get("kind")
    if kind == "frame" and isinstance(tgt.get("frame"), int):
        return t("cli.show.videoReview.targetFrame", version=ver, frame=tgt["frame"])
    if kind == "range" and isinstance(tgt.get("startFrame"), int) and isinstance(tgt.get("endFrame"), int):
        return t("cli.show.videoReview.targetRange", version=ver, start=tgt["startFrame"], end=tgt["endFrame"])
    if kind == "cut" and isinstance(tgt.get("frame"), int):
        if isinstance(tgt.get("contextStart"), int) and isinstance(tgt.get("contextEnd"), int):
            return t(
                "cli.show.videoReview.targetCutContext",
                version=ver,
                frame=tgt["frame"],
                start=tgt["contextStart"],
                end=tgt["contextEnd"],
            )
        return t("cli.show.videoReview.targetCut", version=ver, frame=tgt["frame"])
    return None


def _format_vr_history_entry(entry: dict[str, Any], t: Any) -> str:
    ver = str(entry.get("versionId") or "—")
    if entry.get("source") == "relocate" or entry.get("action") == "relocate":
        tgt = entry.get("target") if isinstance(entry.get("target"), dict) else None
        loc = _format_vr_target(tgt, ver, t) if tgt else ver
        detail = entry.get("reason") or entry.get("summary") or loc or ver
        return t(
            "cli.show.videoReview.historyEntry", version=ver, state=t("cli.batch.trail.action.relocated"), detail=detail
        )
    state = video_review.display_state(entry) or "pending_review"
    state_label = label(t, f"cli.show.videoReview.state.{state}", state)
    tgt = entry.get("target") if isinstance(entry.get("target"), dict) else None
    parts = [
        _format_vr_target(tgt, str(tgt.get("versionId") or ver), t) if tgt else None,
        entry.get("returnReason"),
        entry.get("reply"),
        entry.get("summary"),
        entry.get("question"),
        entry.get("relocateReason"),
        entry.get("failure"),
    ]
    detail = " · ".join(str(p) for p in parts if p)
    return t("cli.show.videoReview.historyEntry", version=ver, state=state_label, detail=detail or "—")


def _video_review_lines(vr: dict[str, Any], t: Any) -> list[str]:
    out: list[str] = []
    state = video_review.display_state(vr)
    state_label = label(t, f"cli.show.videoReview.state.{state}", state)
    if vr.get("versionId"):
        out.append(t("cli.show.videoReview.statusVersion", state=state_label, version=vr["versionId"]))
    else:
        out.append(t("cli.show.videoReview.status", state=state_label))
    if vr.get("decision"):
        dec = str(vr["decision"])
        dec_label = label(t, f"cli.show.videoReview.decision.{dec}", dec)
        who = t("cli.batch.trail.whoPage") if vr.get("decidedBy") in (None, "", "page") else str(vr.get("decidedBy"))
        batch = vr.get("decisionBatch") or vr.get("batch") or "—"
        out.append(t("cli.show.videoReview.decisionLine", decision=dec_label, by=who, batch=batch))
    if vr.get("summary"):
        out.append(t("cli.show.videoReview.summary", summary=vr["summary"]))
    tgt = vr.get("target") if isinstance(vr.get("target"), dict) else None
    if tgt:
        ver = str(tgt.get("versionId") or vr.get("versionId") or "")
        line = _format_vr_target(tgt, ver, t)
        if line:
            out.append(line)
    if vr.get("question"):
        out.append(t("cli.show.videoReview.question", question=vr["question"]))
    if vr.get("reply"):
        out.append(t("cli.show.videoReview.reply", reply=vr["reply"]))
    if vr.get("relocateReason"):
        out.append(t("cli.show.videoReview.relocateReason", reason=vr["relocateReason"]))
    if vr.get("relocatedReason"):
        out.append(t("cli.show.videoReview.relocatedReason", reason=vr["relocatedReason"]))
    rf = vr.get("relocatedFrom") if isinstance(vr.get("relocatedFrom"), dict) else None
    if rf:
        rf_state = str(rf.get("state") or "")
        rf_parts = [label(t, f"cli.show.videoReview.state.{rf_state}", rf_state)] if rf_state else []
        rf_tgt = rf.get("target") if isinstance(rf.get("target"), dict) else None
        rf_ver = str((rf_tgt.get("versionId") if rf_tgt else None) or rf.get("versionId") or "")
        if rf_tgt:
            rf_line = _format_vr_target(rf_tgt, rf_ver, t)
            if rf_line:
                rf_parts.append(rf_line)
        elif rf_ver:
            rf_parts.append(rf_ver)
        if rf.get("relocateReason"):
            rf_parts.append(str(rf["relocateReason"]))
        detail = " · ".join(p for p in rf_parts if p)
        if detail:
            out.append(t("cli.show.videoReview.relocatedFrom", detail=detail))
    if vr.get("failure"):
        out.append(t("cli.show.videoReview.failure", reason=vr["failure"]))
    if vr.get("returnReason"):
        out.append(t("cli.show.videoReview.returnReason", reason=vr["returnReason"]))
    hist = [h for h in (vr.get("history") or []) if isinstance(h, dict)]
    if len(hist) > 1 or vr.get("decision") or vr.get("relocatedFrom"):
        out.append(t("cli.show.videoReview.historyCount", count=len(hist)))
        for entry in hist:
            out.append(_format_vr_history_entry(entry, t))
    return out


def video_lines(n: dict[str, Any], manifest: dict[str, Any], t: Any) -> list[str]:
    """批注的视频定位与回执状态（show / wait 的阅读输出）：原成片定位、新版证据与人工复核线索。"""
    a = n.get("video")
    out: list[str] = []
    if isinstance(a, dict):
        if a.get("v") != 1:
            out.append(t("cli.show.video.unsupported", version=a.get("v"), supported=1))
        else:
            out.append(
                t(
                    "cli.show.video.head",
                    version=a.get("versionId"),
                    width=a.get("videoWidth"),
                    height=a.get("videoHeight"),
                    fps=a.get("fps"),
                    num=(a.get("timebase") or {}).get("num"),
                    den=(a.get("timebase") or {}).get("den"),
                )
            )
            if isinstance(a.get("frame"), int):
                out.append(t("cli.show.video.frame", frame=a["frame"]))
            else:
                out.append(t("cli.show.video.range", start=a.get("startFrame"), end=a.get("endFrame")))
            mark = a.get("mark") if isinstance(a.get("mark"), dict) else None
            if mark:
                if mark.get("kind") == "point":
                    out.append(
                        t("cli.show.video.point", x=round(mark.get("x", 0) * 100), y=round(mark.get("y", 0) * 100))
                    )
                else:
                    out.append(
                        t(
                            "cli.show.video.region",
                            x=round(mark.get("x", 0) * 100),
                            y=round(mark.get("y", 0) * 100),
                            w=round(mark.get("width", 0) * 100),
                            h=round(mark.get("height", 0) * 100),
                        )
                    )
            current = (
                (manifest.get("video") or {}).get("currentVersionId")
                if isinstance(manifest.get("video"), dict)
                else None
            )
            if current and a.get("versionId") != current:
                out.append(t("cli.show.video.outdated", current=current))
    if isinstance(n.get("videoReview"), dict):
        out.extend(_video_review_lines(n["videoReview"], t))
    return out


def docx_lines(n: dict[str, Any], manifest: dict[str, Any], t: Any) -> list[str]:
    """批注的 DOCX 段落定位（show / wait 的阅读输出）：段落、偏移、定位来源，以及定位是否对着当前版本。"""
    a = n.get("docx")
    if not isinstance(a, dict):
        return []
    if not docx_review.usable_anchor(a):
        return [t("cli.show.docx.unsupported", version=a.get("v"), supported=docx_review.ANCHOR_VERSION)]
    para = a["para"]
    # 每项一行、各是词典里的一整句（不拿片段拼）
    out = [t("cli.show.docx.paraId" if para.get("id") else "cli.show.docx.para", n=para["n"], id=para.get("id") or "")]
    end_para = a.get("endPara") if isinstance(a.get("endPara"), dict) else None
    if a.get("start") is not None and a.get("end") is not None:
        out.append(
            t("cli.show.docx.charsAcross", start=a["start"], end=a["end"], n=end_para.get("n"))
            if end_para
            else t("cli.show.docx.chars", start=a["start"], end=a["end"])
        )
    elif a.get("start"):
        out.append(t("cli.show.docx.charsFrom", start=a["start"]))
    if a.get("run") is not None:
        out.append(t("cli.show.docx.run", run=a["run"]))
    out.append(t(f"cli.show.docx.via.{a.get('via')}"))
    current = (manifest.get("docx") or {}).get("fingerprint") if isinstance(manifest.get("docx"), dict) else None
    if n.get("orphan"):
        out.append(t("cli.show.docx.orphan"))
    elif a.get("changed"):
        out.append(t("cli.show.docx.changed"))
    elif current and a.get("fp") != current:
        out.append(t("cli.show.docx.outdated"))
    return out


def _video_source_lines(video: dict[str, Any], t: Any) -> list[str]:
    source = video_source.agent_brief(video)
    if source:
        entry = source.get("entry") or {}
        guidance = t(
            "cli.hand.videoSource",
            engine=source.get("engine"),
            entry=t("cli.hand.videoSourceEntry", kind=entry.get("kind"), id=entry.get("id")),
            root=source.get("root"),
            version=source.get("versionId"),
        )
    else:
        guidance = t("cli.show.video.linkFirst")
    lines = [guidance]
    cuts = [
        cut
        for cut in video.get("versions") or []
        if isinstance(cut, dict) and isinstance(cut.get("versionId"), str) and cut["versionId"]
    ]
    if cuts:
        labels = [
            t("cli.show.video.cutPath", version=cut["versionId"], path=cut["path"])
            if cut.get("path")
            else cut["versionId"]
            for cut in cuts
        ]
        lines.append(
            t(
                "cli.show.video.versions",
                current=video.get("currentVersionId") or cuts[-1]["versionId"],
                count=len(cuts),
                list=t("cli.hand.itemSep").join(labels),
            )
        )
    return lines


def to_markdown(
    doc: dict[str, Any],
    manifest: dict[str, Any],
    *,
    include_resolved: bool,
    page: int | None,
    sources: dict[str, Path | None] | None = None,
    handoff: dict[str, Any] | None = None,
    only: set[str] | None = None,
    editing_ids: set[str] | None = None,
    always: list[dict[str, str]] | None = None,
    locale: str | None = None,
) -> str:
    """阅读输出（show 与 wait 退出时共用）：中英一条词典驱动的渲染路径，标点与括号也按语言取词典。
    批注原文、引用原文和 id 不翻译；JSON 导出仍走原始对象。
    中文标注格式、标注说明句与风格标签和导出 Markdown 共用 export_format 里的唯一定义。"""
    lang = locale if locale in i18n.SUPPORTED else i18n.DEFAULT_LOCALE
    t = cli_text(lang)
    cat = cli_catalog(lang)
    # 常驻技能范围：存储值 → 界面显示的消息 key（存储值本身不随语言改写）
    scope_keys = {
        "all": "viewer.always.scope.all",
        "报告": "viewer.always.scope.report",
        "讲稿": "viewer.always.scope.script",
        "style": "viewer.always.scope.style",
    }

    def scope_label(scope: str) -> str:
        return t(scope_keys[scope])

    texts = side_texts(sources)
    all_notes = doc["notes"]
    marks = mark_numbers(all_notes)
    titles = {p["n"]: p.get("title", "") for p in manifest.get("pages", [])}
    keys = {p["n"]: p.get("key", "") for p in manifest.get("pages", [])}
    notes = [
        n
        for n in all_notes
        if (include_resolved or n.get("status") != "resolved")
        and (page is None or n.get("page") == page)
        and (only is None or n.get("id") in only)
    ]
    notes.sort(key=lambda n: (int(n.get("page", 0) or 0), str(n.get("at", ""))))
    n_open = sum(n.get("status", "open") == "open" for n in all_notes)
    n_draft = sum(n.get("status") == "drafted" for n in all_notes)
    counts = [t("cli.show.open", count=n_open)]
    if n_draft:
        counts.append(t("cli.show.drafted", count=n_draft))
    counts.append(t("cli.show.resolved", count=len(all_notes) - n_open - n_draft))
    head = [
        "# " + t("cli.show.heading", title=str(manifest.get("title") or t("cli.show.defaultTitle"))),
        t("cli.show.count", count=len(all_notes))
        + t("cli.show.countTail", list=t("cli.show.countSep").join(counts))
        + t("cli.show.listingAll" if include_resolved else "cli.show.listing", count=len(notes))
        + (t("cli.show.rev", rev=doc["rev"]) if doc.get("rev") is not None else ""),
    ]
    video = manifest.get("video")
    if isinstance(video, dict):
        head.extend(_video_source_lines(video, t))
        lf = video.get("lastFailure")
        if isinstance(lf, dict) and lf.get("reason"):
            head.append(t("cli.show.video.lastFailure", batch=lf.get("batch") or "—", reason=lf["reason"]))
    else:
        head.append(_mark_hint(t, lang))
        parts = []
        for kind, path in (sources or {}).items():
            if not path:
                continue
            label = t("cli.show.source.report" if kind == "report" else "cli.show.source.script")
            parts.append(f"{label} = {path}")
        if parts:
            head.append(t("cli.show.sources", list=t("cli.show.sourceSep").join(parts)))
    if always:
        head.append(_always_head(t, lang, always, scope_label))
    head += handoff_lines(handoff, lang, video=ledger.report_format(manifest)[0] == "video")
    out = ["\n".join(head)]
    last = None
    for n in notes:
        if n["page"] != last:
            last = n["page"]
            page_title = titles.get(last) or n.get("title", "")
            suffix = t("cli.show.keySuffix", pageKey=keys[last]) if keys.get(last) else ""
            out.append(f"\n## {t('cli.show.pageWord', page=last)}{t('cli.show.pageSep')}{page_title}{suffix}")
        state = ""
        if n.get("status") == "resolved":
            state = t("cli.show.bracket", text=t("cli.status.resolved"))
        elif n.get("status") == "drafted":
            state = t("cli.show.bracket", text=t("cli.status.drafted"))
        tag = _en_target(cat, n.get("target")) + mark_tag(n, marks.get(n.get("id")), lang)
        ed = n.get("edit") if isinstance(n.get("edit"), dict) else None
        if ed and ed.get("op") == "delete":
            body = t("cli.show.deleteText", text=ed.get("from", ""))
        elif ed and ed.get("op") == "replace":
            body = t("cli.show.replaceText", before=ed.get("from", ""), after=ed.get("to", ""))
        else:
            body = str(n.get("text", ""))
        if ed:
            tag += t("cli.show.markSep") + t(
                "cli.show.deleteTag" if ed.get("op") == "delete" else "cli.show.replaceTag"
            )
        st = n.get("style") if isinstance(n.get("style"), dict) else None
        if st:
            scope = st.get("scope") if st.get("scope") in ef.STYLE_LABEL_ZH else "page"
            tag += _style_chip(t, lang, scope)
        line = f"- `{n['id']}` {state}" + t("cli.show.bracket", text=tag) + body.replace("\n", "\n  ")
        if n.get("quote") and not ed:
            origin = t("cli.show.quoteFrom", target=_en_target(cat, n.get("quoteFrom"))) if n.get("quoteFrom") else ""
            line += f"\n  > {t('cli.show.quote')}{origin}{t('cli.show.quoteColon')}{n['quote']}"
        # 处理说明与痕迹保持原文：Agent 要能看出上一批改了什么、谁改的
        if n.get("status") in ("resolved", "drafted") and n.get("resolution"):
            line += (
                "\n  " + t("cli.show.draftResolution", text=n["resolution"])
                if n.get("status") == "drafted"
                else t("cli.batch.resolution", text=n["resolution"])
            )
        if n.get("trail"):
            line += t("cli.batch.trail", text=trail_text(n, lang=lang))
        if n.get("orphan"):
            # 只有可读的段落/幻灯片定位会在下方说明孤立原因；未知版本仍需保留页面警告。
            if not docx_review.usable_anchor(n.get("docx")) and not store.usable_pptx_anchor(n.get("pptx")):
                line += "\n  " + t("cli.show.orphan", pageKey=n.get("key"))
        elif n.get("key") and keys.get(n.get("page")) and n["key"] != keys[n["page"]]:
            line += "\n  " + t("cli.show.keyMismatch", pageKey=n["key"], page=n["page"], current=keys[n["page"]])
        if n.get("anchor"):
            line += "\n  " + t("cli.show.anchor", text=n["anchor"])
        for extra in docx_lines(n, manifest, t):
            line += "\n  " + extra
        for extra in pptx_lines(n, manifest, t):
            line += "\n  " + extra
        for extra in video_lines(n, manifest, t):
            line += "\n  " + extra
        active_always = (always or []) if n.get("status") != "resolved" else []
        sources_by_name = {}
        for a in store.always_for(n, active_always):
            sources_by_name.setdefault(a["name"], t("cli.skills.standingSource", scope=scope_label(a["scope"])))
        skills = store.skills_for(n, active_always)
        if skills:
            shown = t("cli.skills.listSep").join(
                t("cli.skills.agentItem", name=name, source=sources_by_name.get(name, t("cli.skills.ownSource")))
                for name, _ in skills
            )
            line += "\n  " + t("cli.skills.agentSkills", list=shown)
        if n.get("status") == "open" and (editing_ids is None or n["id"] in editing_ids):
            quote = (ed or {}).get("from") or n.get("quote")
            side = n.get("quoteFrom") or n.get("target")
            page_text = texts.get(side, {}).get(n["page"])
            if quote and page_text is not None and match.unique_span(page_text, quote) is None:
                line += "\n  " + t("cli.show.quoteUncertain")
        for extra in pair_lines(n, texts, lang):
            line += "\n" + extra
        out.append(line)
    if not notes:
        out.append("\n" + t("cli.show.emptyList"))
    return "\n".join(out) + "\n"


# 交换用的 Markdown（页面「复制全部 / 下载 Markdown」与 notes.py export 的同一种文法）：
# <!-- annotation-everything export v1 lang=zh-CN -->
# ## 第 7 页｜标题            或  ## Page 7 | Title
# 1. 【报告·标点 1（x 12.3%，y 45.6%）】意见……   或  1. [Report · Pin 1 (x 12.3%, y 45.6%)] 意见……
#    > 引用（报告）：……          或  > Quote (Report): ……
# 第一行的标记声明格式版本与内容语言，解析按它选文法，与导入界面的语言无关；
# 没有标记的按旧中文格式读（0.3 以来的导出就是这样）。文法实现见 export_format.py。
def parse_legacy_markdown(text: str) -> list[dict[str, Any]]:
    """旧中文格式（也等于新的中文文法）。保留这个名字：既有脚本和测试都在用。"""
    return ef.parse_zh(text)


def read_import(
    path: Path, *, lang: str = i18n.DEFAULT_LOCALE
) -> tuple[list[dict[str, Any]], list[dict[str, str]] | None, str | None]:
    """返回 (批注, 常驻技能, 来源审阅标识)。常驻技能只有导出里带了才不是 None（本地文件模式设的常驻技能随之带过来）；
    来源审阅标识取自页面导出的 JSON（reviewId），用来防止导进别的审阅。"""
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        data = json.loads(text)
        if isinstance(data, dict):
            al = data.get("alwaysSkills")
            rid = data.get("reviewId")
            return (
                data.get("notes", []),
                (al if isinstance(al, list) else None),
                rid if isinstance(rid, str) and ledger.RID.fullmatch(rid) else None,
            )
        return data, None, None
    try:
        items, always = ef.parse_markdown(text)
    except ef.FormatError as e:
        if lang == "en":
            t = cli_text(lang)
            reason = t("cli.notes.format." + e.code, **e.params)
            raise SystemExit(t("cli.notes.import.badFormat", path=path, reason=reason)) from e
        raise SystemExit(f"{path} 里没找到批注：{e}") from e
    return items, always, None


def main(argv: list[str] | None = None) -> int:
    fsutil.configure_stdio()
    inherited = os.environ.pop("_AE_NOTES_UPDATE_LOCK_FD", None)
    if __name__ == "__main__" and _inherited_update_lock(inherited):
        return _main_locked(argv)
    with contextlib.ExitStack() as stack:
        try:
            fd = stack.enter_context(ledger.update_lock())
        except OSError:
            print(cli_text(i18n.DEFAULT_LOCALE)("cli.notes.updateLockUnavailable"), file=sys.stderr)
            return _main_locked(argv)
        if __name__ == "__main__" and os.name != "nt":
            # Windows 首期不允许在服务/等待者持锁期间原地替换目录；且 Windows os.execve 会异步派生子进程并立即退出父进程。
            # 锁可能在导入旧代码后才拿到。POSIX 下持锁重新执行入口，保证载入的是切换后的整套代码。
            args = list(sys.argv[1:] if argv is None else argv)
            try:
                os.set_inheritable(fd, True)
                env = {**os.environ, "_AE_NOTES_UPDATE_LOCK_FD": str(fd)}
                os.execve(
                    sys.executable, [sys.executable, *_interpreter_options(), str(Path(__file__).resolve()), *args], env
                )
            except OSError:
                print(cli_text(i18n.DEFAULT_LOCALE)("cli.notes.updateRestart"), file=sys.stderr)
                return 2
        return _main_locked(argv)


def _main_locked(argv: list[str] | None = None) -> int:
    # 先看显式语言，让 --help 和参数错误也使用该语言；只输出 JSON 的 claim 保留原有行为。
    argv = sys.argv[1:] if argv is None else argv
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--locale")
    pre.add_argument("--lang")
    requested, _ = pre.parse_known_args(argv)
    try:
        help_lang = i18n.cli_locale(requested.locale or requested.lang)
    except i18n.LocaleError:
        help_lang = i18n.normalize_locale(os.environ.get("AE_LOCALE")) or i18n.DEFAULT_LOCALE
    t = cli_text(help_lang)
    ap = argparse.ArgumentParser(prog="notes.py", description=t("cli.notes.description"))
    ap.add_argument("--locale", help=t("cli.notes.localeHelp"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help=t("cli.notes.help.command.show"))
    s.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    s.add_argument("--all", action="store_true", help=t("cli.notes.help.includeResolved"))
    s.add_argument("--page", type=int)
    s.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    s.add_argument("--batch", type=int, help=t("cli.notes.help.show.batch"))
    r = sub.add_parser("resolve", help=t("cli.notes.help.command.resolve"))
    r.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    r.add_argument("ids", nargs="+")
    r.add_argument("--note", default="", help=t("cli.notes.help.resolve.note"))
    r.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    r.add_argument("--seq", type=int, help=t("cli.notes.help.resolve.seq"))
    o = sub.add_parser("reopen", help=t("cli.notes.help.command.reopen"))
    o.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    o.add_argument("ids", nargs="+")
    i = sub.add_parser("import", help=t("cli.notes.help.command.import"))
    i.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    i.add_argument("file", type=Path)
    i.add_argument("--force", action="store_true", help=t("cli.notes.help.import.force"))
    e = sub.add_parser("export", help=t("cli.notes.help.command.export"))
    e.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    e.add_argument("--lang", help=t("cli.notes.help.export.lang"))
    e.add_argument("--format", choices=("md", "json"), default="md", help=t("cli.notes.help.export.format"))
    e.add_argument("--all", action="store_true", help=t("cli.notes.help.export.all"))
    e.add_argument("--page", type=int, help=t("cli.notes.help.export.page"))
    e.add_argument("--out", type=Path, help=t("cli.notes.help.export.out"))
    w = sub.add_parser("wait", help=t("cli.notes.help.command.wait"))
    w.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    w.add_argument("--timeout", type=float, default=0, help=t("cli.notes.help.wait.timeout"))
    w.add_argument("--interval", type=float, default=1.0, help=t("cli.notes.help.wait.interval"))
    w.add_argument("--no-claim", action="store_true", help=t("cli.notes.help.wait.no_claim"))
    w.add_argument("--by", default=default_agent(), help=t("cli.notes.help.wait.by"))
    w.add_argument("--stage", choices=("any", "draft", "review"), default="any", help=t("cli.notes.help.wait.stage"))
    w.add_argument("--events", choices=("analysis",), default=None, help=t("cli.notes.help.wait.events"))
    ew = sub.add_parser("ensure-wait", help=t("cli.notes.help.command.ensureWait"))  # 监听者总是接收全部阶段
    ew.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    ew.add_argument("--timeout", type=float, default=0, help=t("cli.notes.help.wait.timeout"))
    ew.add_argument("--interval", type=float, default=1.0, help=t("cli.notes.help.wait.interval"))
    ew.add_argument("--by", default=default_agent(), help=t("cli.notes.help.wait.by"))
    cf = sub.add_parser("confirm", help=t("cli.notes.help.command.confirm"))
    cf.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    cf.add_argument("--seq", type=int, help=t("cli.notes.help.confirm.seq"))
    cf.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    sk = sub.add_parser("skills", help=t("cli.notes.help.command.skills"))
    sk.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    sk.add_argument(
        "--set", nargs="*", metavar=t("cli.notes.help.skillDescription"), help=t("cli.notes.help.skills.set")
    )
    sk.add_argument(
        "--add", nargs="*", metavar=t("cli.notes.help.skillDescription"), help=t("cli.notes.help.skills.add")
    )
    sk.add_argument(
        "--remove", nargs="*", metavar=t("cli.notes.help.skillName"), help=t("cli.notes.help.skills.remove")
    )
    sk.add_argument("--clear", action="store_true", help=t("cli.notes.help.skills.clear"))
    sk.add_argument(
        "--always", nargs="*", metavar=t("cli.notes.help.skillScope"), help=t("cli.notes.help.skills.always")
    )
    sk.add_argument(
        "--always-add", nargs="*", metavar=t("cli.notes.help.skillScope"), help=t("cli.notes.help.skills.always_add")
    )
    sk.add_argument(
        "--always-remove",
        nargs="*",
        metavar=t("cli.notes.help.skillName"),
        help=t("cli.notes.help.skills.always_remove"),
    )
    sk.add_argument("--always-clear", action="store_true", help=t("cli.notes.help.skills.always_clear"))
    cl = sub.add_parser("claim", help=t("cli.notes.help.command.claim"))
    cl.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    cl.add_argument("--by", default=default_agent())
    cl.add_argument("--stage", choices=("any", "draft", "review"), default="any")
    claim_target = cl.add_mutually_exclusive_group()
    claim_target.add_argument("--seq", type=int, help=t("cli.notes.help.claim.seq"))
    claim_target.add_argument("--round", type=int, help=t("cli.notes.help.claim.round"))
    cl.add_argument("--events", choices=("analysis",), default=None, help=t("cli.notes.help.claim.events"))
    an = sub.add_parser("analysis", help=t("cli.notes.help.command.analysis"))
    an.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    an.add_argument("--analysis", help=t("cli.notes.help.analysis.analysis"))
    an.add_argument("--round", type=int, help=t("cli.notes.help.analysis.round"))
    an.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    aw = sub.add_parser("analysis-writeback", help=t("cli.notes.help.command.analysisWriteback"))
    aw.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    aw.add_argument("--analysis", help=t("cli.notes.help.analysis.analysis"))
    aw.add_argument("--round", type=int, required=True, help=t("cli.notes.help.writeback.round"))
    aw.add_argument("--base-rev", type=int, required=True, help=t("cli.notes.help.writeback.baseRev"))
    aw.add_argument("--proposals", required=True, help=t("cli.analysis.resolution.help.writebackPayload"))
    aw.add_argument("--note", default="", help=t("cli.notes.help.writeback.note"))
    aw.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    ac = sub.add_parser("analysis-check", help=t("cli.analysis.protect.help.check"))
    ac.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    ac.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    ar = sub.add_parser("analysis-redecide", help=t("cli.analysis.protect.help.redecide"))
    ar.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    ar.add_argument("--analysis", required=True, help=t("cli.notes.help.analysis.analysis"))
    ar.add_argument("--node", required=True, help=t("cli.analysis.protect.help.node"))
    ar.add_argument("--option", required=True, help=t("cli.analysis.protect.help.option"))
    ar.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    anote = sub.add_parser("analysis-note", help=t("cli.analysis.protect.help.note"))
    anote.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    anote.add_argument("--analysis", required=True, help=t("cli.notes.help.analysis.analysis"))
    anote.add_argument("--note-id", required=True, help=t("cli.life.noteId"))
    anote.add_argument(
        "--action", required=True, choices=("update", "keep", "delete"), help=t("cli.analysis.protect.help.action")
    )
    anote.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    history = sub.add_parser("analysis-history", help=t("cli.analysis.history.help.history"))
    history.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    history.add_argument("--analysis", required=True, help=t("cli.notes.help.analysis.analysis"))
    history.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    line = sub.add_parser("analysis-line", help=t("cli.analysis.history.help.line"))
    line.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    line.add_argument("--analysis", required=True, help=t("cli.notes.help.analysis.analysis"))
    line.add_argument(
        "--action",
        required=True,
        choices=("seal", "fork", "switch", "close", "reopen"),
        help=t("cli.analysis.history.help.action"),
    )
    line.add_argument("--checkpoint", help=t("cli.analysis.history.help.checkpoint"))
    line.add_argument("--line", help=t("cli.analysis.history.help.targetLine"))
    line.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    refute = sub.add_parser("analysis-refute", help=t("cli.analysis.resolution.help.refute"))
    refute.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    refute.add_argument("--analysis", required=True, help=t("cli.notes.help.analysis.analysis"))
    refute.add_argument("--assumption", required=True, help=t("cli.analysis.resolution.help.assumption"))
    refute.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    sg = sub.add_parser("suggest-analysis", help=t("cli.life.suggestHelp"))
    sg.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    sg.add_argument("id", help=t("cli.life.noteId"))
    sg.add_argument("--reason", default="", help=t("cli.life.suggestReason"))
    sg.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    dn = sub.add_parser("done", help=t("cli.notes.help.command.done"))
    dn.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    dn.add_argument("--full-check-evidence", type=Path, help=t("cli.notes.help.done.evidence"))
    dn.add_argument("--summary", default="", help=t("cli.notes.help.done.summary"))
    dn.add_argument("--seq", type=int, help=t("cli.notes.help.done.seq"))
    dn.add_argument("--by", default=default_agent())
    g = dn.add_mutually_exclusive_group()
    g.add_argument("--draft", action="store_true", help=t("cli.notes.help.done.draft"))
    g.add_argument("--final", action="store_true", help=t("cli.notes.help.done.final"))
    dn.add_argument("--accept-rest", action="store_true", help=t("cli.notes.help.done.accept_rest"))
    rv = sub.add_parser("review", help=t("cli.notes.help.command.review"))
    rv.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    rv.add_argument("ids", nargs="+")
    vg = rv.add_mutually_exclusive_group(required=True)
    vg.add_argument("--ok", action="store_const", const="ok", dest="verdict")
    vg.add_argument("--revise", action="store_const", const="revise", dest="verdict")
    vg.add_argument("--return", action="store_const", const="return", dest="verdict")
    rv.add_argument("--note", default="", help=t("cli.notes.help.review.note"))
    rv.add_argument("--by", default=default_agent())
    rv.add_argument("--seq", type=int, help=t("cli.notes.help.review.seq"))
    df = sub.add_parser("diff", help=t("cli.notes.help.command.diff"))
    df.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    df.add_argument("--batch", type=int, help=t("cli.notes.help.diff.batch"))
    df.add_argument("--to", choices=("draft", "current"), default="draft", help=t("cli.notes.help.diff.to"))
    df.add_argument("--page", type=int, help=t("cli.notes.help.diff.page"))
    bt = sub.add_parser("batches", help=t("cli.notes.help.command.batches"))
    bt.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    bt.add_argument("--last", type=int, help=t("cli.notes.help.batches.last"))
    bt.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    vr = sub.add_parser("video-receipt", help=t("cli.notes.help.command.videoReceipt"))
    vr.add_argument("dir", type=str, help=t("cli.notes.help.reviewDir"))
    vr.add_argument("--seq", type=int, help=t("cli.notes.help.videoReceipt.seq"))
    vr.add_argument("--review-id", help=t("cli.notes.help.videoReceipt.reviewId"))
    vr.add_argument("--receipt", help=t("cli.notes.help.videoReceipt.receipt"))
    vr.add_argument("--movie", type=Path, help=t("cli.notes.help.videoReceipt.movie"))
    vr.add_argument("--receipt-id", help=t("cli.notes.help.videoReceipt.receiptId"))
    vr.add_argument("--render-error", help=t("cli.notes.help.videoReceipt.renderError"))
    vr.add_argument("--summary", default="", help=t("cli.notes.help.videoReceipt.summary"))
    vr.add_argument("--no-finish", action="store_true", help=t("cli.notes.help.videoReceipt.noFinish"))
    vr.add_argument("--by", default=default_agent(), help=t("cli.notes.help.resolve.by"))
    vr.add_argument("--json", action="store_true", help=t("cli.notes.help.rawJson"))
    for name, parser in sub.choices.items():
        if name in (
            "wait",
            "ensure-wait",
            "confirm",
            "claim",
            "resolve",
            "reopen",
            "review",
            "done",
            "video-receipt",
            "analysis-writeback",
            "suggest-analysis",
            "analysis-redecide",
            "analysis-note",
            "analysis-line",
            "analysis-refute",
        ):
            parser.add_argument("--harness", help=t("cli.notes.help.receiver.harness"))
            parser.add_argument("--session", help=t("cli.notes.help.receiver.session"))
        parser.add_argument("--locale", default=argparse.SUPPRESS, help=t("cli.notes.localeHelp"))
    a = ap.parse_args(argv)
    if a.cmd == "claim" and a.round is not None and a.events != "analysis":
        ap.error(t("cli.notes.help.claim.roundRequiresEvents"))
    ledger.set_locale(help_lang)
    try:
        receipt_extra = Path(a.receipt) if getattr(a, "receipt", None) not in (None, "-") else None
        for extra in (getattr(a, "file", None), getattr(a, "out", None), getattr(a, "movie", None), receipt_extra):
            if extra is not None and fsutil.is_unc_or_device_path(extra, allow_local_extended=True):
                raise ledger.LedgerError(f"Unsupported UNC or device path: {extra}")
        d = vault_reviews.resolve_dir(a.dir)
        with contextlib.ExitStack() as access:
            root = access.enter_context(vault_reviews.operation(d))
            return _run_notes(a, d.resolve(), t, root, access)
    except vault.VaultError as exc:
        print(f"{exc.code}: {t(f'vault.err.{exc.code}')}", file=sys.stderr)
        return 2
    except (ledger.LedgerError, OSError) as e:
        print(t("cli.notes.error", reason=e), file=sys.stderr)
        return 2


def _run_notes(a, d: Path, t, root: Path | None, access: contextlib.ExitStack) -> int:
    # 打错目录时不要悄悄新建一个空审阅目录
    if not d.is_dir() or not any((d / f).exists() for f in ("review.json", "index.html", store.NOTES_FILE)):
        print(t("cli.notes.notReview", path=d), file=sys.stderr)
        return 2

    # review.json 只读一次：语言选择、登记与 wait 的绑定校验共用这份（#91 起各入口「读一次、多方复用」）
    manifest = load_manifest(d)

    # 提交、处理记录与批注的输出按当前语言写：--locale 优先于 AE_LOCALE，再优先于审阅里保存的选择。
    # 只输出 JSON 的 claim 不在此列：环境语言非法时仍可供旧消费者接收。
    lang = i18n.DEFAULT_LOCALE
    if a.cmd in LOCALIZED_CMDS:
        try:
            explicit = a.locale or (a.lang if a.cmd == "export" else None)
            lang = cli_locale(explicit, d, manifest)
        except i18n.LocaleError as exc:
            print(t("cli.notes.invalidLocale", name=exc.params.get("locale", "")), file=sys.stderr)
            return 2
    t = cli_text(lang)
    ledger.set_locale(lang)
    rid = manifest.get("reviewId")
    private_wait = root is not None and a.cmd in ("wait", "ensure-wait")
    if root is not None:
        if private_wait and (not isinstance(rid, str) or not ledger.RID.fullmatch(rid)):
            raise vault.VaultError("wait-registration-failed")
        entry = ledger.get(rid, root=root) if rid else None
        if entry is None or (private_wait and entry["dir"] != str(d)):
            vault_reviews.require_materials(d, manifest)
    warn = ledger.try_register(rid, d, root=root)
    # 上锁只会停止台账中的审阅。未登记的副本不能留下无法按台账找到的等待进程。
    if private_wait and (warn or (ledger.get(rid, root=root) or {}).get("dir") != str(d)):
        raise vault.VaultError("wait-registration-failed")
    if warn:
        print(t("cli.notes.warning", reason=warn), file=sys.stderr)

    def authorize():
        wakeup.assert_claim_owner(d, getattr(a, "harness", None), getattr(a, "session", None), manifest=manifest)

    def authorize_new_work():
        review_stop.assert_accepts_work(d, manifest=manifest)
        authorize()

    if a.cmd in ("resolve", "reopen", "review", "done", "video-receipt"):
        try:
            authorize()
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2

    if a.cmd == "show":
        doc = store.load(d)
        manifest = load_manifest(d)
        only = batch_note_ids(d, doc["notes"], a.batch) if a.batch else None
        if a.json:
            notes = [
                n
                for n in doc["notes"]
                if (a.all or a.batch or n.get("status") != "resolved")
                and (a.page is None or n.get("page") == a.page)
                and (only is None or n.get("id") in only)
            ]
            payload: dict[str, Any] = {
                **doc,
                "notes": notes,
                "handoff": store.handoff_state(
                    d, batch=a.batch, notes=notes if a.batch else doc["notes"], manifest=manifest
                ),
                "alwaysSkills": store.always_skills(d),
            }
            if isinstance(manifest.get("video"), dict):
                payload["video"] = video_review.public_manifest(manifest, locale=lang)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            _refuse_newer_format(manifest)
            try:
                sources = resolve_sources(d, manifest, locale=lang) if manifest else None
            except BuildError as e:
                print(t("cli.notes.warning", reason=e), file=sys.stderr)
                sources = None
            # wait 已按接收的批次筛选；show 可混列待接收和处理中的意见，只给后者加改稿提示。
            editing_ids = set()
            try:
                batches = store.handoff_load(d)
            except ValueError as error:
                batches = error  # 交给 handoff_state 按原有约定降级
            else:
                for item in batches["items"]:
                    if item.get("status") in ("claimed", "reviewing"):
                        editing_ids.update(item.get("openIds") or [])
            print(
                to_markdown(
                    doc,
                    manifest,
                    include_resolved=a.all or bool(a.batch),
                    page=a.page,
                    sources=sources,
                    handoff=store.handoff_state(d, full=False, handoff=batches, notes=doc["notes"], manifest=manifest),
                    editing_ids=editing_ids,
                    only=only,
                    always=store.always_skills(d),
                    locale=lang,
                ),
                end="",
            )
        return 0
    if a.cmd in ("resolve", "reopen"):
        status = "resolved" if a.cmd == "resolve" else "open"
        bad = 0
        for nid in a.ids:
            try:
                _doc, n = store.set_status(
                    d,
                    nid,
                    status,
                    resolution=getattr(a, "note", ""),
                    by=getattr(a, "by", default_agent()),
                    seq=getattr(a, "seq", None),
                    authorize=authorize,
                )
                print(
                    t(
                        "cli.hand.markResult",
                        id=nid,
                        status=label(t, NOTE_STATUS_KEY.get(n.get("status"), ""), n.get("status")),
                    )
                )
            except store.NotFound as e:
                print(
                    t("cli.hand.noteMissing", id=nid)
                    if str(e).strip(chr(39)) == nid
                    else t("cli.hand.noteNoBatch", id=nid, why=e),
                    file=sys.stderr,
                )
                bad += 1
            except store.NoteError as e:
                print(t("cli.hand.noteFailed", id=nid, why=handoff_error_text(e, lang)), file=sys.stderr)
                bad += 1
            except (OSError, ValueError, KeyError) as error:
                print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
                return 2
        return 1 if bad else 0
    if a.cmd == "import":
        try:
            items, always, src_rid = read_import(a.file, lang=lang)
        except (OSError, UnicodeError, ValueError, SystemExit) as exc:
            print(t("cli.notes.error", reason=exc), file=sys.stderr)
            return 2
        mine = load_manifest(d).get("reviewId")
        if src_rid and mine and src_rid != mine and not a.force:
            other = ""
            try:
                e = vault_reviews.get(src_rid)
                other = t("cli.notes.import.otherLocation", path=e["dir"]) if e else ""
            except (ledger.LedgerError, OSError):
                pass
            print(t("cli.notes.import.wrongReview", source=src_rid, path=d, target=mine, other=other), file=sys.stderr)
            return 2
        try:
            _doc, added, skipped, updated = store.import_notes(d, items, by="cli-import")
        except store.NoteError as error:
            print(t("cli.notes.error", reason=handoff_error_text(error, lang)), file=sys.stderr)
            return 2
        print(t("cli.notes.import.complete", added=added, updated=updated, skipped=skipped, path=d / store.NOTES_FILE))
        if always is not None:
            try:
                new = store.clean_always(always)
            except store.NoteError as e:
                print(t("cli.notes.import.badSkills", reason=e), file=sys.stderr)
                return 0
            cur = store.always_skills(d)
            sep = "、" if lang == "zh-CN" else ", "
            names = sep.join(
                f"{x['name']}（{store.ALWAYS_ZH[x['scope']]}）"
                if lang == "zh-CN"
                else f"{x['name']} ({label(t, ALWAYS_SCOPE_KEY.get(x['scope'], ''), x['scope'])})"
                for x in new
            )
            if not cur or cur == new:
                store.always_save(d, new)
                print(t("cli.notes.import.skillsSaved", list=names or t("cli.skills.alwaysNone")))
            else:
                print(t("cli.notes.import.skillsConflict", list=names), file=sys.stderr)
        return 0
    if a.cmd == "export":
        doc = store.load(d)
        manifest = load_manifest(d)
        try:
            lang = cli_locale(a.lang, d)
        except i18n.LocaleError as exc:
            print(t("cli.notes.invalidLocale", name=exc.params.get("locale", "")), file=sys.stderr)
            return 2
        all_notes = doc["notes"]
        picked = [
            n
            for n in all_notes
            if (a.all or n.get("status") != "resolved") and (a.page is None or n.get("page") == a.page)
        ]
        pages = {p["n"]: p.get("title", "") for p in manifest.get("pages", [])}
        always = store.always_skills(d)
        if a.format == "json":
            body = (
                json.dumps(
                    ef.json_export(
                        review_id=manifest.get("reviewId", ""),
                        name=manifest.get("name", ""),
                        namespace=manifest.get("namespace", ""),
                        notes=picked,
                        always=always,
                        lang=lang,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
        else:
            titles = dict(pages)
            for n in picked:  # 页面标题取不到时退回批注自己记的标题
                titles.setdefault(int(n.get("page", 0) or 0), str(n.get("title", "")))
            # 标题与页面 exportText() 取同一个值：页面用 <title>，即 manifest 的 title
            body = ef.render(
                all_notes,
                title=manifest.get("title") or manifest.get("name") or "对照页",
                page_titles=titles,
                always=always,
                lang=lang,
                include_resolved=a.all,
                page=a.page,
            )
        if a.out:
            try:
                a.out.parent.mkdir(parents=True, exist_ok=True)
                write_private(a.out, body)  # 原子写入、权限 0600：导出内容就是整份批注
            except OSError as e:
                print(t("cli.notes.export.writeFailed", path=a.out, reason=e), file=sys.stderr)
                return 2
            print(t("cli.notes.export.complete", count=len(picked), lang=lang, format=a.format, path=a.out))
        else:
            sys.stdout.write(body)
        return 0
    if a.cmd == "ensure-wait":
        with listener.ensure(d, a.harness, a.session) as result:
            if result["state"] == "restoring":  # this process holds the listener lock and becomes the listener
                print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
                return wait(
                    d,
                    a.timeout,
                    a.interval,
                    claim=True,
                    by=a.by,
                    stage="any",
                    lang=lang,
                    harness=a.harness,  # the caller's own identity; wait re-checks it against the binding
                    session=a.session,
                    manifest=manifest,
                    events="analysis",
                    listener_binding_id=result["bindingId"],
                    admitted=access.close if root is not None else None,
                )
        print(json.dumps(result, ensure_ascii=False))
        return listener.EXIT_CODES.get(result["state"], 6)
    if a.cmd == "wait":
        return wait(
            d,
            a.timeout,
            a.interval,
            claim=not a.no_claim,
            by=a.by,
            stage=a.stage,
            lang=lang,
            harness=a.harness,
            session=a.session,
            manifest=manifest,
            events=a.events,
            admitted=access.close if root is not None else None,
        )
    if a.cmd == "confirm":
        if not a.json:
            _refuse_newer_format(load_manifest(d))
        try:
            outcome = wakeup.confirm_receipt(d, a.harness, a.session, seq=a.seq)
        except ValueError as error:
            text = str(error)
            if text.startswith("review-stopped"):
                print(t("cli.hand.reviewStopped"), file=sys.stderr)
                return 4
            if text.startswith("nothing-to-confirm"):
                print(t("cli.hand.confirmNone"), file=sys.stderr)
                return 3
            if text.startswith("ambiguous-batches"):
                print(t("cli.hand.confirmAmbiguous"), file=sys.stderr)
                return 5
            if text in ("invalid-session-receipt", "invalid-session-receipts", "receipt-other-binding"):
                print(t("cli.hand.confirmMismatch"), file=sys.stderr)
                return 2
            print(t("cli.hand.confirmRefused", reason=text), file=sys.stderr)
            return 2
        except OSError as error:
            print(t("cli.hand.confirmRefused", reason=error), file=sys.stderr)
            return 2
        item = outcome["item"]
        if outcome.get("event") == "analysis":
            if a.json:
                print(
                    json.dumps(
                        {
                            "confirmed": True,
                            "already": outcome["already"],
                            "replayed": False,
                            "event": "analysis",
                            "analysis": item["analysis"],
                            "seq": item["seq"],
                            "status": item["status"],
                            "stage": "analysis",
                            "receipt": "confirmed",
                        },
                        ensure_ascii=False,
                    )
                )
                return 0
            ctx = analysis_store.round_context(d, item["analysis"], item["seq"])
            print(analysis_context_text(ctx, lang=lang), end="")
            return 0
        if a.json:
            print(
                json.dumps(
                    {
                        "confirmed": True,
                        "already": outcome["already"],
                        "replayed": False,
                        "seq": item["seq"],
                        "status": item["status"],
                        "stage": item["stage"],
                        "receipt": "confirmed",
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        brief_manifest, sources = _claimed_context(d, item, lang)
        if (
            "wordSubmission" not in item
            and item["stage"] == "draft"
            and not (d / SNAP_DIR / f"batch-{int(item['seq'])}" / "base").exists()
        ):
            snapshot(d, item, "base")
        emit_claimed_work(d, item, claim=True, lang=lang, manifest=brief_manifest, sources=sources)
        return 0
    if a.cmd == "analysis":
        try:
            ctx = analysis_context_of(d, analysis=a.analysis, round_no=a.round)
        except store.NotFound as e:
            print(t("cli.analysis.noRound", reason=str(e).strip("'") if str(e).strip("'") else "—"), file=sys.stderr)
            return 1
        if a.json:
            print(json.dumps(ctx, ensure_ascii=False, indent=2))
        else:
            print(analysis_context_text(ctx, lang=lang), end="")
        return 0
    if a.cmd == "analysis-check":
        context = analysis_store.full_check_context(d)
        if a.json:
            print(json.dumps(context, ensure_ascii=False, indent=2))
        else:
            print(analysis_check_text(context, d, lang))
        return 0
    if a.cmd in ("analysis-history", "analysis-line"):
        try:
            if a.cmd == "analysis-history":
                state = analysis_store.load(d, a.analysis)
            else:
                operations = {
                    "seal": analysis_store.seal_checkpoint,
                    "fork": analysis_store.fork_line,
                    "switch": analysis_store.switch_line,
                    "close": analysis_store.close_analysis,
                    "reopen": analysis_store.reopen_analysis,
                }
                args = [a.checkpoint] if a.action in ("seal", "fork") else [a.line] if a.action == "switch" else []
                submits = a.action in ("fork", "reopen")
                state = operations[a.action](
                    d, a.analysis, *args, by=a.by, authorize=authorize_new_work if submits else authorize
                )
                if submits:
                    notify_analysis(d, state)
        except store.NotFound:
            print(t("cli.analysis.protect.missing"), file=sys.stderr)
            return 1
        except store.NoteError as error:
            print(handoff_error_text(error, lang), file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        if a.cmd == "analysis-line":
            print(json.dumps({"ok": True, "analysis": state}, ensure_ascii=False))
        elif a.json:
            print(json.dumps(state, ensure_ascii=False, indent=2))
        else:
            print(analysis_history_text(state, lang))
        return 0
    if a.cmd in ("analysis-redecide", "analysis-note", "analysis-refute"):
        try:
            if a.cmd == "analysis-refute":
                state = analysis_store.refute_assumption(
                    d, a.analysis, a.assumption, by=a.by, authorize=authorize_new_work
                )
            elif a.cmd == "analysis-redecide":
                state = analysis_store.redecide(d, a.analysis, a.node, a.option, by=a.by, authorize=authorize_new_work)
            else:
                operation = {
                    "update": analysis_store.request_update,
                    "keep": analysis_store.keep_note,
                    "delete": analysis_store.delete_note,
                }[a.action]
                operation(
                    d,
                    a.analysis,
                    a.note_id,
                    by=a.by,
                    authorize=authorize_new_work if a.action == "update" else authorize,
                )
                state = analysis_store.load(d, a.analysis)
            if a.cmd in ("analysis-redecide", "analysis-refute") or a.action == "update":
                notify_analysis(d, state)
        except store.NotFound:
            print(t("cli.analysis.protect.missing"), file=sys.stderr)
            return 1
        except store.NoteError as error:
            print(handoff_error_text(error, lang), file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        print(json.dumps({"ok": True, "analysis": state}, ensure_ascii=False))
        return 0
    if a.cmd == "suggest-analysis":
        try:
            note = analysis_store.suggest(d, a.id, reason=a.reason, by=a.by, authorize=authorize)
        except store.NotFound:
            print(t("cli.life.noteMissing"), file=sys.stderr)
            return 1
        except store.NoteError as error:
            print(handoff_error_text(error, lang), file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        print(json.dumps({"ok": True, "note": note}, ensure_ascii=False))
        return 0
    if a.cmd == "analysis-writeback":
        try:
            authorize()
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        raw = sys.stdin.read() if a.proposals == "-" else Path(a.proposals).read_text(encoding="utf-8")
        try:
            proposals = json.loads(raw or "[]")
        except ValueError as e:
            print(t("cli.analysis.badProposals", reason=e), file=sys.stderr)
            return 2
        aid = a.analysis
        if aid is None:
            try:
                aid, _state = analysis_store.find_by_round(d, a.round)
            except store.NotFound:
                print(t("cli.analysis.noRound", reason=f"round#{a.round}"), file=sys.stderr)
                return 1
        try:
            payload = proposals if isinstance(proposals, dict) else {"proposals": proposals}
            result = analysis_store.writeback(
                d,
                aid,
                a.round,
                a.base_rev,
                payload.get("proposals", []),
                note=a.note,
                by=a.by,
                assumptions=payload.get("assumptions"),
                facts=payload.get("facts"),
                updates=payload.get("updates"),
                dead_ends=payload.get("deadEnds"),
                authorize=authorize,
                authorize_refresh=lambda: review_stop.assert_accepts_work(d, manifest=manifest),
            )
        except store.NotFound:
            print(t("cli.analysis.noRound", reason=f"round#{a.round}"), file=sys.stderr)
            return 1
        except store.NoteError as e:
            if isinstance(e, store.HandoffError) and e.code == "base-rev-mismatch":
                notify_analysis(d, analysis_store.load(d, aid))
            print(handoff_error_text(e, lang), file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        nxt = result.get("nextRound")
        print(json.dumps({"ok": True, "round": a.round, "nextRound": nxt, "analysis": aid}, ensure_ascii=False))
        print(
            t("cli.analysis.writebackNoNext" if nxt is None else "cli.analysis.writebackDone", round=nxt),
            file=sys.stderr,
        )
        return 0
    if a.cmd == "skills":

        def parse(items: list[str] | None) -> list[dict[str, str]]:
            out = []
            for it in items or []:
                name, _, desc = it.partition("=")
                name = store.clean_skill_names(name)
                if name:
                    out.append({"name": name[0], "desc": desc.strip()})
            return out

        # 常驻技能范围：存储值 → 界面消息 key；scope_of 收中英文所有字面量，
        # scope_prompt 只放当前语言那份，报错时列给用户看的不能混语言
        always_label_key = {
            "all": "viewer.always.scope.all",
            "报告": "viewer.always.scope.report",
            "讲稿": "viewer.always.scope.script",
            "style": "viewer.always.scope.style",
        }
        scope_of = {
            "all": "all",
            "全部": "all",
            "全部批注": "all",
            "报告": "报告",
            "report": "报告",
            "讲稿": "讲稿",
            "script": "讲稿",
            "style": "style",
            "风格优化": "style",
        }
        scope_prompt = {
            "zh-CN": {"all": "all", "报告": "报告", "讲稿": "讲稿", "style": "style"},
            "en": {"all": "all", "报告": "report", "讲稿": "script", "style": "style"},
        }
        try:
            lang = cli_locale(a.locale, d)
        except i18n.LocaleError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        t = cli_text(lang)

        def scope_label(scope: str) -> str:
            return t(always_label_key[scope])

        def scope_item(name: str, scope: str) -> str:
            return t("viewer.always.scopeItem", name=name, scope=scope_label(scope))

        def parse_always(items: list[str] | None) -> list[dict[str, str]]:
            out = []
            for it in items or []:
                name, _, sc = it.partition("=")
                token = sc.strip().lower()
                if token and token not in scope_of:
                    choices = t("viewer.always.listSep").join(
                        scope_item(scope_prompt[lang][scope], scope) for scope in scope_prompt[lang]
                    )
                    raise ValueError(t("cli.skills.badScope", scope=sc.strip(), choices=choices))
                out.append({"name": name, "scope": scope_of[token or "全部"]})
            return out

        try:  # 先把参数全部解析、校验完，再写盘：出错时什么都不改
            set_al, add_al = (parse_always(a.always) if a.always is not None else None), parse_always(a.always_add)
            store.clean_always((set_al or []) + add_al)
        except store.AlwaysLimitError as e:
            print(f"错误：{t('viewer.always.tooMany', limit=e.limit, count=e.count)}", file=sys.stderr)
            return 2
        except (ValueError, store.NoteError) as e:
            print(f"错误：{e}", file=sys.stderr)
            return 2
        catalog_change = bool(a.clear or a.set is not None or a.add or a.remove)
        always_change = bool(set_al is not None or add_al or a.always_remove or a.always_clear)
        if catalog_change:
            try:
                cat = store.skills_update(
                    d,
                    set_to=parse(a.set) if a.set is not None else None,
                    add=parse(a.add),
                    remove=a.remove,
                    clear=a.clear,
                    always_set=set_al,
                    always_add=add_al,
                    always_remove=a.always_remove,
                    always_clear=a.always_clear,
                )
            except store.AlwaysLimitError as e:
                print(f"错误：{t('viewer.always.tooMany', limit=e.limit, count=e.count)}", file=sys.stderr)
                return 2
            except (OSError, store.NoteError) as e:
                print(f"错误：{e}", file=sys.stderr)
                return 2
        else:
            cat = store.skills_catalog(d)
        if always_change and not catalog_change:
            try:
                store.always_update(d, set_to=set_al, add=add_al, remove=a.always_remove, clear=a.always_clear)
            except store.AlwaysLimitError as e:
                print(f"错误：{t('viewer.always.tooMany', limit=e.limit, count=e.count)}", file=sys.stderr)
                return 2
            except store.NoteError as e:
                print(f"错误：{e}", file=sys.stderr)
                return 2
        sep = t("cli.skills.listSep")
        used = sorted({x for n in store.load(d)["notes"] for x in (n.get("skills") or [])})
        print(
            t(
                "cli.skills.catalog",
                list=sep.join(
                    t("cli.skills.item", name=c["name"], desc=c["desc"]) if c["desc"] else c["name"] for c in cat
                )
                or t("cli.skills.catalogEmpty"),
            )
        )
        if used:
            print(t("cli.skills.used", list=sep.join(used)))
        alw = store.always_skills(d)
        print(
            t(
                "cli.skills.always",
                list=sep.join(scope_item(x["name"], x["scope"]) for x in alw) or t("cli.skills.alwaysNone"),
            )
        )
        return 0
    if a.cmd == "claim":
        try:
            if a.events == "analysis":
                event, item = claim_next(
                    d, by=a.by, stage=a.stage, seq=a.seq, round_no=a.round, include_analysis=True, authorize=authorize
                )
                if item is None:
                    print(json.dumps({"claimed": False}, ensure_ascii=False))
                    return 3
                if event == "analysis":
                    ctx = analysis_store.round_context(d, item["analysis"], item["seq"])
                    print(
                        json.dumps(
                            {
                                "claimed": True,
                                "event": "analysis",
                                "focus": ctx["focus"],
                                "round": item["seq"],
                                **{k: v for k, v in item.items() if k != "proposals"},
                                "items": ctx["items"],
                                "answers": ctx["answers"],
                            },
                            ensure_ascii=False,
                        )
                    )
                    return 0
                if item["stage"] == "draft":
                    snapshot(d, item, "base")
                print(
                    json.dumps(
                        {"claimed": True, "event": "handoff", **handoff_claim_payload(d, item)},
                        ensure_ascii=False,
                    )
                )
                return 0
            _event, item = claim_next(d, by=a.by, stage=a.stage, seq=a.seq, authorize=authorize)
        except store.HandoffError as error:
            if error.code == "queue-order":
                print(json.dumps({"claimed": False, "reason": "earlier-item"}, ensure_ascii=False))
                print(t("cli.hand.error.queueOrder"), file=sys.stderr)
                return 3
            print(t("cli.hand.doneRefused", why=handoff_error_text(error, lang)), file=sys.stderr)
            return 2
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        if item is None:
            print(json.dumps({"claimed": False}, ensure_ascii=False))
            return 3
        if item["stage"] == "draft":
            snapshot(d, item, "base")
        print(json.dumps({"claimed": True, **handoff_claim_payload(d, item)}, ensure_ascii=False))
        return 0
    if a.cmd == "done":
        try:
            item = store.handoff_done(
                d,
                seq=a.seq,
                summary=a.summary,
                by=a.by,
                mode="draft" if a.draft else "final" if a.final else None,
                accept_rest=a.accept_rest,
                full_check_evidence=report_freshness.load_json(a.full_check_evidence.read_bytes())
                if a.full_check_evidence
                else None,
                authorize=authorize,
            )
        except store.NotFound:
            print(t("cli.hand.doneMissing"), file=sys.stderr)
            return 1
        except store.NoteError as e:
            print(t("cli.hand.doneRefused", why=handoff_error_text(e, lang)), file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        if ledger.report_format(manifest)[0] == "video":
            print(t("cli.hand.videoDone", seq=item["seq"]))
            return 0
        if item.get("stages") and item["stages"][-1].get("verification"):
            import report_check

            detail = report_check.verification_text(item["stages"][-1]["verification"], lang)
            if detail:
                print(detail)
        if item["status"] in ("drafted", "review"):
            snapshot(d, item, "draft")
            print(
                t("cli.hand.doneDrafted", seq=item["seq"], count=item.get("draftedCount", 0))
                + (t("cli.hand.doneStop") if item["status"] == "drafted" else t("cli.hand.doneReview", dir=d))
            )
            return 0
        print(
            t(
                "cli.hand.doneFinal",
                seq=item["seq"],
                count=item.get("resolvedCount", 0),
                left=t("cli.hand.doneLeft", count=item["leftOpen"]) if item.get("leftOpen") else "",
            )
        )
        if not item.get("resolvedCount"):
            print(t("cli.hand.doneNone"), file=sys.stderr)
        return 0
    if a.cmd == "review":
        bad = 0
        for nid in a.ids:
            try:
                _doc, n = store.review(d, nid, a.verdict, note=a.note, by=a.by, seq=a.seq, authorize=authorize)
                print(
                    t(
                        "cli.hand.reviewResult",
                        id=nid,
                        action=label(
                            t, ACTION_KEY[{"ok": "approved", "revise": "revised", "return": "returned"}[a.verdict]]
                        ),
                        status=label(t, NOTE_STATUS_KEY.get(n.get("status"), ""), n.get("status")),
                    )
                )
            except store.NotFound:
                print(t("cli.hand.noteMissing", id=nid), file=sys.stderr)
                bad += 1
            except store.NoteError as e:
                print(t("cli.hand.noteFailed", id=nid, why=handoff_error_text(e, lang)), file=sys.stderr)
                bad += 1
            except (OSError, ValueError, KeyError) as error:
                print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
                return 2
        return 1 if bad else 0
    if a.cmd == "diff":
        return diff_cmd(d, a.batch, a.to, a.page, lang=lang)
    if a.cmd == "batches":
        state = store.handoff_state(d)
        if state.get("error"):
            print(f"错误：{state['error']}", file=sys.stderr)
            return 1
        if a.json:
            print(json.dumps(state, ensure_ascii=False, indent=2))
        else:
            print(batches_text(state, store.load(d)["notes"], limit=a.last, lang=lang), end="")
        return 0
    if a.cmd == "video-receipt":
        receipt_obj = None
        if a.receipt is not None:
            try:
                raw_text = sys.stdin.read() if a.receipt == "-" else Path(a.receipt).read_text(encoding="utf-8")
                receipt_obj = json.loads(raw_text)
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                print(t("cli.videoReceipt.badInput", reason=exc), file=sys.stderr)
                return 2
        try:
            result = store.video_receipt(
                d,
                seq=a.seq,
                review_id=a.review_id,
                receipt_id=a.receipt_id,
                movie=a.movie,
                render_error=a.render_error,
                receipt=receipt_obj,
                summary=a.summary,
                finish=not a.no_finish,
                by=a.by,
                authorize=authorize,
            )
        except store.NotFound as e:
            print(t("cli.hand.doneRefused", why=e), file=sys.stderr)
            return 1
        except store.NoteError as e:
            print(t("cli.hand.doneRefused", why=handoff_error_text(e, lang)), file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
        if a.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif result.get("replayed"):
            print(t("cli.videoReceipt.replay", seq=result["seq"], receiptId=result["receiptId"]))
        elif result.get("failure"):
            print(
                t(
                    "cli.videoReceipt.failureRecorded",
                    seq=result["seq"],
                    reason=result["failure"].get("reason") or "",
                    receiptId=result["receiptId"],
                    version=result["currentVersionId"],
                )
            )
        else:
            print(
                t(
                    "cli.videoReceipt.ok",
                    seq=result["seq"],
                    status=label(t, STATUS_KEY.get(result.get("status"), ""), result.get("status")),
                    version=(result.get("version") or {}).get("versionId") or result["currentVersionId"],
                    count=len(result.get("notes") or []),
                )
            )
        if not a.json and result["missingEvidenceIds"]:
            print(t("cli.videoReceipt.missingEvidence", ids=t("cli.hand.itemSep").join(result["missingEvidenceIds"])))
        return 0
    return 2


def batch_note_ids(d: Path, notes: list[dict[str, Any]], seq: int) -> set[str]:
    """第 N 批涉及的批注：提交时未处理的，加上这批初改或处理过的。"""
    try:
        item = next((i for i in store.handoff_load(d)["items"] if int(i.get("seq", 0)) == seq), {})
    except (OSError, ValueError):
        item = {}
    ids = set(item.get("openIds") or [])
    for n in notes:
        if seq in (n.get("draftBatch"), n.get("resolvedBatch")) or any(
            isinstance(e, dict) and e.get("batch") == seq for e in n.get("trail") or []
        ):
            ids.add(n.get("id"))
    return ids


# ---------- 源文件快照：初改接收时存一份（base），初改收尾时再存一份（draft），复核者据此只看改动 ----------
SNAP_DIR = ".snapshots"
SNAP_KEEP = 30


def _refuse_newer_format(manifest) -> None:
    """报告格式版本高于本版本时明确报错（与 --rebuild、serve.py 同口径）；源文件丢失仍按原样容错。"""
    if not manifest:
        return
    import ledger

    problem = ledger.unsupported_format(manifest)
    if problem:
        raise BuildError(problem)


def _sources(d: Path) -> dict[str, Path | None] | None:
    manifest = load_manifest(d)
    _refuse_newer_format(manifest)
    try:
        return resolve_sources(d, manifest) if manifest else None
    except BuildError:
        return None


SNAP_MAX = 50 * 1024 * 1024


def snapshot(d: Path, item: dict[str, Any], label: str) -> Path | None:
    """两段批次：把报告与讲稿源文件存进审阅目录 .snapshots/batch-N/<label>/（仅本机、目录 0700、文件 0600）。
    单段批次不存。读不到源文件、遇到符号链接或其他错误只警告，不影响批次状态（批次已经接收 / 收尾了）。"""
    if "wordSubmission" in item or "videoSubmission" in item or not store.two_stage(item):
        return None
    try:
        return _snapshot(d, int(item["seq"]), label)
    except (OSError, ValueError) as e:
        print(
            f"警告：源文件快照没存成（{type(e).__name__}: {e}）；notes.py diff 将看不到这批的改动，其他不受影响。",
            file=sys.stderr,
        )
        return None


def _snapshot(d: Path, seq: int, label: str) -> Path | None:
    sources = _sources(d)
    if not sources:
        return None
    root = d / SNAP_DIR
    out = root / f"batch-{seq}" / label
    for p in (root, root / f"batch-{seq}", out):
        if p.is_symlink():
            raise ValueError(f"{p} 是符号链接，拒绝写入")
        p.mkdir(exist_ok=True)
        os.chmod(p, 0o700)
    for kind, src in sources.items():
        if src and src.is_file():
            if src.stat().st_size > SNAP_MAX:
                raise ValueError(f"{src} 超过 {SNAP_MAX // 1024 // 1024} MB")
            if kind == "report" and (_is_word(src) or _is_pptx(src)):  # Word / PPT 二进制包按原字节保存，不按文本读
                _write_private_bytes(out / kind, src.read_bytes())
            else:
                write_private(out / kind, src.read_text(encoding="utf-8"))
    olds = sorted((p for p in root.glob("batch-*") if p.name[6:].isdigit()), key=lambda p: int(p.name[6:]))
    for p in olds[:-SNAP_KEEP]:  # 只留最近几十批
        for f in sorted(p.rglob("*"), reverse=True):
            f.unlink() if f.is_file() else f.rmdir()
        p.rmdir()
    return out


def _is_word(src: Path) -> bool:
    import docx_review

    return docx_review.is_word_like(src)


def _is_pptx(src: Path) -> bool:
    import pptx_report

    if pptx_report.is_pptx(src):
        return True
    # 快照按原字节保存时没有扩展名：按包内容认 PPTX（有主演示文稿部件），不误交给 DOCX 渲染器
    try:
        with zipfile.ZipFile(src) as zf:
            return "ppt/presentation.xml" in zf.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def _write_private_bytes(path: Path, data: bytes) -> None:
    """二进制版 write_private：同目录临时文件（mkstemp 出来就是 0600）+ os.replace，diff 不会读到写了一半的快照。"""
    fsutil.atomic_write_bytes(path, data, prefix="." + path.name + "-")


def _parts(kind: str, text: str) -> list[tuple[str, int, str]]:
    """把源文件按页切开：[(匹配键, 页码, 内容)]。报告按 data-key（没有就页码），讲稿按页码；切不开就整份。"""
    try:
        if kind == "report":
            return [
                (f"k:{p['key']}" if p.get("key") else f"n:{p['n']}", int(p["n"]), p["html"]) for p in find_pages(text)
            ]
        heads = page_heads(text)  # 中英页头都认，与界面语言无关
        if heads:
            return [
                (
                    f"n:{h.group(1)}",
                    int(h.group(1)),
                    text[h.start() : heads[k + 1].start() if k + 1 < len(heads) else len(text)],
                )
                for k, h in enumerate(heads)
            ]
    except (BuildError, ValueError):
        pass
    return [("all", 0, text)]


def _load_parts(kind: str, path: Path) -> list[tuple[str, int, str]]:
    """快照或源文件按页切开；DOCX（zip 包）先按原分页渲染，再逐段取文字比较。"""
    with path.open("rb") as fh:
        is_zip = fh.read(2) == b"PK"
    if kind == "report" and is_zip:
        if _is_pptx(path):  # PPTX 也是 zip 包：按幻灯片键切页，不交给 DOCX 渲染器
            import pptx_report

            return pptx_report.slide_parts(path)
        import docx_review

        return [
            (f"k:{pg['key']}", pg["n"], docx_review.page_lines(pg["html"])) for pg in docx_review.render(path)["pages"]
        ]
    return _parts(kind, path.read_text(encoding="utf-8"))


def diff_cmd(d: Path, seq: int | None, to: str, page: int | None, lang: str | None = None) -> int:
    t = cli_text(lang)
    root = d / SNAP_DIR
    if seq is None:  # 最近一个有接收时快照的批次
        have = sorted(
            (int(p.name[6:]) for p in root.glob("batch-*") if p.name[6:].isdigit() and (p / "base").is_dir()),
            reverse=True,
        )
        if not have:
            print(t("cli.batch.diffNoSnapshot"), file=sys.stderr)
            return 1
        seq = have[0]
    base = root / f"batch-{seq}" / "base"
    if not base.is_dir():
        print(t("cli.batch.diffNoBatch", seq=seq), file=sys.stderr)
        return 1
    after_dir = root / f"batch-{seq}" / "draft"
    use_current = to == "current" or not after_dir.is_dir()
    sources = _sources(d) or {}
    side = {"report": "cli.show.source.report", "script": "cli.show.source.script"}
    print(
        t(
            "cli.batch.diffHead",
            seq=seq,
            range=t("cli.batch.diffRangeNow" if use_current else "cli.batch.diffRangeDraft"),
        )
    )
    any_change = False
    for kind in ("report", "script"):
        if not (base / kind).is_file():
            continue
        src = sources.get(kind) if use_current else after_dir / kind
        if not src or not Path(src).is_file():
            print(t("cli.batch.diffMissing", side=label(t, side[kind], kind)))
            continue
        if (base / kind).read_bytes() == Path(src).read_bytes():
            continue
        try:
            old_parts, new_parts = _load_parts(kind, base / kind), _load_parts(kind, Path(src))
        except (OSError, ValueError) as exc:  # Word 文档读不了：说明原因，不中断另一侧
            print(t("cli.notes.warning", reason=exc), file=sys.stderr)
            continue
        old = {k: (n, t) for k, n, t in old_parts}
        for key, n, text in new_parts:
            if page is not None and n != page:
                continue
            prev = old.pop(key, (n, ""))[1]
            if prev != text:
                any_change = True
                print(
                    t(
                        "cli.batch.diffPage",
                        side=label(t, side[kind], kind),
                        page=n,
                        pageKey=t("cli.batch.diffKey", pageKey=key[2:]) if key.startswith("k:") else "",
                    )
                )
                print(
                    "\n".join(
                        difflib.unified_diff(
                            prev.splitlines(),
                            text.splitlines(),
                            t("cli.batch.diffBefore"),
                            t("cli.batch.diffAfter"),
                            lineterm="",
                            n=2,
                        )
                    )
                )
        for key, (n, text) in old.items():
            if page is None or n == page:
                any_change = True
                print(t("cli.batch.diffRemoved", side=label(t, side[kind], kind), page=n))
    if not any_change:
        print(t("cli.batch.diffNone"))
    return 0


def _drop_wait_mark(mark: Path | None) -> None:
    """删掉自己留下的标记（文件名带本进程 pid，不会删到别的 wait 的）。"""
    if mark is not None:
        with contextlib.suppress(OSError):
            mark.unlink()


# ---------- 分析轮次：跨队列领取、读上下文、写回 ----------
def _submitted_before(batch: dict[str, Any], round_: dict[str, Any]) -> bool:
    """批次是否比轮次交得早：先比审阅内共享的提交序号（同秒也能分出先后）；
    旧数据没有序号时退回秒级时间戳。"""
    b, r = batch.get("order"), round_.get("order")
    if isinstance(b, int) and isinstance(r, int):
        return b <= r
    batch_at = batch.get("reviewRequestedAt") if batch.get("status") == "review" else batch.get("at")
    round_at = round_.get("reviewRequestedAt") if round_.get("status") == "review" else round_.get("at")
    return store._ts(batch_at) <= store._ts(round_at)


def claim_next(
    d: Path,
    *,
    by: str,
    stage: str = "any",
    seq: int | None = None,
    round_no: int | None = None,
    include_analysis: bool = False,
    authorize: Callable[[], None] | None = None,
    expected_binding: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """领取最早交出的一项：改稿批次（按 --stage）或分析轮次，按交出先后挑。

    seq 只指批次，round_no 只指分析轮次。精确领取不得跳过更早交出的项。
    锁外选择目标；锁内重新校验身份、忙闲和队首，然后由对应存储领取。"""

    def next_waiting():
        # 先决定全局队首；阶段与事件参数只能限制能否领取，不能改变排队顺序。
        batches = [item for item in store.handoff_load(d)["items"] if item.get("status") in store.CLAIM_STATUSES["any"]]
        batch = None
        for candidate in store.receiver_batches(d, batches):
            if batch is None or not _submitted_before(batch, candidate):
                batch = candidate
        rounds = analysis_store.queue(d)
        if batch is not None and (not rounds or _submitted_before(batch, rounds[0])):
            return "handoff", int(batch["seq"])
        return ("analysis", rounds[0]["seq"]) if rounds else None

    def authorize_recovery():
        review_stop.assert_accepts_work(d)
        if authorize is not None:
            authorize()

    store.recover_video_claim_queue(d, authorize_recovery)
    selected = next_waiting()
    requested = ("analysis", round_no) if round_no is not None else ("handoff", seq) if seq is not None else None

    def check_available():
        # 两类存储都在同一把审阅目录锁内调用；停止门闩与换绑/并发领取也在此闭环。
        review_stop.assert_accepts_work(d)
        if authorize is not None:
            authorize()
        if analysis_store.agent_busy(d):
            raise store.HandoffError("Agent 手上已有一项在处理，一次只处理一项", code="agent-busy")
        current = next_waiting()
        if current != selected or (requested is not None and current is not None and requested != current):
            raise store.HandoffError("有更早交出的项，请先处理后重试", code="queue-order")

    if (
        selected is None
        or (requested is not None and requested != selected)
        or (selected[0] == "analysis" and not include_analysis)
    ):
        with store.locked(d):
            check_available()
        return "", None
    event, number = selected
    if event == "analysis":
        item = analysis_store.claim(d, by=by, seq=number, authorize=check_available)
    else:
        item = store.handoff_claim(d, by=by, stage=stage, seq=number, authorize=check_available)
    return (event, item) if item is not None else ("", None)


def analysis_context_of(d: Path, *, analysis: str | None, round_no: int | None) -> dict[str, Any]:
    """定位要读的那一轮：轮次号在整份审阅内唯一；不给就取该分析当前可作答的一轮。"""
    rows = analysis_store.list_analyses(d)
    if not rows:
        raise store.NotFound("no-analysis")
    if round_no is not None:
        aid, _state = analysis_store.find_by_round(d, round_no)
        if analysis is not None and analysis != aid:
            raise store.NotFound(f"round#{round_no}")
        return analysis_store.round_context(d, aid, round_no)
    target = (
        next((r for r in rows if r["id"] == analysis), None)
        if analysis is not None
        else next((r for r in rows if r["status"] == "active"), rows[0])
    )
    if target is None:
        raise store.NotFound(f"analysis#{analysis}")
    state = analysis_store.load(d, target["id"])
    round_ = next(
        (
            r
            for r in reversed(state["rounds"])
            if r.get("line", "main") == state["line"] and r["status"] in ("open", "submitted", "claimed")
        ),
        None,
    )
    if round_ is None:
        raise store.NotFound("no-open-round")
    return analysis_store.round_context(d, target["id"], round_["seq"])


def analysis_context_text(ctx: dict[str, Any], lang: str | None = None) -> str:
    """一轮上下文的人读输出：焦点问题、当前路径上的决策、本轮条目、审阅人原话回答。"""
    t = cli_text(lang)
    out = [
        t("cli.analysis.heading", focus=ctx["focus"]),
        t(
            "cli.analysis.meta",
            round=ctx["round"],
            status=ctx["status"],
            kind=t("cli.analysis.kind." + ("opening" if ctx["kind"] == "opening" else "next")),
            rev=ctx["baseRev"] if ctx["baseRev"] is not None else "—",
        ),
    ]
    if ctx["decisions"]:
        out.append(t("cli.analysis.decisions"))
        for dec in ctx["decisions"]:
            out.append(t("cli.analysis.decisionItem", short=dec["nodeShort"], label=dec["label"], round=dec["round"]))
    out.append(t("cli.analysis.items"))
    all_items = {item["key"]: item for item in ctx["items"] + ctx.get("answeredItems", [])}
    for item in all_items.values():
        if item["type"] == "deadend":
            if item["kind"] == "line":
                ordinal = item["targetOrdinal"]
                target = (
                    t("cli.analysis.history.main" if ordinal == 1 else "cli.analysis.history.second")
                    if ordinal < 3
                    else t("cli.analysis.history.other", number=ordinal)
                )
            else:
                target = t(
                    "cli.analysis.resolution.optionTarget", question=item["targetText"], option=item["optionLabel"]
                )
            out.append(
                t(
                    "cli.analysis.resolution.deadItem",
                    target=target,
                    reason=item["reason"],
                    assumptions=" / ".join(item["assumptionTexts"]) or t("cli.analysis.resolution.noAssumptions"),
                )
            )
            continue
        if item["type"] == "update":
            out.append(t("cli.analysis.protect.updateItem", before=item["beforeText"], after=item["text"]))
            continue
        if item["type"] == "assumption":
            out.append(
                t(
                    "cli.life.assumptionItem",
                    text=item["text"],
                    status=t("viewer.life.status." + item.get("status", "pending")),
                )
            )
            continue
        if item["type"] == "structure" and item.get("op", "add") != "add":
            out.append(
                t(
                    "cli.life.structureChange",
                    action=t("cli.life.structure." + item["op"]),
                    questions=" / ".join(item.get("targetNames", [])),
                )
            )
            if item.get("text"):
                out.append(item["text"])
            for replacement in item.get("replacements", []):
                out.append(
                    t(
                        "cli.life.structureItem",
                        item=replacement["key"],
                        text=replacement["text"],
                        short=replacement["short"],
                        recommend=replacement["recommend"],
                        options=" / ".join(o["label"] for o in replacement["options"]),
                    )
                )
            continue
        options = " / ".join(f"{o['id']}：{o['label']}" for o in item["options"])
        if item["type"] == "structure":
            out.append(
                t(
                    "cli.life.structureItem",
                    item=item["key"],
                    text=item["text"],
                    short=item["short"],
                    options=options,
                    recommend=item["recommend"],
                )
            )
        else:
            out.append(
                t(
                    "cli.life.questionItem",
                    item=item["key"],
                    short=item["short"],
                    text=item["text"],
                    options=options,
                    recommend=item["recommend"],
                )
            )
    if ctx["answers"]:
        out.append(t("cli.analysis.answers"))
        for key, value in ctx["answers"].items():
            out.append(t("cli.life.answerItem", item=key, value=json.dumps(value, ensure_ascii=False)))
    if ctx.get("assumptions"):
        out.append(t("cli.life.assumptions"))
        for assumption in ctx["assumptions"]:
            out.append(
                t(
                    "cli.life.assumptionItem",
                    text=assumption["text"],
                    status=t("viewer.life.status." + assumption["status"]),
                )
            )
    if ctx.get("facts"):
        out.append(t("cli.life.facts"))
        for fact in ctx["facts"]:
            out.append(t("cli.life.factItem", text=fact["text"], source=fact.get("source", "")))
    if ctx.get("updateRequests"):
        out.append(t("cli.analysis.protect.updateRequests"))
        for request in ctx["updateRequests"]:
            out.append(
                t(
                    "cli.analysis.protect.updateRequest",
                    noteId=request["noteId"],
                    text=request["text"],
                    question=request["question"],
                    answer=request["answer"],
                )
            )
    out.append(t("cli.life.verificationRule"))
    if ctx.get("historical"):
        if ctx.get("note"):
            out.append(t("cli.analysis.history.agentNote", text=ctx["note"]))
        if ctx.get("writeback"):
            out.append(t("cli.analysis.history.writeback", text=json.dumps(ctx["writeback"], ensure_ascii=False)))
        out.append(t("cli.analysis.history.readOnly"))
    else:
        out.append(t("cli.analysis.writebackHint", round=ctx["round"]))
    return "\n".join(out) + "\n"


def analysis_history_text(state: dict[str, Any], lang: str | None = None) -> str:
    """按自然线名与轮次输出时间线；内部标识保留在JSON读取中。"""
    t = cli_text(lang)

    def line_name(line):
        ordinal = state["lines"][line]["ordinal"]
        return (
            t("cli.analysis.history.main" if ordinal == 1 else "cli.analysis.history.second")
            if ordinal < 3
            else t("cli.analysis.history.other", number=ordinal)
        )

    out = [t("cli.analysis.history.title", focus=state["focus"])]
    for line in state["lines"].values():
        out.append(
            t(
                "cli.analysis.history.lineRow",
                name=line_name(line["id"]),
                current=t("cli.analysis.history.current") if line["id"] == state["line"] else "",
            )
        )
    for round_ in state["rounds"]:
        out.append(
            t(
                "cli.analysis.history.roundRow",
                round=round_["seq"],
                line=line_name(round_["line"]),
                status=t("cli.analysis.history.status." + round_["status"]),
            )
        )
    for checkpoint in state["checkpoints"]:
        name = (
            t("cli.analysis.history.checkpoint", round=checkpoint["round"])
            if checkpoint["round"] is not None
            else t("cli.analysis.history.checkpointNow")
        )
        out.append(
            t(
                "cli.analysis.history.checkpointRow",
                name=name,
                line=line_name(checkpoint["line"]),
                state=t("cli.analysis.history.sealed" if checkpoint["sealed"] else "cli.analysis.history.automatic"),
            )
        )
    return "\n".join(out)


def notify_analysis(d: Path, state: dict[str, Any]) -> None:
    """桌面绑定的新增轮次即时投递；等待适配器由现有轮询接收。"""
    binding = wakeup.load_binding(d)
    if binding and binding["adapter"] == "codex-desktop":
        for round_ in state["rounds"]:
            if round_["status"] == "submitted":
                wakeup.deliver(d, "analysis", round_["seq"], expected_binding=binding["bindingId"])


def analysis_check_text(context: dict[str, Any], d: Path, lang: str | None = None) -> str:
    """无活动轮次也可读取的结论清单；仅供核对，不代替审阅人确认。"""
    t = cli_text(lang)
    command = fsutil.join_cli([fsutil.python_cli(), str(Path(__file__).resolve()), "analysis-check", str(d), "--json"])
    out = [t("cli.analysis.protect.fullCheck", command=command)]
    for item in context["checks"]:
        out.append(t("cli.analysis.protect.check." + item["kind"]))
        for note in item.get("notes", []):
            out.append(note["text"])
    for analysis in context["analyses"]:
        out.append(analysis["focus"])
        for conclusion in analysis["conclusions"]:
            out.append(
                t("cli.analysis.protect.conclusion", question=conclusion["question"], answer=conclusion["answer"])
            )
    return "\n".join(out)


# 等待轮询的强制完整重读周期：文件签名没变就跳过解析，但 inode 号可能被复用、粗粒度 mtime 的
# 文件系统上四元组可能碰巧相同，所以每这么久仍完整重读一次，最坏只晚一个周期发现变化。
WAIT_FORCE_READ_SECONDS = 30.0


def _poll_signature(path: Path) -> tuple[int, int, int, int] | None:
    """文件的 (st_dev, st_ino, st_mtime_ns, st_size)；不存在（或读不到）返回 None。

    handoff.json、接收方绑定和 review.json 的写入都是原子替换（换 inode），四元组没变就
    当内容没变，跳过打开与解析。"""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _claimed_context(d: Path, item: dict[str, Any], lang: str | None):
    """Load the brief context for a batch the session is continuing. Does not claim, snapshot, or confirm."""
    if "wordSubmission" in item:
        return None, None
    t = cli_text(lang)
    manifest = load_manifest(d)
    _refuse_newer_format(manifest)
    try:
        sources = resolve_sources(d, manifest, locale=lang) if manifest else None
    except BuildError as error:
        print(t("cli.notes.warning", reason=error), file=sys.stderr)
        sources = None
    return manifest, sources


def emit_claimed_work(d: Path, item: dict[str, Any], *, claim: bool, lang: str | None, manifest, sources) -> None:
    """Print the claimed batch for the session that is continuing it. Does not claim or rewrite the batch."""
    t = cli_text(lang)
    sep = t("cli.hand.itemSep")
    if "wordSubmission" in item:
        if not claim:
            print(json.dumps({"batch": item["seq"], "status": item["status"]}))
            return
        print(json.dumps(handoff_claim_payload(d, item), ensure_ascii=False))
        print(
            'Return {"summary": TEXT, "suggestions": [...]} with word_context.py return REVIEW --batch N '
            "--input receipt.json; either key may be omitted"
        )
        return
    sub_line = t("cli.hand.subLine.ok" if item.get("allowSubagents") else "cli.hand.subLine.no")
    if item["stage"] == "review":
        print(t("cli.hand.reviewHead", seq=item["seq"], by=item.get("claimedBy") or t("cli.hand.agentFallback")))
        if item.get("reviewMessage"):
            print(t("cli.hand.reviewNote", message=item["reviewMessage"]))
        if message := store.handoff_user_message(item):
            print(t("cli.hand.submitNote", message=message))
        if item.get("summary"):
            print(t("cli.hand.draftSummary", summary=item["summary"]))
        print(sub_line)
        if item.get("fullCheck"):
            print(t("cli.hand.fullCheck").lstrip("；;").lstrip())
            print(analysis_check_text(analysis_store.full_check_context(d), d, lang))
        print(t("cli.hand.reviewerBrief", dir=d, seq=item["seq"]) + "\n")
        doc = store.load(d)
        print(
            to_markdown(
                doc,
                manifest,
                include_resolved=False,
                page=None,
                sources=sources,
                only=batch_note_ids(d, doc["notes"], item["seq"]),
                always=store.always_skills(d),
                locale=lang,
            ),
            end="",
        )
        return
    pages = sep.join(str(p) for p in item.get("pages") or []) or t("cli.hand.noPages")
    print(t("cli.hand.head", seq=item["seq"], at=item.get("at")))
    submitted = item.get("videoSubmission") or {}
    if submitted:
        manifest = {**manifest, "video": submitted["video"]}
    if message := store.handoff_user_message(item):
        print(t("cli.hand.userMessage", message=message))
    video = manifest.get("format", {}).get("report") == "video"
    print(t("cli.batch.requirement", target=target_text(item, lang, video=video)))
    if item.get("fullCheck"):
        print(analysis_check_text(analysis_store.full_check_context(d), d, lang))
    print(sub_line)
    alw = store.always_skills(d)
    if alw:
        print(t("cli.hand.alwaysLine", list=always_text(t, alw)))
    doc = submitted or store.load(d)
    open_ids = set(item.get("openIds") or [])
    mine = {n["id"] for n in doc["notes"] if n.get("id") in open_ids and n.get("status", "open") == "open"}
    needed_notes = (n for n in doc["notes"] if n.get("status", "open") == "open" and (not video or n["id"] in mine))
    need = sorted({x for n in needed_notes for x in (n.get("skills") or [])})
    if need:
        print(t("cli.hand.moreSkills", list=sep.join(need)))
    print(
        t("cli.hand.openCount", count=item.get("openCount"), pages=pages)
        + (t("cli.hand.claimedNote") if claim else t("cli.hand.noClaimNote"))
    )
    if video:
        print(
            t("cli.hand.videoFinish", dir=fsutil.quote_cli(str(d)), seq=item["seq"], review=manifest["reviewId"]) + "\n"
        )
    else:
        end_hint = t("cli.hand.endReview" if item.get("target") == "review" else "cli.hand.endFinal")
        print(t("cli.hand.finishLine", dir=d, seq=item["seq"], end=end_hint) + "\n")
    others = [n for n in doc["notes"] if n.get("id") in open_ids and n.get("status") == "drafted"]
    if others:  # 提交后被别的批次初改了的：等那一批复核，不要动
        print(
            t(
                "cli.hand.otherBatch",
                list=sep.join(t("cli.hand.otherBatchItem", id=n["id"], batch=n.get("draftBatch")) for n in others),
            )
            + "\n"
        )
    print(
        to_markdown(
            doc, manifest, include_resolved=False, page=None, sources=sources, only=mine, always=alw, locale=lang
        ),
        end="",
    )


def wait(
    d: Path,
    timeout: float,
    interval: float,
    *,
    claim: bool,
    by: str,
    stage: str = "any",
    lang: str | None = None,
    harness: str | None = None,
    session: str | None = None,
    manifest: dict[str, Any] | None = None,
    events: str | None = None,
    listener_binding_id: str | None = None,
    admitted: Callable[[], None] | None = None,
) -> int:
    """阻塞等待「交给 Agent」提交。已经在等待中的提交（之前没人接收）会立即返回。

    manifest：调用方已读好的 review.json（接收方绑定的校验用它，不重复打开同一份文件）。
    events="analysis"：同时接收分析轮次（显式声明；默认只等批次，旧进程领不到轮次），
    改稿批次与分析轮次合在一起按交出先后领取，一次只处理一项。
    listener_binding_id：调用方（ensure-wait）持锁的绑定标识，首次领取前也须核对；否则接收全部提交（events="analysis"、
    stage="any"）的带绑定认领等待自己尝试持有，拿不到（已有别的监听者）、锁文件打不开或一直被占用时照常等待。
    只等批次或只等某一阶段的等待不持锁，不算监听者（见 listener.py）。"""
    t = cli_text(lang)
    include_analysis = events == "analysis"
    if not review_stop.accepts_work(d, manifest=manifest):
        print(t("cli.hand.reviewStopped"), file=sys.stderr)
        return 4
    binding = None
    if claim:
        try:
            binding = wakeup.load_binding(d, manifest=manifest)
            if binding and binding["adapter"] == "codex-desktop":
                print(t("cli.hand.eventWaitRefused"), file=sys.stderr)
                return 2
            wakeup.assert_claim_owner(
                d,
                harness,
                session,
                expected_binding=listener_binding_id or (binding or {}).get("bindingId"),
                binding=binding,
                manifest=manifest,
            )
        except (OSError, ValueError, KeyError) as error:
            print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
            return 2
    state = store.handoff_state(d, full=False, manifest=manifest)
    if state.get("claimed") or state.get("reviewing"):
        print(t("cli.hand.waitHint", count=state.get("claimed", 0) + state.get("reviewing", 0)), file=sys.stderr)
    want = store.CLAIM_STATUSES[stage]
    deadline = time.monotonic() + timeout if timeout > 0 else None
    mark: Path | None = ledger.wait_file(d, os.getpid())  # 让 serve.py list 看得出「有代理在等这份审阅」
    wait_info = {"version": 1, "pid": os.getpid(), "stage": stage, "since": store.now_iso()}
    if claim and binding:
        wait_info.update(bindingId=binding["bindingId"], **wakeup.binding_identity(binding))
        # 旧版全阶段等待未声明范围，续接时不能把它误认成只收批次的等待。
        wait_info["events"] = "analysis" if include_analysis else "batches"
    mark_window = max(5, interval * 3)  # 等待标记的有效期；服务端据此判断「有代理在等」
    mark_expires = time.time() + mark_window
    # 有效期只对带绑定的标记有意义（只有它会按有效期重写）；没有绑定的标记格式不变
    first = {**wait_info, "expiresAt": mark_expires} if claim and binding else wait_info
    try:
        with store.locked(d):
            if not review_stop.accepts_work(d, manifest=manifest):
                print(t("cli.hand.reviewStopped"), file=sys.stderr)
                return 4
            write_private(mark, json.dumps(first) + "\n")
    except OSError:
        if admitted is not None:
            raise vault.VaultError("wait-registration-failed") from None
        mark = None
    if admitted is not None:
        admitted()

    def _stop(*_a: Any) -> None:  # 后台任务被杀（SIGTERM / SIGHUP / SIGBREAK）也要走 finally 删标记
        raise KeyboardInterrupt

    old_handlers = {}
    for sig_name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        with contextlib.suppress(ValueError, OSError):  # 不在主线程时设不了，靠 pid 存活判断兜底
            old_handlers[sig] = signal.signal(sig, _stop)
    # 停止状态参与每次签名检查；claim 时绑定与 review.json 也在完整重读时校验。
    poll_paths = [d / store.HANDOFF_FILE, d / review_stop.STATE_FILE] + (
        [d / wakeup.BINDING_FILE, d / "review.json"] if claim else []
    )
    force_read = WAIT_FORCE_READ_SECONDS
    last_sig: tuple[tuple[int, int, int, int] | None, ...] | None = None  # None = 还没读过，首轮必读
    next_force = time.monotonic() + force_read
    listener_lock = contextlib.ExitStack()  # 存活证据：进程退出（含被强杀）时由系统释放，见 listener.py
    try:
        if claim and binding and include_analysis and stage == "any" and listener_binding_id is None:
            with contextlib.suppress(OSError):  # 锁文件打不开或一直被占用时这个等待照常工作，新鲜标记仍算存活
                listener_lock.enter_context(listener.reserve(d, binding))
        while True:
            watch = poll_paths + (sorted((d / "analysis").glob("*/events.jsonl")) if include_analysis else [])
            sig = tuple(_poll_signature(p) for p in watch)
            now = time.monotonic()
            if sig != last_sig or now >= next_force:  # 变了、或到了强制重读周期：完整读一次
                initial_poll = last_sig is None
                last_sig, next_force = sig, now + force_read
                if not review_stop.accepts_work(d, manifest=manifest):
                    print(t("cli.hand.reviewStopped"), file=sys.stderr)
                    return 4
                if claim:
                    try:
                        wakeup.assert_claim_owner(
                            d,
                            harness,
                            session,
                            expected_binding=(binding or {}).get("bindingId"),
                            manifest=manifest if initial_poll and not binding else None,
                        )
                    except (OSError, ValueError, KeyError) as error:
                        print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
                        return 2
                try:
                    doc = store.handoff_load(d)
                    doc["items"] = store.receiver_batches(d, doc["items"])
                except (OSError, ValueError):
                    doc = {"items": []}
            if claim and mark is not None and binding:
                try:
                    if time.time() + mark_window / 2 > mark_expires:  # 剩余有效期不到一半才重写
                        mark_expires = time.time() + mark_window
                        write_private(mark, json.dumps({**wait_info, "expiresAt": mark_expires}) + "\n")
                except (OSError, ValueError, KeyError) as error:
                    print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
                    return 2
            rounds = analysis_store.queue(d) if include_analysis else []
            if any(i.get("status") in want for i in doc["items"]) or rounds:
                if claim:
                    try:
                        event, item = claim_next(
                            d,
                            by=by,
                            stage=stage,
                            include_analysis=include_analysis,
                            authorize=lambda: wakeup.assert_claim_owner(
                                d, harness, session, expected_binding=(binding or {}).get("bindingId")
                            ),
                        )
                    except store.HandoffError:
                        event, item = "", None  # 刚被别的 Agent 抢走：继续等，不打断等待
                    except (OSError, ValueError, KeyError) as error:
                        print(t("cli.hand.agentBindingError", reason=str(error)), file=sys.stderr)
                        return 2
                    if event == "analysis":
                        ctx = analysis_store.round_context(d, item["analysis"], item["seq"])
                        print(analysis_context_text(ctx, lang=lang), end="")
                        return 0
                else:
                    if any(i.get("status") in want for i in doc["items"]):
                        item = next(i for i in doc["items"] if i.get("status") in want)
                        item = {**item, "stage": "review" if item.get("status") == "review" else "draft"}
                    else:
                        ctx = analysis_store.round_context(d, rounds[0]["analysis"], rounds[0]["seq"])
                        print(analysis_context_text(ctx, lang=lang), end="")
                        return 0
                if item is not None:
                    break
            if deadline is not None and time.monotonic() >= deadline:
                print(t("cli.hand.timeout", seconds=f"{timeout:g}"))
                if isinstance((manifest or {}).get("video"), dict):
                    current = load_manifest(d).get("video")
                    if isinstance(current, dict):
                        print("\n".join(_video_source_lines(current, t)))
                return 3
            time.sleep(max(0.2, interval))
    except KeyboardInterrupt:
        return 130
    finally:
        # 先删标记再放锁：这段空档里持锁者没有标记，ensure-wait 会等它放锁后接替，不会当成存活
        _drop_wait_mark(mark)
        listener_lock.close()
        for sig, h in old_handlers.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, h)
    brief_manifest, sources = _claimed_context(d, item, lang)
    if "wordSubmission" not in item and claim and item["stage"] == "draft":
        snapshot(d, item, "base")
    emit_claimed_work(d, item, claim=claim, lang=lang, manifest=brief_manifest, sources=sources)
    return 0


if __name__ == "__main__":
    sys.exit(main())

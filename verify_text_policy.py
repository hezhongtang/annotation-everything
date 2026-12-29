"""将本轮受控文本诊断与经审查的只读清单逐条比较。"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from verify_text import KINDS, NON_TEXT, SCHEMA, issue_fingerprint_v1


@dataclass(frozen=True)
class Rule:
    name: str
    tool: str
    version: str
    baseline_sha256: str
    stage: str = "trial"
    kind: str = ""
    retired: tuple[str, ...] = ()
    evidence: dict = field(default_factory=dict)
    inventory: str = ""


# 每次晋级、注销和版本迁移单独审查。禁止用本次扫描结果自动替换基线。
_LF = Rule("text.final-newline", "text", "1", "780d275f47fe7bea21e473a49187a4f23ec7e60a51f482437e7165401b60dd26")
RULES = (
    _LF,
    replace(
        _LF,
        stage="full",
        kind="svg",
        retired=(
            "56a4a5905ce867bd6828dc2acdba790ec9a695f633c9bb46ac3cfac8c5f586e2",
            "7d4c7d96256947b0f15078f9092290682b0048b3f866ef3a0201900fe4829a5b",
        ),
        evidence=dict(
            defect="#289 两份 SVG 头图第 21 行缺少末尾 LF",
            bad="SvgNewlineTests.test_retired_and_new 复发、全新大写扩展名",
            good="同一文件仅补 LF 通过，见 #292",
            boundary="空文件和已有 LF 合法，CR 属于独立规则",
            review="#292 三种尺寸逐像素相同。SvgNewlineTests.test_other_kinds_do_not_block 核对隔离",
            fix="保留原字节，仅在非空 SVG 末尾补一个 LF，复核 XML 和图像",
            first_seconds=0.100016,
            seconds=2.860301,
        ),
    ),
)


def _basic_rule(rule: Rule) -> bool:
    return rule.tool == "text" and rule.name.startswith("text.") and bool(rule.kind)


def _ready(evidence):
    for name in ("defect", "bad", "good", "boundary", "review", "fix"):
        if not isinstance(evidence.get(name), str) or not evidence[name].strip():
            return False
    for name in ("first_seconds", "seconds"):
        n = evidence.get(name)
        if type(n) not in (int, float) or not math.isfinite(n) or n < 0:
            return False
    return evidence["seconds"] >= evidence["first_seconds"]


def _counts(report: dict, rule: Rule) -> Counter:
    """各工具独立核对。基础规则不借用专项的版本和覆盖状态。"""
    if (
        report["schema"] != SCHEMA
        or not re.fullmatch("[0-9a-f]{40,64}", report["commit"])
        or not re.fullmatch("[0-9a-f]{64}", report["input_sha256"])
        or type(report["complete"]) is not bool
        or report["tools"][rule.tool] != rule.version
        or not isinstance(report["issues"], list)
    ):
        raise ValueError
    if "basic_kinds" in report and (
        not _basic_rule(rule)
        or not isinstance(report["basic_kinds"], list)
        or rule.kind not in report["basic_kinds"]
        or not set(report["basic_kinds"]) <= set(report["coverage"]) - set(NON_TEXT)
        or report["coverage"][rule.kind]["blocked"]
        or "basic_executed" not in report["coverage"][rule.kind]
    ):
        raise ValueError
    if not report["complete"] and not any(
        step.get("blocked") or step.get("status") in ("blocked", "timeout") for step in report["steps"]
    ):
        raise ValueError
    kinds = report["coverage"]
    if set(kinds) != set(KINDS.values()) | {"git", "golden", "license", *NON_TEXT} or kinds["unknown"]["total"]:
        raise ValueError
    scope = [rule.kind] if rule.kind else set(kinds) - set(NON_TEXT)
    field = "basic_executed" if rule.tool == "text" else "executed"
    if not sum(kinds[k]["total"] for k in scope) or any(
        kinds[k]["total"] != kinds[k].get(field, kinds[k]["executed"]) for k in scope
    ):
        raise ValueError
    if rule.tool != "text":
        steps = [s for s in report["steps"] if s["tool"] == rule.tool]
        if rule.tool == "ruff":
            step = "format" if rule.name == "ruff.format" else "check"
            if not any(s.get("step") == step and s["status"] == "executed" and s["files"] for s in steps):
                raise ValueError
        elif not any(s.get("files") and s["blocked"] == 0 for s in steps):
            raise ValueError
    counts = Counter()
    for row in report["issues"]:
        if row["rule"] != rule.name or (rule.kind and rule.kind != row["kind"]):
            continue
        if (
            row["version"] != rule.version
            or row.get("tool", rule.tool) != rule.tool
            or row["severity"] not in ("error", "format", "warning", "exception")
            or row["fingerprint"] != issue_fingerprint_v1(row)
        ):
            raise ValueError
        if row["severity"] in ("error", "format"):
            counts[row["fingerprint"]] += 1
    return counts


def assess(report: dict, baseline: Path, rule: Rule) -> dict:
    stage = rule.stage if _ready(rule.evidence) else "trial"
    result = {"rule": rule.name, "tool": rule.tool, "version": rule.version, "kind": rule.kind, "stage": stage}
    try:
        if rule.inventory:
            if not re.fullmatch("text-baseline-[a-z0-9-]+[.]json", rule.inventory):
                raise ValueError
            baseline = baseline.with_name(rule.inventory)
        if baseline.is_symlink() or not baseline.is_file():
            raise ValueError
        raw = baseline.read_bytes()
        if hashlib.sha256(raw).hexdigest() != rule.baseline_sha256:
            raise ValueError
        old = json.loads(raw)
        if old["complete"] is not True:
            raise ValueError
        before = _counts(old, rule)
        after = _counts(report, rule)
        retired = Counter(rule.retired)
        if stage not in ("trial", "new", "full") or retired - before or stage == "full" and before != retired:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return dict(
            result,
            status="unknown",
            recovery="无法判断。恢复审查过的基线、版本和覆盖，核对注销清单，补跑同一提交的试行和门禁。",
        )

    active = before - retired
    extra = after - active
    status = "trial"
    if stage != "trial":
        status = "failed" if extra else "retire" if active - after else "passed"
    return dict(
        result,
        status=status,
        baseline_commit=old["commit"],
        historical=sorted((active & after).elements()),
        new=sorted((extra - retired).elements()),
        recurring=sorted((extra & retired).elements()),
        resolved=sorted((active - after).elements()),
    )


def gate(report: dict, baseline: Path, rules=RULES) -> dict:
    decisions = [assess(report, baseline, rule) for rule in rules]
    blocked = any(d["stage"] != "trial" and d["status"] != "passed" for d in decisions)
    return {"decisions": decisions, "exit_code": int(blocked)}


def enforce(root: Path, rules=RULES) -> dict:
    """正式路径只调度已晋级规则依赖的工具。"""
    import subprocess
    from verify_text import scan

    enabled = [rule for rule in rules if rule.stage != "trial"]
    if not enabled:
        return {"decisions": [], "exit_code": 0, "note": "暂无晋级规则，原有强制项照常执行。"}
    if any(not _ready(rule.evidence) for rule in enabled):
        return {"exit_code": 1, "note": "晋级依据不足，保留试行并补齐正反例、复核、修复和计时证据。"}
    kinds = {r.kind for r in enabled} if all(_basic_rule(r) for r in enabled) else None
    try:
        report = scan(root, only_tools={r.tool for r in enabled}, only_kinds=kinds)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"exit_code": 1, "note": "无法判断。确认检出、工具和权限后重跑。"}
    result = gate(report, root / "docs/verify/text-baseline.json", enabled)
    result.update(
        commit=report["commit"], input_sha256=report["input_sha256"], elapsed_seconds=report["elapsed_seconds"]
    )
    if kinds is not None:
        result["coverage"] = {kind: report["coverage"][kind] for kind in sorted(kinds)}
        result["unreadable"] = [row["path"] for row in report["files"] if "reason" in row]
    result["issues"] = [
        it
        for it in report["issues"]
        if any(it["rule"] == r.name and (not r.kind or it["kind"] == r.kind) for r in enabled)
    ]
    return result

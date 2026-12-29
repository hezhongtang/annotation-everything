"""核验输入与影响范围。只读材料，不把当前文件摘要当作执行过的核验。"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path, PureWindowsPath


def load_json(raw: bytes, invalid_numbers: list | None = None):
    def object_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate JSON field")
        return fields

    def invalid_number(value):
        if invalid_numbers is None:
            raise ValueError(f"invalid JSON number: {value}")
        invalid_numbers.append(value)
        return None  # 保留结构，以便原有计算诊断仍能定位结论

    def checked_float(value):
        v = float(value)
        return v if math.isfinite(v) else invalid_number(value)

    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=object_fields, parse_constant=invalid_number, parse_float=checked_float
    )


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def local_file(root: Path, name: object) -> Path | None:
    """核验记录可来自其他人，只读报告目录内的普通文件。"""
    if not isinstance(name, str) or not name or "\0" in name or PureWindowsPath(name).anchor:
        return None
    try:
        path = (root / name).resolve()
        path.relative_to(root.resolve())
        return path if path.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def source_hashes(record: dict, root: Path) -> dict:
    hashes = {}
    for row in record["sources"]:
        if not isinstance(row, dict):
            continue
        name = row["path"]
        path = local_file(root, name)
        try:
            hashes[name] = None
            if path:
                hashed = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        hashed.update(block)
                hashes[name] = hashed.hexdigest()
        except OSError:
            hashes[name] = None
    return hashes


def required_item(row):
    # 旧记录省略 required 时同样代表必需件。保留错误类型供调用处诊断。
    return row.get("required", True)


def unnamed_required(record):
    rows = record.get("deliverables")
    return [
        {"kind": row.get("kind"), "requirePowerpoint": row.get("requirePowerpoint") is True}
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and required_item(row) is True
        and isinstance(row.get("kind"), str)
        and not (row.get("file") or row.get("requestedFile"))
    ]


def required_files(record):
    """按文件保留已确认的必需清单与逐份实机要求，兼容旧记录的 required 声明。"""
    required = {}
    for key, rows in (
        ("request", record.get("request", {}).get("deliverables")),
        ("actual", record.get("deliverables")),
    ):
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or (key == "actual" and required_item(row) is not True):
                continue
            name = row.get("file") or row.get("requestedFile")
            if isinstance(name, str) and name.strip():
                required[name] = required.get(name, False) or row.get("requirePowerpoint") is True
    return required


def snapshot(record, doc, pages, report_sha, script_sha, sources, assets):
    # 页外的样式、脚本、页序变动无法只归到一个稳定键，须保留全局影响。
    frame = []
    start = 0
    for page in pages:
        pos = doc.index(page["html"], start)
        frame.append(doc[start:pos])
        start = pos + len(page["html"])
    frame.append(doc[start:])
    current = {
        "report": report_sha,
        "assets": assets,
        # 额外交付件单独核对。它们的增删不改变 HTML 的需求与方法。
        "brief": digest(
            [
                {k: v for k, v in record.get("request", {}).items() if k != "deliverables"},
                record.get("method"),
                record.get("deviations"),
            ]
        ),
        "script": script_sha,
        "sources": sources,
        "pages": {page["key"]: digest(page["html"]) for page in pages},
        "frame": digest([frame, [page["key"] for page in pages]]),
        "findings": {
            str(i): {"hash": digest(item), "sources": item.get("sources", []), "pages": item.get("pages", [])}
            for i, item in enumerate(record["findings"])
        },
    }
    unnamed = unnamed_required(record)
    if unnamed:
        current["unnamedRequired"] = unnamed
    required = required_files(record)
    if required:
        current["requiredFiles"] = required
    return {**current, "fingerprint": digest(current)}


def valid_snapshot(value):
    if not isinstance(value, dict):
        return False
    fields = ("report", "script", "frame", "sources", "pages", "findings")
    if "brief" in value:
        fields += ("brief",)
    if "assets" in value:
        if not isinstance(value["assets"], dict) or not all(
            isinstance(row, dict)
            and isinstance(row.get("sha256"), str)
            and type(row.get("shared")) is bool
            and isinstance(row.get("pages"), list)
            and all(isinstance(page, str) for page in row["pages"])
            for row in value["assets"].values()
        ):
            return False
        fields += ("assets",)
    if "unnamedRequired" in value:
        if not isinstance(value["unnamedRequired"], list) or not all(
            isinstance(row, dict) and isinstance(row.get("kind"), str) and type(row.get("requirePowerpoint")) is bool
            for row in value["unnamedRequired"]
        ):
            return False
        fields += ("unnamedRequired",)
    if "requiredFiles" in value:
        required = value["requiredFiles"]
        if not isinstance(required, dict) or not all(
            name.strip() and isinstance(v, bool) for name, v in required.items()
        ):
            return False
        fields += ("requiredFiles",)
    if not all(key in value for key in fields) or value.get("fingerprint") != digest({k: value[k] for k in fields}):
        return False
    return all(isinstance(value[k], dict) for k in ("sources", "pages", "findings")) and all(
        key.isascii()
        and key.isdecimal()
        and len(key) < 10
        and isinstance(row, dict)
        and isinstance(row.get("hash"), str)
        and all(
            isinstance(row.get(field), list) and all(isinstance(s, str) for s in row[field])
            for field in ("sources", "pages")
        )
        for key, row in value["findings"].items()
    )


def impact(record, current, stable, applicable, revision):
    previous = record.get("verifiedInputs")
    known = valid_snapshot(previous)
    if not known:
        previous = {
            "report": record["links"]["sha256"]["report"],
            "script": record["links"]["sha256"].get("script"),
            "sources": {s["path"]: s.get("sha256") for s in record["sources"] if isinstance(s, dict)},
            "pages": {},
            "findings": {},
        }

    def changed(key):
        before, after = previous[key], current[key]
        return {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}

    sources = changed("sources") | {k for k, v in current["sources"].items() if not v}
    pages = changed("pages")
    findings = changed("findings")
    report_changed = current["report"] != previous["report"]
    script_changed = current["script"] != previous["script"]
    uncertain = not known or (report_changed and (not stable or previous["frame"] != current["frame"] or not pages))
    if script_changed or previous.get("brief") != current["brief"] or "assets" not in previous:
        uncertain = True
    assets = changed("assets") if "assets" in previous else set(current["assets"])
    for name in assets:
        for version in (previous, current):
            asset = version.get("assets", {}).get(name)
            if asset:
                if asset["shared"] or not stable or not asset["pages"]:
                    uncertain = True
                pages.update(asset["pages"])
    linked = set()
    for version in (previous, current):
        for key, row in version["findings"].items():
            related = sources.intersection(row["sources"])
            linked.update(related)
            if key in findings or related:
                findings.add(key)
                pages.update(row["pages"])
                if not row["pages"]:
                    uncertain = True
    if uncertain or sources - linked:
        uncertain = True
        pages.update(current["pages"])
    findings.update(key for key, row in current["findings"].items() if pages.intersection(row["pages"]))
    related_sources = set(sources)
    for version in (previous, current):
        for key, row in version["findings"].items():
            if key in findings:
                related_sources.update(row["sources"])
                pages.update(row["pages"])
    required = set()
    if pages or sources or findings or uncertain:
        required.update(
            ("content.claims", "content.cross-page", "content.script-consistency", "structure.claim-support")
        )
        if findings or sources:
            required.update(("content.numbers-charts", "content.units-dates"))
        if assets:
            required.add("visual.pages")
        if report_changed:
            required.update(("visual.pages", "structure.headings", "content.numbers-charts", "content.units-dates"))
        if uncertain:
            required.update(applicable)
    required.intersection_update(applicable)
    verified = set()
    if known:
        # 仍受原始证据覆盖的检查可以保留。复验的范围必须明确覆盖受影响的页，
        # 且依据、结果及本次输入指纹缺一不可。
        rechecked = (revision or {}).get("rechecked", [])
        for row in record["checks"]:
            key = row["id"]
            if key not in applicable or row.get("status") not in ("pass", "fail"):
                continue
            version = row.get("verifiedFor")
            if key not in required and version == previous["fingerprint"]:
                continue
            required.add(key)
            reviewed = row.get("reviewedPages")
            if (
                key in rechecked
                and version == current["fingerprint"]
                and isinstance(reviewed, list)
                and all(isinstance(p, str) for p in reviewed)
                and pages.issubset(reviewed)
                and isinstance(row.get("note"), str)
                and row["note"].strip()
            ):
                verified.add(key)
    required -= verified
    return {
        "status": "unknown" if not known else "pending" if required else "current",
        "uncertain": uncertain,
        "previous": previous,
        "current": current,
        "sources": sorted(related_sources),
        "changedSources": sorted(sources),
        "changedAssets": sorted(assets),
        "findings": sorted(map(int, findings)),
        "pages": sorted(pages),
        "pending": sorted(required),
        "rechecked": sorted(verified),
    }


def full_check(evidence, review_id, seq, stage, summary):
    """按阶段保留 Agent 实际的检查范围，收尾时重新比较材料版本。"""
    if not isinstance(evidence, dict) or not evidence:
        return {"status": "not_run", "pending": ["evidence"]}
    if (
        evidence.get("reviewId") != review_id
        or type(evidence.get("seq")) is not int
        or evidence.get("seq") != seq
        or evidence.get("stage") != stage
    ):
        return {"status": "unknown", "pending": ["reviewId/seq/stage"]}
    result = {}
    for key in ("reportPages", "scriptPages", "pending"):
        values = evidence.get(key)
        if not isinstance(values, list) or not all(isinstance(p, str) and p.strip() for p in values):
            return {"status": "unknown", "pending": [key]}
        result[key] = list(dict.fromkeys(values))
    basis = evidence.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        result["pending"].append("basis")
    else:
        result["basis"] = basis.strip()
    result["fingerprint"] = evidence.get("fingerprint")
    if not summary.get("current") or result["fingerprint"] != summary["current"]:
        result["pending"].append("version")
        result["status"] = "stale"
        return result
    for key in ("reportPages", "scriptPages"):
        required = set(summary[key])
        result["pending"].extend(f"{key}/{p}" for p in sorted(required.symmetric_difference(result[key])))
    result["pending"].extend(summary["inputGaps"])
    result["status"] = "partial" if result["pending"] else "complete"
    return result

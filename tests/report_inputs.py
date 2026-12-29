"""为合成的、已执行过清单的正例附上公开核验入口返回的输入版本。"""

from __future__ import annotations

import json


def bind_verified_inputs(paths, *, previous=None):
    import report_check

    path = paths["record"]
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict) or "verifiedInputs" in record:
        return
    result = report_check.check_report(paths["report"], paths.get("script"), path, locale="zh-CN")
    inputs = result["record"]["currentInputs"]
    if not inputs:
        return
    record["verifiedInputs"] = previous or inputs
    if previous:
        # 已知的合成改稿：页序或讲稿变化时，跨页范围不确定，按全部页键补充实测证据。
        ids = record["revision"]["rechecked"]
        if previous["script"] != inputs["script"] or previous["frame"] != inputs["frame"]:
            ids.extend(row["id"] for row in record["checks"] if row["id"] not in ids)
        else:
            for key in (
                "content.claims",
                "content.cross-page",
                "content.units-dates",
                "content.numbers-charts",
                "content.script-consistency",
                "structure.claim-support",
                "structure.headings",
                "visual.pages",
            ):
                if key not in ids:
                    ids.append(key)
    for row in record["checks"]:
        if row.get("status") in ("pass", "fail"):
            row["verifiedFor"] = record["verifiedInputs"]["fingerprint"]
            if previous and row["id"] in record["revision"]["rechecked"]:
                row["verifiedFor"] = inputs["fingerprint"]
                row["reviewedPages"] = list(inputs["pages"])
                row["note"] = record["revision"]["basis"]
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def synthetic_views():
    """单元夹具专用。浏览器场景从独立 HTML 和对照页分别测量。"""
    return {v: {"viewport": "1280x720", "checked": True, "rendered": True, "issues": []} for v in ("html", "viewer")}

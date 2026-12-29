#!/usr/bin/env python3
"""给一轮 eval 打分：能程序判定的断言自动判，其余读 run 目录下的 manual.json（人工/模型判定）。

  python3 tools/grade_iteration.py skill/annotation-everything-workspace/iteration-1

每个 run 目录写 grading.json（字段 text / passed / evidence，供 skill-creator 的 viewer 与汇总脚本使用）。
manual.json 格式：{"<断言原文>": {"passed": true, "evidence": "..."}}
execution.json 记录执行方的执行状态与证据，未提供时只能确认产物是否存在。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "skill" / "annotation-everything" / "evals"


def section(html: str, n: int) -> str:
    m = re.search(rf'<section\b[^>]*data-page="{n}"[^>]*>.*?</section>', html, re.S)
    return m.group(0) if m else ""


def script_page(md: str, n: int) -> str:
    m = re.search(rf"^###\s*第\s*{n}\s*页.*?(?=^###\s*第|\Z)", md, re.S | re.M)
    return m.group(0) if m else ""


def notes_of(out: Path) -> list[dict]:
    f = out / "review" / "notes.json"
    if not f.exists():
        return []
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return []
    notes = d.get("notes") if isinstance(d, dict) else d
    return notes if isinstance(notes, list) and all(isinstance(n, dict) for n in notes) else []


def auto(case: str, out: Path, original: Path) -> dict[str, tuple[bool | None, str]]:
    """返回 {断言编号前缀: (passed, evidence)}，只含能程序判定的断言。"""
    r: dict[str, tuple[bool | None, str]] = {}
    rep = (out / "report.html").read_text(encoding="utf-8") if (out / "report.html").exists() else ""
    scr = (out / "script.md").read_text(encoding="utf-8") if (out / "script.md").exists() else ""
    if case == "build-review-page":
        idx = out / "review" / "index.html"
        h = idx.read_text(encoding="utf-8") if idx.exists() else ""
        need = ["外卖套餐提价 1 元", "咖啡豆采购价上涨 9%", "各位好，今天汇报三季度经营情况"]
        miss = [s for s in need if s not in h]
        r["01"] = (
            idx.exists() and not miss,
            f"index.html {'存在' if idx.exists() else '不存在'}；缺少：{miss or '无'}",
        )
    elif case == "apply-notes-and-resolve":
        p3 = section(rep, 3)
        kpi = re.search(r'class="kpi"[^>]*>(.*?)<', p3)
        r["01"] = (bool(kpi and "同比" in kpi.group(1)), f"第 3 页 KPI：{kpi.group(1) if kpi else '未找到'}")
        s4 = script_page(scr, 4)
        old = "需要注意的是，平台抽成上调后外卖毛利率下降了 2 个百分点。"
        new = "平台抽成上调，外卖毛利率降了 2 个百分点"
        r["02"] = (old not in s4 and new in s4, f"旧句仍在：{old in s4}；新句出现：{new in s4}")
        r6, s6 = section(rep, 6), script_page(scr, 6)
        ok6 = all("评估外卖套餐提价方案" in x and "提价 1 元" not in x for x in (r6, s6))
        r["03"] = (
            ok6,
            f"报告第 6 页含新说法 {'评估外卖套餐提价方案' in r6}、旧说法 {'提价 1 元' in r6}；"
            f"讲稿第 6 页含新说法 {'评估外卖套餐提价方案' in s6}、旧说法 {'提价 1 元' in s6}",
        )
        orep = (original / "report.html").read_text(encoding="utf-8")
        oscr = (original / "script.md").read_text(encoding="utf-8")
        pages = [
            (f"{name}第{n}页", a, b)
            for n in (5, 6)
            for name, a, b in (
                ("报告", section(orep, n), section(rep, n)),
                ("讲稿", script_page(oscr, n), script_page(scr, n)),
            )
        ]
        missing = [label for label, a, b in pages if not a or not b]
        added = [label for label, a, b in pages if b.count("供应商") > a.count("供应商")]
        notes = {n.get("id"): n for n in notes_of(out)}
        st5 = notes.get("n5ask", {}).get("status")
        if missing:
            r["04"] = (None, f"缺少可比对的原文或产物：{missing}")
        else:
            r["04"] = (not added and st5 == "open", f"新增「供应商」的位置：{added or '无'}；n5ask 状态：{st5}")
        bad = [
            k
            for k in ("n3kpi", "n4talk", "n6both")
            if notes.get(k, {}).get("status") != "resolved"
            or not isinstance(notes[k].get("resolution"), str)
            or not notes[k]["resolution"].strip()
        ]
        r["05"] = (not bad, f"未标已处理或缺处理说明：{bad or '无'}")
        idx = (
            (out / "review" / "index.html").read_text(encoding="utf-8")
            if (out / "review" / "index.html").exists()
            else ""
        )
        r["06"] = (
            "评估外卖套餐提价方案" in idx and "外卖套餐提价 1 元" not in idx,
            f"index.html 含新说法 {'评估外卖套餐提价方案' in idx}、含旧说法 {'外卖套餐提价 1 元' in idx}",
        )
    elif case == "import-pasted-notes":
        ns = notes_of(out)
        pages = sorted(int(n.get("page", 0)) for n in ns)
        allopen = all(n.get("status", "open") == "open" for n in ns)
        r["01"] = (pages == [4, 4, 6] and allopen, f"批注页码 {pages}；全部未处理 {allopen}")
        t = next((n for n in ns if "变化" in str(n.get("text", ""))), {})
        q = next((n for n in ns if "原因" in str(n.get("text", ""))), {})
        pin = t.get("pin") or {}
        okp = isinstance(pin, dict) and float(pin.get("x", -1)) == 31.5 and float(pin.get("y", -1)) == 44
        okq = q.get("quote") == "平台抽成上调后外卖毛利率下降了 2 个百分点。" and q.get("quoteFrom") == "讲稿"
        r["02"] = (okp and okq, f"标点 {pin}；引用 {q.get('quote')!r} 来源 {q.get('quoteFrom')!r}")
        six = next((n for n in ns if int(n.get("page", 0)) == 6), {})
        txt = str(six.get("text", ""))
        r["03"] = ("三件事各加一个负责人" in txt and "名字先留空，用【待定】占位" in txt, f"第 6 页内容：{txt!r}")
        same = [f for f in ("report.html", "script.md") if (out / f).read_bytes() == (original / f).read_bytes()]
        r["04"] = (len(same) == 2, f"与原件一致：{same}")
    return r


def grade_assertion(text: str, automatic, manual: dict) -> dict:
    """人工判定优先。缺证和无效判分都不算已判失败，更不能把字符串 "false" 当作通过。"""
    method, status, evidence = "manual", "pending", "待判分"
    if text in manual:
        item = manual[text]
        note = item.get("evidence") if isinstance(item, dict) else None
        if isinstance(note, str) and note.strip():
            if item.get("status") == "unavailable":
                status, evidence = "unavailable", note
            elif "status" not in item and type(item.get("passed")) is bool:
                status, evidence = ("pass" if item["passed"] else "fail"), "[人工] " + note
    elif automatic is not None:
        passed, note = automatic
        method, evidence = "auto", "[自动] " + note
        status = "unavailable" if passed is None else "pass" if passed else "fail"
    return {"text": text, "passed": status == "pass", "evidence": evidence, "method": method, "status": status}


def execution_of(run: Path, has_outputs: bool) -> dict:
    path = run / "execution.json"
    if not path.exists():
        if has_outputs:
            return {"status": "outputs_only", "evidence": "仅核对已有产物，缺少本轮执行记录"}
        return {"status": "not_run", "evidence": "无执行记录和输出，待运行或补证"}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        record = None
    if isinstance(record, dict) and record.get("status") in ("executed", "unavailable", "not_run"):
        if isinstance(record.get("evidence"), str) and record["evidence"].strip():
            return record
    return {"status": "unavailable", "evidence": "请核对 execution.json 的状态和执行依据"}


def grade_outputs(case: str, run: Path, assertions: list[str]) -> list[dict]:
    got = auto(case, run / "outputs", EVALS / case / "files")
    # 断言顺序可能改变。按本轮原文与对应编号的判分标准匹配，未知断言留给判分人。
    automatic = {}
    for rubric in (EVALS / case / "graders").glob("*.md"):
        key = rubric.name.split("-", 1)[0]
        if key in got:
            text = rubric.read_text(encoding="utf-8").split("---\n", 2)[-1].strip()
            automatic[text] = got[key]
    path = run / "manual.json"
    manual = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(manual, dict):
        raise ValueError("manual.json")
    return [grade_assertion(text, automatic.get(text.strip()), manual) for text in assertions]


def grade_run(case: str, run: Path, assertions: list[str]) -> dict:
    has_outputs = any(p.is_file() for p in (run / "outputs").rglob("*"))
    execution = execution_of(run, has_outputs)
    reason, status = execution["evidence"], execution["status"]
    if status in ("executed", "outputs_only"):
        if not has_outputs:
            reason, status = "缺少 outputs，待补交本轮输出", "unavailable"
        else:
            try:
                exps = grade_outputs(case, run, assertions)
            except (ValueError, OSError, TypeError) as exc:
                reason, status = f"无法判分（{type(exc).__name__}），请核对本轮输出与判分文件", "unavailable"
    if status in ("not_run", "unavailable"):
        exps = [
            {"text": text, "passed": False, "evidence": reason, "method": "none", "status": status}
            for text in assertions
        ]
    passed = sum(e["passed"] for e in exps)
    return {
        "execution": execution,
        "expectations": exps,
        "summary": {
            "passed": passed,
            "failed": sum(e["status"] == "fail" for e in exps),
            "pending": sum(e["status"] == "pending" for e in exps),
            "unavailable": sum(e["status"] == "unavailable" for e in exps),
            "not_run": sum(e["status"] == "not_run" for e in exps),
            "total": len(exps),
            "pass_rate": round(passed / len(exps), 2) if exps else 0,
        },
    }


def main() -> int:
    it = Path(sys.argv[1])
    cases = sorted(p for p in it.iterdir() if (p / "eval_metadata.json").is_file())
    if not cases:
        print("not_run 无 eval_metadata.json，待提供本轮评测范围")
    for case_dir in cases:
        meta = json.loads((case_dir / "eval_metadata.json").read_text(encoding="utf-8"))
        markers = ("execution.json", "outputs", "grading.json", "manual.json")
        runs = sorted(p for p in case_dir.iterdir() if p.is_dir() and any((p / name).exists() for name in markers))
        if not runs:
            print(f"{case_dir.name} not_run 待执行评测或提供运行目录")
        for run in runs:
            grading = grade_run(case_dir.name, run, meta["assertions"])
            (run / "grading.json").write_text(json.dumps(grading, ensure_ascii=False, indent=2), encoding="utf-8")
            summary = grading["summary"]
            print(f"{case_dir.name}/{run.name} {grading['execution']['status']} {summary['passed']}/{summary['total']}")
            for e in grading["expectations"]:
                print(f"   {e['status']} {e['text'][:40]}… {e['evidence'][:110]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

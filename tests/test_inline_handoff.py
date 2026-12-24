"""#244 批注栏「添加并交给 Agent 改稿」的服务层幂等、词典与前端状态测试。

三处接缝：
1. 服务层 handoff_submit 与 POST /api/handoff：同一 submitId 重试不重复成批、合并保留原范围、响应带 openCount。
2. 词典：viewer.addHand.* 中英齐全，占位符与复数分支一致。
3. 前端：用 Node 执行 viewer_template.html 里的真实代码（补传队列、addNote、直交段），只把 DOM、存储和网络
   换成桩，验证条数口径、不可提交环境、保存失败不交出、交接失败可重试、防连点与全屏反馈。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
TEMPLATE = SCRIPTS / "viewer_template.html"
FIXTURE = ROOT / "fixtures" / "sample"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

import host_isolation  # noqa: E402

host_isolation.require_for_module(__name__)
_IMPORT_HOME = tempfile.TemporaryDirectory(prefix="ae-inline-import-")
os.environ["AE_HOME"] = _IMPORT_HOME.name

import build_viewer  # noqa: E402
import i18n  # noqa: E402
import notes_store as store  # noqa: E402
import serve  # noqa: E402
import wakeup  # noqa: E402
import word_context  # noqa: E402

INLINE_HANDOFF_KEYS = {
    "viewer.addHand.btn": False,
    "viewer.addHand.btnTitle": False,
    "viewer.addHand.fileTitle": False,
    "viewer.addHand.working": False,
    "viewer.addHand.retryBtn": False,
    "viewer.addHand.countTotal": True,
    "viewer.addHand.countExisting": True,
    "viewer.addHand.result": True,
    "viewer.addHand.resultMerged": True,
    "viewer.addHand.saveFailed": False,
    "viewer.addHand.savedNotSubmitted": False,
    "viewer.addHand.unavailable.file": False,
    "viewer.addHand.queuedOffline": True,
    "viewer.addHand.queuedMismatch": True,
    "viewer.addHand.unavailable.stopped": False,
    "viewer.addHand.unavailable.legacy": False,
    "viewer.addHand.unavailable.receiver": False,
    "viewer.addHand.unavailable.fullCheckOld": False,
    "viewer.addHand.focusStatusTitle": False,
    "viewer.addHand.networkError": False,
}

HARNESS = r"""
const APP="annotation-everything",RID="0123456789abcdef",NS="synthetic",NAME="合成审阅",OVERVIEW_HOME=null;
let FILE=false,VIDEO=false,DOCX=false,PPTX=false,PRIVATE=false;
let mode="server",rev=1,busy=0,saveFailures=0,stopServiceSupported=true,stopSnapshot=null;
let P=[{n:1,key:"p1",title:"封面",stable:true},{n:2,key:"p2",title:"指标",stable:true},{n:3,key:"p3",title:"结论",stable:true}],i=0;
let notes=[],flight=new Set(),hand=null,handQueued=false,handPickSel=null;
let receiver={harness:"codex",sessionId:"synthetic-session",bindingId:"bind-1",state:"waiting",adapter:"wait"};
let srvNoDocx=false,srvNoPptx=false,srvNoVideo=false,srvNoFullCheck=false,srvNoInline=false;
let quote="",quoteFrom="",quotePair=null,quoteDocx=null,quotePptx=null,pendingPin=null,pendingRegion=null,styleOn=false;
let pptxSel=[],pptxPageOn=false,videoDraft=null,videoPendingMark=null,videoRangeStart=null,drafts={};
let focusMode=false,focusComposer=false,batchesOpened=0;
const MAX_FAILS=3;
const K={notes:"ae.test.notes",pending:"ae.test.queue",failed:"ae.test.failed",rejected:"ae.test.rejected",drafts:"ae.test.drafts"};
const HOPT="ae.test.handOpts";
const navigator={locks:null};
let _id=0;const newId=()=>"id"+(++_id);

const storeMap=new Map();
const LS={get(k,d){return storeMap.has(k)?JSON.parse(JSON.stringify(storeMap.get(k))):d;},
  set(k,v){storeMap.set(k,JSON.parse(JSON.stringify(v)));return true;},del(k){storeMap.delete(k);}};
const SS={set(){},get(k,d){return d;}};
const els=new Map();
function makeEl(){const classes=new Set(),attrs={};return{value:"",textContent:"",title:"",hidden:false,disabled:false,style:{},dataset:{},
  setAttribute(k,v){attrs[k]=String(v);},getAttribute(k){return attrs[k]??null;},
  classList:{add(...xs){xs.forEach(x=>classes.add(x));},remove(...xs){xs.forEach(x=>classes.delete(x));},
    toggle(x,on){if(on===undefined){classes.has(x)?classes.delete(x):classes.add(x);}else if(on)classes.add(x);else classes.delete(x);},
    contains(x){return classes.has(x);}}};}
const $=id=>{if(!els.has(id))els.set(id,makeEl());return els.get(id);};

const toasts=[];const toast=(t,ms)=>toasts.push(String(t));
const autoGrow=()=>{},showQuote=()=>{},updatePptxChip=()=>{},pptxPaintSelection=()=>{},drawPins=()=>{},pptxSlide=()=>null,fit=()=>{};
const videoUpdateRange=()=>{},videoDrawMarks=()=>{},videoDraftAt=()=>null,videoLocText=()=>"",docxMarkAnchor=()=>null,pptxAnchor=()=>null,pptxTargetOf=e=>e;
const pointAnchor=p=>"pin("+p.x+","+p.y+")",regionAnchor=r=>"region("+r.x+","+r.y+")",unH=t=>String(t??"");
const docxBlocked=()=>!!DOCX&&mode==="server"&&srvNoDocx,pptxBlocked=()=>!!PPTX&&mode==="server"&&srvNoPptx,videoBlocked=()=>!!VIDEO&&mode==="server"&&srvNoVideo;
const docxBlockToast=()=>toasts.push("docx-blocked"),pptxBlockToast=()=>toasts.push("pptx-blocked"),videoBlockToast=()=>toasts.push("video-blocked");
const sameReview=d=>!!d&&d.app===APP&&d.reviewId===RID&&Array.isArray(d.notes);
const setDoc=d=>{notes=d.notes.map(x=>({...x}));rev=d.rev;};
const mirror=()=>{};
const updateStyleChip=()=>{if(typeof renderAddHand==="function")renderAddHand();};
const updateCounts=()=>{if(typeof renderAddHand==="function")renderAddHand();};
const refreshList=()=>{updateCounts();};
const updateMode=()=>{},renderHand=()=>{if(typeof renderAddHand==="function")renderAddHand();};
const renderDocxBlock=()=>{},renderPptxBlock=()=>{},renderVideoBlock=()=>{},saveHandSelection=()=>{},supportsVideoHandoff=()=>false;
const receiverText=r=>(r&&r.state)||"";
const setHand=h=>{if(!h)return;hand=h;flight=new Set(Array.isArray(h.inFlightIds)?h.inFlightIds:[]);syncAddHand(h.latest);};
const openComposer=()=>{if(focusMode)focusComposer=true;};
const closeComposer=()=>{focusComposer=false;};
const openBatches=()=>{batchesOpened++;};

// 合成的本地服务：按页面发送的顺序记录请求，可按接口注入失败
const server={notes:[],items:[],seq:0,rev:1,fail:{notes:null,handoff:null},calls:[],
  features:["notes","handoff","marks","stages","full-check","selective-handoff","inline-handoff"]};
const seedNote=n=>{notes.push({...n});server.notes.push({...n});};   // 页面和服务里都已存在的批注
const doc=()=>({app:APP,reviewId:RID,rev:server.rev,notes:server.notes});
const handoffState=()=>{const latest=server.items[server.items.length-1]||null;
  return {latest:latest?{...latest}:null,total:server.items.length,
    inFlightIds:server.items.filter(b=>["pending","claimed","review","reviewing"].includes(b.status)).flatMap(b=>b.openIds),open:[]};};
function failWith(f){if(f.times!==undefined&&--f.times<=0)server.fail[f.target]=null;
  throw Object.assign(new Error(f.message),{status:f.status,code:f.code||"bad-request"});}
const api=async(method,path,body)=>{
  server.calls.push({method,path,body:body===undefined?null:JSON.parse(JSON.stringify(body))});
  if(method==="GET"&&path==="/api/notes")return {...doc(),features:server.features,
    handoff:handoffState(),receiver};
  if(method==="POST"&&path==="/api/notes"){
    if(server.fail.notes)failWith(server.fail.notes);
    if(!server.notes.some(n=>n.id===body.id))server.notes.push(JSON.parse(JSON.stringify(body)));
    server.rev++;return {doc:doc(),note:body};}
  if(method==="POST"&&path==="/api/handoff"){
    if(server.fail.handoff)failWith(server.fail.handoff);
    if(server.receipt)return {doc:doc(),handoff:handoffState(),seq:1,status:"pending",openCount:2,...server.receipt};
    const latest=server.items[server.items.length-1];let item,merged=false;
    if(latest&&latest.status==="pending"){item=latest;merged=true;}
    else{item={seq:++server.seq,status:"pending"};server.items.push(item);}
    Object.assign(item,{openIds:body.noteIds.slice(),openCount:body.noteIds.length,target:body.target,fullCheck:body.fullCheck===true});
    server.rev++;
    return {doc:doc(),handoff:handoffState(),merged,seq:item.seq,openCount:item.openCount,status:item.status,acceptedFullCheck:item.fullCheck};}
  throw Object.assign(new Error("no api"),{status:404,code:"no-api"});};
const getNotes=async()=>await api("GET","/api/notes");
const writes=()=>server.calls.filter(c=>c.method!=="GET");
const applyServer=d=>{if(d.rev!==rev)setDoc(d);};
"""


def _http_json(port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, json.loads(raw) if raw else {}
    finally:
        conn.close()


def _run_inline_js(setup: str, expression: str) -> object:
    """在 Node 里执行 viewer_template.html 的真实代码；只有 DOM、存储、网络与整页重画是桩。"""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("需要 node 才能执行 viewer_template.html 前端函数")
    source = TEMPLATE.read_text(encoding="utf-8")

    def between(start: str, end: str) -> str:
        a = source.index(start)
        return source[a : source.index(end, a)]

    def line(pattern: str) -> str:
        match = re.search(pattern, source, re.M)
        assert match, f"viewer_template.html 里找不到 {pattern}"
        return match.group(0)

    start_marker = "// ---------- 批注栏直接添加并交给 Agent 改稿 ----------"
    end_marker = "// ---------- 批注栏直接提交结束 ----------"
    # 补传队列（applyLocal → resync）里有恢复输入框、保存被拒与直交的挂钩，整段取真实代码
    queue = between("function applyLocal(op){", "// 总览和命令行通过目标服务请求保存回执。").replace(
        "__FULL_CHECK_COMPAT__", json.dumps("【本批提交选项】" + store.FULL_CHECK_TEXT, ensure_ascii=False)
    )
    real = [
        between("const missingKeys=[];", "function targetLabel("),
    ]
    # 桩先于页面代码定义（直交段在顶层就给按钮挂事件）；页面函数只在调用时才用到这些名字
    real += [
        line(r"^const escH=.*$"),
        line(r"^const parseSkills=.*$"),
        line(r"^const hasFeature=.*$"),
        line(r"^function supportsInlineHandoff\(d\).*$"),
        line(r"^const BATCH_STATUS=.*$"),
        line(r"^const batchStatus=.*$"),
        line(r"^const nowIso=.*$"),
        line(r"^const curScope=.*$"),
        line(r"^const STYLE_EXPORT=.*$"),
        line(r"^function editOf\(x\).*?$"),
        queue,
        between("function addNote(quiet){", '$("bottomPanel").addEventListener("click"'),
        between(start_marker, end_marker),
    ]
    program = "\n".join(
        [
            "(async()=>{",
            "const CATALOGS="
            + json.dumps({lang: i18n.load_catalog(lang)["messages"] for lang in i18n.SUPPORTED}, ensure_ascii=False)
            + ";let uiLocale='zh-CN';",
            *real[:1],
            HARNESS,
            *real[1:],
            setup,
            "console.log(JSON.stringify(await (async()=>{" + expression + "})()));",
            "})().catch(e=>{console.error(e);process.exitCode=1});",
        ]
    )
    with tempfile.TemporaryDirectory(prefix="ae-inline-js-") as tmp:
        script = Path(tmp) / "run.js"
        script.write_text(program, encoding="utf-8")
        proc = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    if proc.returncode:
        raise AssertionError(f"Node 执行失败:\n{proc.stderr[-3000:]}\nstdout:\n{proc.stdout[-2000:]}")
    return json.loads(proc.stdout)


class InlineHandoffCatalogTests(unittest.TestCase):
    def test_inline_handoff_keys_present_with_matching_placeholders_and_plurals(self):
        zh = i18n.load_catalog("zh-CN")["messages"]
        en = i18n.load_catalog("en")["messages"]
        for key, has_plural in INLINE_HANDOFF_KEYS.items():
            self.assertIn(key, zh, f"zh-CN 缺少 {key}")
            self.assertIn(key, en, f"en 缺少 {key}")
            self.assertEqual(i18n.placeholders(zh[key]), i18n.placeholders(en[key]), f"{key} 占位符不一致")
            if has_plural:
                self.assertIn(f"{key}.one", en, f"en 缺少复数分支 {key}.one")
                self.assertIn(f"{key}.other", en, f"en 缺少复数分支 {key}.other")
                self.assertNotIn(f"{key}.one", zh, f"zh-CN 不应包含 {key}.one")
                self.assertNotIn(f"{key}.other", zh, f"zh-CN 不应包含 {key}.other")

    def test_every_add_hand_message_in_the_catalog_is_pinned_by_this_module(self):
        """页面用到的 viewer.addHand.* 都在这里登记，防止词典里留下没人用的键或漏掉占位符。"""
        used = {
            k
            for k in re.findall(r'"(viewer\.addHand\.[A-Za-z]+(?:\.[A-Za-z]+)?)"', TEMPLATE.read_text(encoding="utf-8"))
        }
        used |= {
            "viewer.addHand.unavailable." + problem
            for problem in ("file", "stopped", "legacy", "receiver", "fullCheckOld")
        }
        self.assertEqual(used, set(INLINE_HANDOFF_KEYS))
        keys = {k for k in i18n.load_catalog("en")["messages"] if k.startswith("viewer.addHand.")}
        bases = {k for k in keys if not k.endswith((".one", ".other"))}
        # unreferenced.* 只是用来把复数分支归并到基键：分支的基键必须都在登记表里
        self.assertEqual(bases, set(INLINE_HANDOFF_KEYS))
        self.assertEqual(
            {k.rsplit(".", 1)[0] for k in keys - bases}, {k for k, plural in INLINE_HANDOFF_KEYS.items() if plural}
        )


class InlineHandoffBackendTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ae-inline-handoff-")
        self.addCleanup(self._tmp.cleanup)
        self.old_home = os.environ.get("AE_HOME")
        os.environ["AE_HOME"] = str(Path(self._tmp.name) / "home")
        self.addCleanup(self._restore_home)
        self.review = Path(self._tmp.name) / "review"
        build_viewer.build(FIXTURE / "report.html", FIXTURE / "script.md", self.review, no_scan_skills=True)

    def _restore_home(self):
        if self.old_home is None:
            os.environ.pop("AE_HOME", None)
        else:
            os.environ["AE_HOME"] = self.old_home

    def test_submit_id_retry_stays_on_same_batch_even_across_word_batch_and_claim(self):
        for page in (1, 2, 3):
            store.add(self.review, {"page": page, "target": "报告", "text": f"第 {page} 页修改"})

        _doc, first, merged1 = store.handoff_submit(self.review, "", submit_id="inline-retry-1")
        self.assertFalse(merged1)
        self.assertEqual((first["seq"], first["openCount"]), (1, 3))

        # 同 submitId 在待接收状态下重试：落回第 1 批
        _doc, retry_pending, merged2 = store.handoff_submit(self.review, "", submit_id="inline-retry-1")
        self.assertTrue(merged2)
        self.assertEqual((retry_pending["seq"], retry_pending["openCount"]), (1, 3))

        # 插入一个 Word 批次后，第 1 批不再是最新批次；同 submitId 重试仍应落回第 1 批
        binding = wakeup.bind_wait(self.review, "Codex", "synthetic-session")["bindingId"]
        para = {
            "n": 1,
            "paraId": "1A000001",
            "digest": hashlib.sha256("示例段落".encode()).hexdigest(),
            "original": "示例段落",
            "current": "示例段落",
            "revisions": [],
            "threads": [],
        }
        self.assertEqual(word_context.submit(self.review, binding, "a" * 64, [para], "word-between-1", lambda: None), 2)
        _doc, retry_after_word, merged3 = store.handoff_submit(self.review, "", submit_id="inline-retry-1")
        self.assertTrue(merged3)
        self.assertEqual(retry_after_word["seq"], 1)
        self.assertEqual(len(store.handoff_load(self.review)["items"]), 2)

        # 第 1 批被认领后：同 submitId 重试原样返回，不新建批次
        store.handoff_claim(self.review, seq=1, by="synthetic-agent")
        _doc, retry_claimed, merged4 = store.handoff_submit(self.review, "", submit_id="inline-retry-1")
        self.assertTrue(merged4)
        self.assertEqual((retry_claimed["seq"], retry_claimed["status"]), (1, "claimed"))
        self.assertEqual(len(store.handoff_load(self.review)["items"]), 2)

    def test_selected_submit_into_pending_batch_keeps_earlier_notes_and_excludes_in_flight(self):
        _, n1 = store.add(self.review, {"page": 1, "target": "报告", "text": "第一条"})
        _, n2 = store.add(self.review, {"page": 2, "target": "报告", "text": "第二条"})
        _, first, merged = store.handoff_submit(self.review, "", note_ids=[n1["id"]], submit_id="sub-1")
        self.assertEqual((merged, first["openIds"]), (False, [n1["id"]]))

        # 第 1 批还在等待接收：带着 n2 再交一次应并入第 1 批，且不丢掉已在里面的 n1
        _, merged_batch, merged = store.handoff_submit(self.review, "", note_ids=[n2["id"]], submit_id="sub-2")
        self.assertTrue(merged)
        self.assertEqual(
            (merged_batch["seq"], merged_batch["openIds"], merged_batch["openCount"]), (1, [n1["id"], n2["id"]], 2)
        )

        # 第 1 批被认领后 n1、n2 在途：显式范围的新提交只含新批注，不把在途的再带一遍
        for key in ("sub-1", "sub-2"):
            _, replay, _ = store.handoff_submit(self.review, "", note_ids=[n2["id"]], submit_id=key)
            self.assertEqual(replay["openIds"], [n1["id"], n2["id"]])
        store.handoff_claim(self.review, seq=1, by="synthetic-agent")
        _, n3 = store.add(self.review, {"page": 3, "target": "报告", "text": "第三条"})
        _, second, merged = store.handoff_submit(self.review, "", note_ids=[n1["id"], n3["id"]], submit_id="sub-3")
        self.assertEqual((merged, second["seq"], second["openIds"]), (False, 2, [n3["id"]]))
        claimed = store.handoff_claim(self.review, seq=2, by="synthetic-agent")
        self.assertEqual(claimed["openIds"], [n3["id"]])

    def test_agent_receives_three_once_after_earlier_analysis(self):
        import analysis_store

        def cli(command, *args):
            return subprocess.run(
                [sys.executable, str(SCRIPTS / "notes.py"), command, str(self.review), *args],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout

        def add(page):
            return store.add(self.review, {"page": page, "target": "报告", "text": f"第 {page} 页意见"})[1]["id"]

        first = add(1)
        store.handoff_submit(self.review, note_ids=[first], submit_id="first")
        self.assertEqual(json.loads(cli("claim"))["noteIds"], [first])
        ids = [add(2), add(3)]
        analysis, seq = analysis_store.start(self.review, add(3), by="page")
        ids.append(add(4))
        store.handoff_submit(self.review, note_ids=ids, submit_id="second")
        cli("resolve", first, "--seq", "1", "--note", "合成改稿完成")
        cli("done", "--seq", "1", "--summary", "第 1 批合成改稿完成")
        claimed = analysis_store.claim(self.review, by="Synthetic", seq=seq)
        analysis_store.writeback(self.review, analysis["id"], seq, claimed["baseRev"], [], by="Synthetic")
        batch = json.loads(cli("claim"))
        self.assertEqual((batch["seq"], batch["noteIds"]), (2, ids))

    def start_service(self):
        httpd = serve.ReviewServer(self.review, 0, log_to_file=False, locale="zh-CN")
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thread.join(timeout=5)))
        return httpd.port

    def test_inline_append_preserves_pending_instructions_and_permissions_in_both_directions(self):
        port = self.start_service()
        for check in (True, False):
            with self.subTest(full_check=check):
                _, first = store.add(self.review, {"page": 1, "text": "已有意见"})
                original = {
                    "message": "请先核对图注",
                    "target": "review" if check else "final",
                    "fullCheck": check,
                    "allowSubagents": not check,
                }
                status, pending = _http_json(port, "POST", "/api/handoff", original)
                self.assertEqual(status, 200)
                _, added = store.add(self.review, {"page": 2, "text": "另一浏览器追加"})
                append = {
                    "noteIds": [added["id"]],
                    "submitId": f"append-{check}",
                    "message": "",
                    "target": "final" if check else "review",
                    "fullCheck": not check,
                    "allowSubagents": check,
                }
                status, result = _http_json(port, "POST", "/api/handoff", append)
                self.assertEqual((status, result["merged"], result["seq"]), (200, True, pending["seq"]))
                self.assertEqual(result["acceptedFullCheck"], check)
                self.assertEqual(result["acceptedSubmitId"], append["submitId"])
                claimed = store.handoff_claim(self.review, seq=result["seq"], by="synthetic-agent")
                self.assertIn(first["id"], claimed["openIds"])
                self.assertIn(added["id"], claimed["openIds"])
                self.assertEqual(claimed["userMessage"], original["message"])
                self.assertEqual(claimed["message"], pending["handoff"]["latest"]["message"])
                for key in ("target", "allowSubagents", "fullCheck"):
                    self.assertEqual(claimed[key], original[key])

    def test_http_replay_confirms_original_id_after_other_operations_change_the_batch(self):
        port = self.start_service()
        _, first = store.add(self.review, {"page": 1, "text": "第一条"})
        body = {"noteIds": [first["id"]], "submitId": "lost-response", "fullCheck": False}
        status, sent = _http_json(port, "POST", "/api/handoff", body)
        self.assertEqual(status, 200)
        self.assertIn("inline-handoff", sent["doc"]["features"])
        _, second = store.add(self.review, {"page": 2, "text": "另一条"})
        store.handoff_submit(self.review, note_ids=[second["id"]], submit_id="later")
        store.handoff_submit(self.review, "弹窗明确更改要求", full_check=True)
        before = store.handoff_load(self.review)
        status, replay = _http_json(port, "POST", "/api/handoff", body)
        self.assertEqual((status, replay["seq"], replay["merged"], replay["openCount"]), (200, sent["seq"], True, 2))
        self.assertEqual(replay["acceptedSubmitId"], "lost-response")
        self.assertTrue(replay["acceptedFullCheck"])
        self.assertEqual(replay["handoff"]["latest"]["submitId"], "later")
        self.assertEqual(store.handoff_load(self.review), before)

    def test_http_handoff_returns_open_count_and_retry_response_names_the_same_batch(self):
        ids = [
            store.add(self.review, {"page": page, "target": "报告", "text": f"第 {page} 页意见"})[1]["id"]
            for page in (1, 2)
        ]
        port = self.start_service()

        body = {"message": "", "target": "final", "allowSubagents": False, "submitId": "http-sub-1", "noteIds": ids}
        status, first = _http_json(port, "POST", "/api/handoff", body)
        self.assertEqual(status, 200)
        self.assertEqual(
            {k: first[k] for k in ("seq", "openCount", "status", "merged", "acceptedFullCheck")},
            {"seq": 1, "openCount": 2, "status": "pending", "merged": False, "acceptedFullCheck": False},
        )
        status, again = _http_json(port, "POST", "/api/handoff", body)
        self.assertEqual((status, again["seq"], again["openCount"], again["merged"]), (200, 1, 2, True))
        self.assertEqual(len(store.handoff_load(self.review)["items"]), 1)


class InlineHandoffFrontendTests(unittest.TestCase):
    """执行页面真实代码：条数口径、两阶段提交、失败与重试。"""

    def test_count_preview_excludes_held_resolved_drafted_and_in_flight(self):
        result = _run_inline_js(
            """
            notes=[{id:"n1",page:1,status:"open",text:"第一页"},{id:"n2",page:2,status:"open",text:"第二页"},
              {id:"n_held",page:2,status:"held",hold:"分析中",text:"搁住"},{id:"n_done",page:2,status:"resolved",text:"已处理"},
              {id:"n_draft",page:2,status:"drafted",text:"待复核"},{id:"n_fly",page:1,status:"open",text:"在途"}];
            flight=new Set(["n_fly"]);
            """,
            """
            renderAddHand();
            const empty={hidden:$("addHandCount").hidden,text:$("addHandCount").textContent};
            $("ntext").value="第三页意见";renderAddHand();
            const typing={hidden:$("addHandCount").hidden,text:$("addHandCount").textContent};
            return {empty,typing,ready:readyNotesForHandoff().map(x=>x.id)};
            """,
        )
        self.assertEqual(result["ready"], ["n1", "n2"])
        self.assertEqual(result["empty"], {"hidden": False, "text": "已有 2 条待提交"})
        self.assertEqual(result["typing"], {"hidden": False, "text": "共 3 条"})

    def test_count_preview_hides_without_anything_to_hand_and_follows_style_only_note(self):
        result = _run_inline_js(
            "",
            """
            $("ntext").value="   ";renderAddHand();
            const blank={hidden:$("addHandCount").hidden};
            styleOn=true;updateStyleChip();
            const styleOnly={hidden:$("addHandCount").hidden,text:$("addHandCount").textContent};
            return {blank,styleOnly};
            """,
        )
        self.assertTrue(result["blank"]["hidden"])
        self.assertEqual(result["styleOnly"], {"hidden": False, "text": "共 1 条"})

    def test_video_review_hides_the_inline_handoff_and_never_submits(self):
        result = _run_inline_js(
            'VIDEO=true;$("ntext").value="视频意见";',
            """
            renderAddHand();addAndHand();
            return {group:$("addHandGroup").hidden,count:$("addHandCount").hidden,calls:writes().length,notes:notes.length};
            """,
        )
        self.assertEqual(result, {"group": True, "count": True, "calls": 0, "notes": 0})

    def test_single_and_cross_page_submit_keeps_fields_options_page_and_focus(self):
        result = _run_inline_js(
            """
            LS.set(HOPT,{target:"review",sub:true,fullCheck:true});
            seedNote({id:"p1",page:1,status:"open",text:"一页意见"});seedNote({id:"p2",page:2,status:"open",text:"二页意见"});
            notes.push({id:"p_held",page:2,status:"held",hold:"分析中",text:"搁住意见"});
            i=2;focusMode=true;focusComposer=true;
            $("ntarget").value="讲稿";quote="引用原句";quoteFrom="讲稿";pendingPin={x:25,y:40};
            $("nskills").value="copy-editing, humanizer-zh";$("ntext").value="第三页新意见";
            renderAddHand();
            const preview=$("addHandCount").textContent;
            """,
            """
            addAndHand();await flush();
            const paths=writes().map(c=>c.path),added=writes()[0].body,sent=writes()[1].body;
            setHand({latest:{seq:1,status:"claimed",openCount:3},total:1,inFlightIds:sent.noteIds});
            $("focusHandStatus").onclick();
            return {paths,added,sent,preview,addHand,focusMode,focusComposer,page:i,ntext:$("ntext").value,skills:$("nskills").value,
              pillHidden:$("focusHandStatus").hidden,pillText:$("focusHandStatus").textContent,feedback:$("addHandFeedbackText").textContent,
              retryHidden:$("addHandRetryBtn").hidden,batchesOpened,queued:pend.get().length,batch:server.items[0]};
            """,
        )
        self.assertEqual(result["paths"], ["/api/notes", "/api/handoff"])
        self.assertEqual(result["preview"], "共 3 条")
        added = result["added"]
        self.assertEqual(
            {
                k: added[k]
                for k in ("page", "key", "title", "target", "text", "quote", "quoteFrom", "pin", "status", "skills")
            },
            {
                "page": 3,
                "key": "p3",
                "title": "结论",
                "target": "讲稿",
                "text": "第三页新意见",
                "quote": "引用原句",
                "quoteFrom": "讲稿",
                "pin": {"x": 25, "y": 40},
                "status": "open",
                "skills": ["copy-editing", "humanizer-zh"],
            },
            "直交保存的批注与单独添加时字段相同",
        )
        self.assertEqual(added["anchor"], "pin(25,40)")
        sent = result["sent"]
        self.assertEqual(
            {
                k: sent[k]
                for k in ("noteIds", "target", "allowSubagents", "fullCheck", "receiverBindingId", "userMessage")
            },
            {
                "noteIds": ["p1", "p2", added["id"]],
                "target": "review",
                "allowSubagents": True,
                "fullCheck": True,
                "receiverBindingId": "bind-1",
                "userMessage": "",
            },
        )
        self.assertTrue(sent["submitId"])
        self.assertNotIn("dependsOn", sent, "页面内部用的依赖标记不发给服务")
        self.assertEqual(
            (result["focusMode"], result["focusComposer"], result["page"], result["ntext"], result["skills"]),
            (True, False, 2, "", ""),
        )
        zh = i18n.load_catalog("zh-CN")["messages"]
        self.assertEqual(
            result["pillText"],
            zh["viewer.addHand.result"].format(seq=1, count=3, status=zh["viewer.batch.status.claimed"]),
            "全屏底部提示条随轮询显示这一批的实际状态",
        )
        self.assertEqual(result["feedback"], result["pillText"])
        self.assertFalse(result["pillHidden"])
        self.assertTrue(result["retryHidden"])
        self.assertEqual(
            (result["queued"], result["batchesOpened"], result["batch"]["openIds"]), (0, 1, sent["noteIds"])
        )

    def test_empty_input_never_hands_off_earlier_annotations(self):
        result = _run_inline_js(
            'notes=[{id:"p1",page:1,status:"open",text:"之前攒的"}];focusMode=true;focusComposer=true;',
            """
            addAndHand();await flush();
            return {calls:writes().length,focusComposer,addHand,toasts};
            """,
        )
        self.assertEqual(result["calls"], 0)
        self.assertTrue(result["focusComposer"])
        self.assertIsNone(result["addHand"])
        self.assertEqual(result["toasts"], [i18n.load_catalog("zh-CN")["messages"]["viewer.writeFirst"]])

    def test_rejected_save_restores_the_input_and_hands_off_nothing(self):
        result = _run_inline_js(
            """
            seedNote({id:"p1",page:1,status:"open",text:"之前攒的"});i=1;focusMode=true;focusComposer=true;
            $("ntext").value="这条保存被拒";$("nskills").value="copy-editing";$("ntarget").value="讲稿";
            quote="保留引用";quoteFrom="报告";pendingRegion={x:10,y:20,w:30,h:40};
            server.fail.notes={status:400,code:"bad-request",message:"批注内容无效"};
            """,
            """
            addAndHand();await flush();
            const outcome={paths:writes().map(c=>c.path),ntext:$("ntext").value,skills:$("nskills").value,target:$("ntarget").value,
              quote,region:pendingRegion,focusComposer,addHand,feedback:$("addHandFeedbackText").textContent,
              retryHidden:$("addHandRetryBtn").hidden,queued:pend.get().length,batches:server.items.length,unsaved:failed.get().length};
            server.fail.notes=null;addAndHand();await flush();
            return {outcome,retried:writes().map(c=>c.path),notes:notes.length,batches:server.items.map(b=>b.openIds),addHand};
            """,
        )
        outcome = result["outcome"]
        self.assertEqual(outcome["paths"], ["/api/notes"], "保存被拒后不再发提交")
        self.assertEqual(
            (
                outcome["ntext"],
                outcome["skills"],
                outcome["target"],
                outcome["quote"],
                outcome["region"],
                outcome["focusComposer"],
            ),
            ("这条保存被拒", "copy-editing", "讲稿", "保留引用", {"x": 10, "y": 20, "w": 30, "h": 40}, True),
            "内容放回输入框，全屏里重新打开输入框",
        )
        self.assertEqual(outcome["addHand"]["kind"], "saveFailed")
        self.assertIn("批注内容无效", outcome["feedback"])
        self.assertIn("之前积累的批注没有交出", outcome["feedback"])
        self.assertTrue(outcome["retryHidden"])
        self.assertEqual((outcome["queued"], outcome["batches"], outcome["unsaved"]), (0, 0, 0))
        self.assertEqual(result["retried"], ["/api/notes", "/api/notes", "/api/handoff"])
        self.assertEqual((result["notes"], result["addHand"]["kind"]), (2, "saved"))
        self.assertEqual(len(result["batches"]), 1)
        self.assertEqual(result["batches"][0][:1], ["p1"])

    def test_rejected_note_stays_queued_until_the_failure_record_is_written(self):
        result = _run_inline_js(
            """
            mode="offline";$("ntext").value="被拒的合成批注";addNote();$("ntext").value="新草稿";
            server.fail.notes={status:400,message:"synthetic rejection"};
            """,
            """
            const write=LS.set;
            LS.set=(key,value)=>key===K.failed?false:write(key,value);
            mode="server";await flush();
            const kept=pend.get();
            LS.set=write;await flush();
            return {kept,queued:pend.get(),failed:failed.get(),draft:$("ntext").value};
            """,
        )
        self.assertEqual(result["kept"][0]["note"]["text"], "被拒的合成批注")
        self.assertEqual(result["queued"], [])
        self.assertEqual([entry["op"] for entry in result["failed"]], result["kept"])
        self.assertEqual(result["draft"], "新草稿")

    def test_save_failing_three_times_hands_off_nothing_and_keeps_the_input(self):
        result = _run_inline_js(
            """
            notes=[{id:"p1",page:1,status:"open",text:"之前攒的"}];$("ntext").value="连续保存失败";
            server.fail.notes={status:500,message:"disk full"};
            """,
            """
            addAndHand();await flush();await flush();await flush();
            return {paths:writes().map(c=>c.path),ntext:$("ntext").value,addHand,queued:pend.get().length,
              batches:server.items.length,unsaved:failed.get().length};
            """,
        )
        self.assertEqual(result["paths"], ["/api/notes"] * 3)
        self.assertEqual(result["ntext"], "连续保存失败")
        self.assertEqual(result["addHand"]["kind"], "saveFailed")
        self.assertEqual((result["queued"], result["batches"]), (0, 0))
        self.assertEqual(result["unsaved"], 0, "内容已放回输入框，不再进「未能保存」")

    def test_rejected_handoff_offers_retry_with_the_same_submit_id_and_double_click_adds_once(self):
        result = _run_inline_js(
            """
            seedNote({id:"p1",page:1,status:"open",text:"已有意见"});i=1;focusMode=true;focusComposer=true;
            $("ntext").value="第二页新意见";
            server.fail.handoff={status:409,code:"receiver-mismatch",message:"接收方已变更"};
            """,
            """
            addAndHand();addAndHand();await flush();
            const outcome={paths:writes().map(c=>c.path),notes:notes.length,addHand,feedback:$("addHandFeedbackText").textContent,
              pill:$("focusHandStatus").textContent,retryHidden:$("addHandRetryBtn").hidden,batches:server.items.length,
              queued:pend.get().length,unsaved:failed.get().length};
            server.fail.handoff=null;seedNote({id:"later",page:2,status:"open",text:"稍后单独提交"});
            retryAddHand();retryAddHand();await flush();
            const handoffs=writes().filter(c=>c.path==="/api/handoff").map(c=>({submitId:c.body.submitId,noteIds:c.body.noteIds}));
            return {outcome,handoffs,toasts,addHand,retryHidden:$("addHandRetryBtn").hidden,notes:notes.length,batches:server.items.map(b=>b.openIds)};
            """,
        )
        outcome = result["outcome"]
        self.assertEqual(outcome["paths"], ["/api/notes", "/api/handoff"], "连点两次只添加一条")
        self.assertEqual(outcome["notes"], 2)
        self.assertEqual(outcome["addHand"]["kind"], "failed")
        self.assertIn("接收方已变更", outcome["feedback"])
        self.assertIn("已保存", outcome["feedback"])
        self.assertEqual(outcome["pill"], outcome["feedback"])
        self.assertFalse(outcome["retryHidden"])
        self.assertEqual((outcome["batches"], outcome["queued"], outcome["unsaved"]), (0, 0, 0))
        self.assertIn(i18n.load_catalog("zh-CN")["messages"]["viewer.writeFirst"], result["toasts"])

        handoffs = result["handoffs"]
        self.assertEqual(len(handoffs), 2, "重试两次只再排一次提交")
        self.assertEqual(handoffs[0]["submitId"], handoffs[1]["submitId"])
        self.assertEqual(len(handoffs[1]["noteIds"]), 2)
        self.assertEqual(result["addHand"]["kind"], "saved")
        self.assertTrue(result["retryHidden"])
        self.assertEqual(result["notes"], 3)
        self.assertEqual(result["batches"], [handoffs[0]["noteIds"]])
        self.assertNotIn("later", handoffs[1]["noteIds"])

    def test_handoff_failing_three_times_leaves_retry_instead_of_unsaved_list(self):
        result = _run_inline_js(
            '$("ntext").value="服务连续出错";server.fail.handoff={status:500,message:"boom",times:3};',
            """
            addAndHand();await flush();await flush();
            const waiting={addHand,queued:pend.get().length};
            await flush();
            return {waiting,addHand,queued:pend.get().length,unsaved:failed.get().length,retryHidden:$("addHandRetryBtn").hidden,
              paths:writes().map(c=>c.path)};
            """,
        )
        self.assertEqual((result["waiting"]["addHand"]["kind"], result["waiting"]["queued"]), ("queued", 1))
        self.assertEqual(result["addHand"]["kind"], "failed")
        self.assertEqual((result["queued"], result["unsaved"], result["retryHidden"]), (0, 0, False))
        self.assertEqual(result["paths"], ["/api/notes"] + ["/api/handoff"] * 3)

    def test_file_mode_saves_the_annotation_and_explains_why_nothing_was_handed_off(self):
        result = _run_inline_js(
            'FILE=true;mode="file";$("ntext").value="文件模式下的意见";',
            """
            renderAddHand();
            const title=$("addHandBtn").title;
            addAndHand();
            return {title,notes:notes.map(n=>n.text),ntext:$("ntext").value,calls:writes().length,queued:pend.get().length,
              addHand,feedback:$("addHandFeedbackText").textContent,retryHidden:$("addHandRetryBtn").hidden};
            """,
        )
        self.assertEqual(result["notes"], ["文件模式下的意见"])
        self.assertEqual((result["ntext"], result["calls"], result["queued"]), ("", 0, 0))
        self.assertEqual(result["addHand"]["kind"], "unavailable")
        self.assertIn("本地文件模式", result["title"])
        self.assertIn("本地文件模式", result["feedback"])
        self.assertTrue(result["retryHidden"])

    def test_offline_stashes_annotation_and_submission_then_hands_them_off_on_reconnect(self):
        result = _run_inline_js(
            """
            mode="offline";seedNote({id:"p1",page:1,status:"open",text:"已暂存意见"});$("ntext").value="离线新增意见";
            """,
            """
            addAndHand();
            const ops=pend.get(),addOp=ops.find(o=>o.kind==="add"),handOp=ops.find(o=>o.kind==="handoff");
            const stashed={ops:ops.map(o=>o.kind),dependsOn:handOp&&handOp.dependsOn,noteIds:handOp&&handOp.noteIds,addId:addOp&&addOp.note.id,
              feedback:$("addHandFeedbackText").textContent,addHand};
            mode="server";await flush();
            return {stashed,calls:writes().map(c=>c.path),addHand,batches:server.items.map(b=>b.openIds)};
            """,
        )
        stashed = result["stashed"]
        self.assertEqual(stashed["ops"], ["add", "handoff"])
        self.assertEqual(stashed["dependsOn"], stashed["addId"])
        self.assertEqual(stashed["noteIds"], ["p1", stashed["addId"]])
        self.assertIn("共 2 条", stashed["feedback"])
        self.assertEqual(result["calls"], ["/api/notes", "/api/handoff"])
        self.assertEqual(result["addHand"]["kind"], "saved")
        self.assertEqual(result["batches"], [stashed["noteIds"]])

    def test_stopped_review_adds_first_and_retries_after_restart(self):
        result = _run_inline_js(
            'seedNote({id:"p1",page:1,status:"open",text:"已有意见"});stopSnapshot={state:"stopped"};$("ntext").value="停止期间的意见";',
            """
            addAndHand();
            const stopped={calls:writes().length,queued:pend.get().map(o=>o.kind),addHand,feedback:$("addHandFeedbackText").textContent,
              retryHidden:$("addHandRetryBtn").hidden,notes:notes.length};
            stopSnapshot={state:"active"};retryAddHand();await flush();
            return {stopped,calls:writes().map(c=>c.path),addHand,batches:server.items.map(b=>b.openIds),notes:notes.length};
            """,
        )
        stopped = result["stopped"]
        self.assertEqual((stopped["calls"], stopped["queued"], stopped["notes"]), (0, ["add"], 2))
        self.assertEqual(stopped["addHand"]["kind"], "unavailable")
        self.assertIn("已停止", stopped["feedback"])
        self.assertFalse(stopped["retryHidden"])
        self.assertEqual(result["calls"], ["/api/notes", "/api/handoff"])
        self.assertEqual(result["addHand"]["kind"], "saved")
        self.assertEqual(result["batches"], [["p1", result["batches"][0][1]]])
        self.assertEqual(result["notes"], 2)

    def test_selective_video_support_alone_cannot_flush_a_document_handoff(self):
        result = _run_inline_js(
            'mode="offline";server.features=server.features.filter(f=>f!=="inline-handoff");',
            """
            $("ntext").value="离线追加";addAndHand();
            const id=addHand.op.submitId;
            mode="server";await flush();
            const old={paths:writes().map(c=>c.path),kind:addHand.kind,queued:pend.get().length};
            server.features.push("inline-handoff");srvNoInline=false;retryAddHand();await flush();
            return {old,paths:writes().map(c=>c.path),kind:addHand.kind,id,sent:writes().at(-1).body.submitId};
            """,
        )
        self.assertEqual(result["old"], {"paths": ["/api/notes"], "kind": "unavailable", "queued": 0})
        self.assertEqual(result["paths"], ["/api/notes", "/api/handoff"])
        self.assertEqual((result["kind"], result["sent"]), ("saved", result["id"]))

    def test_only_matching_merged_receipt_allows_changed_full_check_and_unblocks_later_saves(self):
        result = _run_inline_js(
            'mode="offline";$("ntext").value="重试交接";addAndHand();$("ntext").value="之后的保存";addNote();',
            """
            const id=addHand.op.submitId;mode="server";
            server.receipt={acceptedFullCheck:true,merged:true,acceptedSubmitId:"unrelated"};
            await flush();const unrelated=pend.get().length;
            server.receipt={acceptedFullCheck:true,merged:false,acceptedSubmitId:id};
            await flush();const fresh=pend.get().length;
            server.receipt={acceptedFullCheck:true,merged:true,acceptedSubmitId:id};
            await flush();
            return {unrelated,fresh,queued:pend.get().length,kind:addHand.kind,saved:server.notes.map(n=>n.text)};
            """,
        )
        self.assertEqual((result["unrelated"], result["fresh"]), (2, 2))
        self.assertEqual((result["queued"], result["kind"]), (0, "saved"))
        self.assertEqual(result["saved"], ["重试交接", "之后的保存"])

    def test_cross_tab_receipts_ignore_stale_attempts_and_poll_can_recover_a_missed_merge(self):
        result = _run_inline_js(
            'mode="offline";$("ntext").value="跨页补传";addAndHand();',
            """
            const {submitId,opId}=addHand.op,result={kind:"saved",seq:1,count:2,status:"pending"};
            receiveAddHandResult(JSON.stringify({submitId:"unrelated",opId,result}));
            receiveAddHandResult(JSON.stringify({submitId,opId:"earlier-attempt",result}));
            const before=addHand.kind;
            pend.set([]);
            setHand({latest:{seq:2,status:"claimed",openCount:3,submitId:"newer",mergedSubmitIds:[submitId]}});
            return {before,addHand};
            """,
        )
        self.assertEqual(result["before"], "queued")
        self.assertEqual(result["addHand"], {"kind": "saved", "seq": 2, "count": 3, "status": "claimed"})

    def test_cross_tab_save_rejection_restores_input_without_queuing_a_missing_id(self):
        result = _run_inline_js(
            'mode="offline";seedNote({id:"old",page:1,status:"open",text:"已有意见"});$("ntext").value="未保存的意见";',
            """
            addAndHand();
            const {submitId,opId,dependsOn}=addHand.op;
            pend.set([]);
            receiveAddHandResult(JSON.stringify({submitId,opId,result:{kind:"saveFailed",reason:"保存被拒"}}));
            const restored=$("ntext").value;
            addAndHand();
            return {restored,dependsOn,ids:addHand.op.noteIds};
            """,
        )
        self.assertEqual(result["restored"], "未保存的意见")
        self.assertEqual(len(result["ids"]), 2)
        self.assertIn("old", result["ids"])
        self.assertNotIn(result["dependsOn"], result["ids"])

    def test_old_service_adds_without_handoff_until_upgraded(self):
        result = _run_inline_js(
            'server.features=server.features.filter(f=>f!=="inline-handoff");srvNoInline=!supportsInlineHandoff(await getNotes());$("ntext").value="旧服务期间的意见";',
            """
            addAndHand();await flush();
            const old={calls:writes().map(c=>c.path),addHand,feedback:$("addHandFeedbackText").textContent,retryHidden:$("addHandRetryBtn").hidden};
            server.features.push("inline-handoff");srvNoInline=!supportsInlineHandoff(await getNotes());retryAddHand();await flush();
            return {old,calls:writes().map(c=>c.path),addHand,batches:server.items.map(b=>b.openIds),notes:notes.length};
            """,
        )
        self.assertEqual(result["old"]["calls"], ["/api/notes"])
        self.assertEqual(result["old"]["addHand"]["kind"], "unavailable")
        self.assertIn("旧版本", result["old"]["feedback"])
        self.assertFalse(result["old"]["retryHidden"])
        self.assertEqual(result["calls"], ["/api/notes", "/api/handoff"])
        self.assertEqual(result["notes"], 1)
        self.assertEqual(len(result["batches"][0]), 1)


if __name__ == "__main__":
    unittest.main()

"""全屏演示工具的指针、快捷键与绘制接口。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
TEMPLATE = SCRIPTS / "viewer_template.html"
sys.path.insert(0, str(SCRIPTS))
import i18n  # noqa: E402

CORE_START = "// ---------- Presenter core (#246) ----------"
CORE_END = "// ---------- Presenter core end ----------"
TRAIL_START = "// ---------- Presenter pointer trail (#247) ----------"
TRAIL_END = "// ---------- Presenter pointer trail end ----------"
MARKS_START = "// ---------- Presenter page marks (#248) ----------"
MARKS_END = "// ---------- Presenter page marks end ----------"


def _slice_between(source: str, start: str, end: str) -> str:
    a = source.index(start)
    b = source.index(end, a)
    return source[a:b]


def _run_presenter_program(parts: list[tuple[str, str]], setup: str, expression: str, locale: str = "zh-CN"):
    """切片执行 viewer_template.html 中的演示工具与宿主桥接逻辑。"""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("没有 JavaScript 引擎")
    source = TEMPLATE.read_text(encoding="utf-8")
    chunks = [_slice_between(source, start, end) for start, end in parts]
    catalogs = {lang: i18n.load_catalog(lang)["messages"] for lang in i18n.SUPPORTED}
    runtime = source[source.index("const missingKeys=[];") : source.index("function targetLabel(")]

    harness = r"""
    // 只模拟测试所需的节点操作。真实命中、光标和全屏行为在 focus-mode 浏览器场景验证。
    class Element {
      constructor(id=''){
        this.id=id;this.attrs={};this.dataset={};this.children=[];this.handlers={};
        const classes=new Set();
        this.classList={
          add:k=>classes.add(k),remove:k=>classes.delete(k),contains:k=>classes.has(k),
          toggle:(k,on)=>on?classes.add(k):classes.delete(k),
        };
        this.style={
          setProperty(k,v,p){this[k]=v;this[k+'Priority']=p},
          getPropertyValue(k){return this[k]},getPropertyPriority(k){return this[k+'Priority']},
        };
        this._ctx={setTransform(){},clearRect(){}};
      }
      getContext(){return this._ctx}
      getBoundingClientRect(){return this._rect||frame._rect}
      get firstElementChild(){return this.children[0]}
      setAttribute(k,v){this.attrs[k]=String(v)}
      getAttribute(k){return this.attrs[k]}
      before(node){node.nextElementSibling=this}
      append(...children){this.children.push(...children)}
      replaceChildren(...children){this.children=children}
      contains(node){return node===this||this.children.some(child=>child===node||(child.contains&&child.contains(node)))}
      addEventListener(type,fn){(this.handlers[type]??=[]).push(fn)}
      dispatch(type,extra={}){
        const e={target:this,button:0,pointerId:1,preventDefault(){this.defaultPrevented=true},
          stopImmediatePropagation(){this.stopped=true},...extra};
        for(const fn of this.handlers[type]||[]){fn(e);if(e.stopped)break}
        return e;
      }
      setPointerCapture(id){this.capture=id}
      hasPointerCapture(id){return this.capture===id}
      releasePointerCapture(){this.capture=null}
      focus(){document.activeElement=this}
      blur(){document.activeElement=null}
      click(){if(!this.disabled)this.onclick()}
      querySelector(selector){
        const [,key,value]=selector.match(/^\[([^=]+)="([^"]+)"\]$/);
        return this.children.find(el=>el.getAttribute(key)===value);
      }
    }
    const elements=new Map(),$=id=>{
      if(!elements.has(id))elements.set(id,new Element(id));
      return elements.get(id);
    };
    const modalEl=$('help'),frame=$('ae-frame'),stage=$('ae-stage');
    frame._rect={left:100,top:50,width:800,height:450};
    const sr={getElementById:id=>frame.children.find(el=>el.id===id)};
    for(const id of ['presenterBar','presenterStyleMenu','presenterCursor'])$(id).hidden=true;
    $('nform').append($('ntext'));
    const document=Object.assign(new Element(),{
      body:$('body'),documentElement:{},activeElement:null,fullscreenElement:null,
      createElement:()=>new Element(),elementFromPoint:()=>$('host'),
      querySelectorAll(selector){
        return selector.split(',').map(s=>s.startsWith('#')?$(s.slice(1).split('.')[0]):modalEl)
          .filter(el=>el.classList.contains('on'));
      },
      querySelector(selector){return this.querySelectorAll(selector)[0]},
      dispatchKey(key,extra){return this.dispatch('keydown',{key,...extra})},
    });
    const window=Object.assign(new Element(),{devicePixelRatio:2});
    const addEventListener=(type,fn)=>window.addEventListener(type,fn);

    const sideEffects={storageWrites:0,sessionWrites:0,fetches:0,styleChosen:[],selActions:[]};
    const localStorage={setItem(){sideEffects.storageWrites++}},sessionStorage={setItem(){sideEffects.sessionWrites++}};
    const fetch=()=>{sideEffects.fetches++},notes=[];
    const P=[{n:1,key:'cover',stable:true},{n:2,key:'toc',stable:true},{n:3,key:'sum',stable:true}],N=P.length;
    let i=0,VIDEO=null,focusMode=false,focusComposer=false,nativeFocus=false,keepFocusOnExit=false;
    let drag=null,markMode=false,remarkId=null,delArmed=false,sel=null,overviewFlag=false,analysisFlag=false;
    const overviewShown=()=>overviewFlag,analysisShown=()=>analysisFlag;
    const saveDraft=()=>{},autoGrow=()=>{},fit=()=>Presenter.syncLayout();
    const syncPair=()=>{};
    const chooseStyle=scope=>sideEffects.styleChosen.push(scope),selAction=act=>sideEffects.selActions.push(act);
    const setMarkMode=on=>{if(on)Presenter.setTool('off');markMode=on};
    function focusLayerOpen(){
      return !!document.querySelector('.modal.on,#skillList.on,#selbar.on,#repbox.on,#pinpop.on,#stylemenu.on')
        ||(typeof Presenter!=='undefined'&&Presenter.isMenuOpen())||markMode||focusComposer;
    }
    const go=k=>{i=k;Presenter.syncPage()};
    """

    program = "\n".join(
        [
            "const CATALOGS=" + json.dumps(catalogs, ensure_ascii=False) + ";",
            "let uiLocale=" + json.dumps(locale) + ";",
            runtime,
            "const escH=s=>String(s??'').replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));",
            harness,
            setup,
            *chunks,
            "(async()=>{console.log(JSON.stringify(await (async()=>{"
            + expression
            + "})()))})().catch(e=>{console.error(e);process.exitCode=1});",
        ]
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "presenter_test.js"
        path.write_text(program, encoding="utf-8")
        result = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class PresenterGeometryAndRegistryTests(unittest.TestCase):
    """三款内置演示指针几何常量与注册表扩展能力。"""

    def test_builtin_pointer_styles_match_spec_geometry(self):
        data = _run_presenter_program(
            [(CORE_START, CORE_END)],
            "",
            """
            return {
              current: Presenter.getPointerStyle(),
              styles: Presenter.listPointerStyles(),
            };
            """,
        )
        self.assertEqual(data["current"]["id"], "01", "默认指针款式必须是 01")
        styles = {item["id"]: item for item in data["styles"]}
        self.assertEqual(list(styles.keys()), ["01", "04", "06"])

        for sid, expected_key in (("01", "1"), ("04", "4"), ("06", "6")):
            spec = styles[sid]
            self.assertEqual(spec["key"], expected_key)
            self.assertEqual(spec["width"], 60)
            self.assertEqual(spec["height"], 60)
            self.assertEqual(spec["viewBox"], "-7 -7 68 68")
            self.assertAlmostEqual(spec["hotspot"]["x"], 60 * 7 / 68, places=2)
            self.assertAlmostEqual(spec["hotspot"]["y"], 60 * 7 / 68, places=2)
            svg = spec["svg"]
            self.assertIn('viewBox="-7 -7 68 68"', svg)
            self.assertIn('stroke="#ffffff"', svg)
            self.assertIn('stroke-width="5"', svg)
            self.assertIn('stroke-linejoin="round"', svg)

        # 01 经典朱红：七边形顶点与填色
        svg01 = styles["01"]["svg"]
        self.assertIn('points="0,0 48,32 29,34 40,53 30,59 19,39 6,53"', svg01)
        self.assertIn('fill="#fa384d"', svg01)

        # 04 珊瑚折纸：轮廓与第 1/3/4 点深色折面
        svg04 = styles["04"]["svg"]
        self.assertIn('points="0,0 53,35 25,39 6,58"', svg04)
        self.assertIn('points="0,0 25,39 6,58"', svg04)
        self.assertIn('fill="#ff7054"', svg04)
        self.assertIn('fill="#d62244"', svg04)

        # 06 蓝色飞翼：同轮廓与深色折面
        svg06 = styles["06"]["svg"]
        self.assertIn('points="0,0 53,35 25,39 6,58"', svg06)
        self.assertIn('points="0,0 25,39 6,58"', svg06)
        self.assertIn('fill="#3065fc"', svg06)
        self.assertIn('fill="#17379c"', svg06)

    def test_register_new_pointer_style_updates_menu_and_hotkey(self):
        labels = _run_presenter_program(
            [(CORE_START, CORE_END)],
            "",
            """
            focusMode=true; Presenter.syncFocus(); fit();
            const custom={name:"Emerald Dart",width:60,height:60,hotspot:{x:6,y:6},
              svg:'<svg viewBox="-7 -7 68 68"><polygon points="0,0 50,30 10,50" fill="#10b981"/></svg>'};
            Presenter.registerPointerStyle({...custom,id:"09",key:"9"});
            Presenter.registerPointerStyle({...custom,id:"10",name:"Menu Only"});
            Presenter.openMenu();
            const labels=()=>$("presenterStyleMenu").children.map(b=>b.getAttribute("aria-label"));
            const before=labels();
            Presenter.keydown({preventDefault(){}},'9');
            const selected=$("presenterStyleBtn").getAttribute("aria-label");
            Presenter.openMenu();
            return [before,selected,Presenter.getTool(),labels()];
            """,
            locale="en",
        )
        self.assertEqual(
            labels,
            [
                ["04 Coral Origami", "06 Blue Wing", "09 Emerald Dart", "10 Menu Only"],
                "Pointer style 09 Emerald Dart",
                "pointer",
                ["01 Classic Vermilion", "04 Coral Origami", "06 Blue Wing", "10 Menu Only"],
            ],
        )


def _check_contract(expression, *host_parts):
    """使用 Node 的断言报告具体失败行和实际状态。"""
    _run_presenter_program(
        [*host_parts, (CORE_START, CORE_END)],
        'const assert=require("assert").strict;',
        expression + "\nreturn true;",
    )


class PresenterStateMachineAndShortcutsTests(unittest.TestCase):
    def test_tool_state_machine_page_flip_exit_reset_and_mark_mode_mutex(self):
        _check_contract(
            """
            const events=[];
            Presenter.on("page-change",e=>events.push([e.fromKey,e.toKey]));
            Presenter.on("focus-exit",e=>events.push(e.pageKey));
            const focus=on=>{focusMode=on;Presenter.syncFocus();fit()};
            const state=()=>[Presenter.getTool(),Presenter.getPointerStyle().id,markMode,$("presenterBar").hidden];
            const press=key=>Presenter.keydown({preventDefault(){}},key);
            focus(true);
            assert.deepEqual(state(),["off","01",false,false]);
            assert.equal($("focusHandStatus").nextElementSibling,$("presenterExitGroup"));
            press("m");
            assert.deepEqual(state(),["pointer","01",false,false]);
            press("m");
            assert.equal(Presenter.getTool(),"off");
            for(const k of ["1","6","4"]){
              press(k);
              assert.deepEqual(state(),["pointer","0"+k,false,false]);
            }
            go(1);
            assert.deepEqual(state(),["pointer","04",false,false]);
            setMarkMode(true);
            assert.deepEqual(state(),["off","04",true,false]);
            press("m");
            assert.deepEqual(state(),["pointer","04",false,false]);
            focus(false);
            assert.deepEqual(state(),["off","04",false,true]);
            assert.equal($("focusHandStatus").nextElementSibling,$("focusExit"));
            focus(true);
            assert.equal(Presenter.getTool(),"off");
            assert.deepEqual(events,[["k:cover","k:toc"],"k:toc"]);
            VIDEO={};assert.equal(Presenter.isEligible(),false);VIDEO=null;
            analysisFlag=true;assert.equal(Presenter.isEligible(),false);analysisFlag=false;
            overviewFlag=true;assert.equal(Presenter.isEligible(),false);
            """
        )

    def test_shortcut_priority_normal_window_inputs_and_overlays(self):
        _check_contract(
            """
            Presenter.registerTool({id:"rect",key:"r",cursor:"crosshair",iconSvg:"<svg/>"});
            Presenter.registerTool({id:"pen",key:"b",iconSvg:"<svg/>"});
            document.dispatchKey("m");
            document.dispatchKey("4");
            focusMode=true; Presenter.syncFocus(); fit();
            assert.equal(Presenter.getPointerStyle().id,"01");
            for(const extra of [{target:{tagName:"TEXTAREA"}},{target:{tagName:"INPUT"}},
              {target:{isContentEditable:true}},{ctrlKey:true},{altKey:true},{metaKey:true},{isComposing:true}]){
              assert.ok(!document.dispatchKey("m",extra).defaultPrevented);
              assert.ok(!document.dispatchKey("4",extra).defaultPrevented);
            }
            $("stylemenu").classList.add("on");
            document.dispatchKey("1");
            assert.deepEqual(sideEffects.styleChosen,["page"]);
            $("stylemenu").classList.remove("on");
            $("selbar").classList.add("on");
            sel={pair:{}};
            document.dispatchKey("r");
            document.dispatchKey("b");
            assert.deepEqual(sideEffects.selActions,["replace"]);
            assert.equal($("pairOn").checked,true);
            $("selbar").classList.remove("on");
            for(const el of [modalEl,$("pinpop"),$("repbox"),$("skillList")]){
              el.classList.add("on");
              assert.ok(!document.dispatchKey("m").defaultPrevented);
              el.classList.remove("on");
            }
            focusComposer=true;
            document.dispatchKey("m");
            assert.equal(Presenter.getTool(),"off");
            focusComposer=false;
            document.dispatchKey("m");
            document.dispatchKey("ArrowRight");
            assert.equal(Presenter.getTool(),"pointer");
            assert.equal(i,1);
            """,
            (
                'document.addEventListener("keydown",e=>{\n  if(overviewShown())',
                "// ---------- Analysis view helpers ----------",
            ),
        )

    def test_escape_prioritizes_style_menu_before_exiting_focus(self):
        _check_contract(
            """
            await toggleFocus(true);
            Presenter.setTool("pointer");
            Presenter.openMenu();
            assert.ok(Presenter.isMenuOpen());
            document.dispatchKey("Escape");
            assert.ok(focusMode&&!Presenter.isMenuOpen());
            assert.equal(Presenter.getTool(),"pointer");
            Presenter.openMenu();
            openComposer();
            assert.ok(focusComposer&&!Presenter.isMenuOpen());
            document.dispatchKey("Escape");
            assert.ok(focusMode&&!focusComposer);
            document.dispatchKey("Escape");
            assert.ok(!focusMode&&$("presenterBar").hidden);
            assert.equal(Presenter.getTool(),"off");
            """,
            ("function openComposer(", '$("focusBtn").onclick='),
        )

    def test_late_native_exit_event_does_not_close_reentered_focus(self):
        # 浏览器先清空 fullscreenElement，下一帧才派发 fullscreenchange。
        # 用户点「退出全屏」后立刻按 F，晚到的退出事件不能把刚进入的专注模式关掉。
        _check_contract(
            """
            let finishEnter=null;
            document.documentElement.requestFullscreen=()=>new Promise(resolve=>{
              finishEnter=()=>{document.fullscreenElement=document.documentElement;document.dispatch("fullscreenchange");resolve()};
            });
            document.exitFullscreen=async()=>{document.fullscreenElement=null};
            const entering=toggleFocus(true);
            finishEnter();await entering;
            assert.ok(focusMode&&!$("presenterBar").hidden);
            await toggleFocus(false);
            assert.ok(!focusMode&&document.fullscreenElement===null);
            const reentering=toggleFocus(true);
            assert.ok(focusMode);
            document.dispatch("fullscreenchange");
            assert.ok(focusMode&&!$("presenterBar").hidden,"晚到的退出事件关掉了重新进入的专注模式");
            finishEnter();await reentering;
            assert.ok(focusMode&&!$("presenterBar").hidden);
            // 浏览器自己退出原生全屏（例如系统快捷键）时，仍然一起退出专注模式。
            document.fullscreenElement=null;document.dispatch("fullscreenchange");
            assert.ok(!focusMode&&$("presenterBar").hidden);
            """,
            ("function openComposer(", '$("focusBtn").onclick='),
        )

    def test_reenter_while_fullscreen_exit_is_pending_requests_fullscreen_again(self):
        # exitFullscreen() 只登记退出，元素要到下一帧才清空。这一帧里再按 F，
        # 退出完成后必须重新请求原生全屏，不能停在只有 CSS 的专注模式。
        _check_contract(
            """
            let finishExit=null;
            document.documentElement.requestFullscreen=()=>new Promise(resolve=>{
              document.fullscreenElement=document.documentElement;
              document.dispatch("fullscreenchange");
              resolve();
            });
            document.exitFullscreen=()=>new Promise(resolve=>{
              finishExit=()=>{document.fullscreenElement=null;document.dispatch("fullscreenchange");resolve()};
            });
            await toggleFocus(true);
            assert.ok(focusMode&&document.fullscreenElement);
            const leaving=toggleFocus(false);
            assert.ok(!focusMode&&document.fullscreenElement,"退出已登记，元素仍在");
            const reentering=toggleFocus(true);
            assert.ok(focusMode,"退出未完成时按 F 应重新打开专注模式");
            finishExit();
            await leaving;await reentering;
            assert.ok(focusMode&&document.fullscreenElement,"退出完成后应重新进入原生全屏");
            document.fullscreenElement=null;document.dispatch("fullscreenchange");
            assert.ok(!focusMode&&$("presenterBar").hidden,"之后浏览器自己退出，仍应关闭专注模式");
            """,
            ("function openComposer(", '$("focusBtn").onclick='),
        )

    def test_toolbar_mouseup_does_not_reopen_an_existing_text_selection(self):
        # 稿件里还有旧选区时，点工具栏只切换工具，不能把选区条再弹出来接走 R / B / M。
        _run_presenter_program(
            [
                (CORE_START, CORE_END),
                (
                    "let presenterPressOnBar=false;",
                    "// 报告 ↔ 讲稿对应句",
                ),
            ],
            """
            const selectedText=()=>({text:"合成标题",from:"报告"});
            const setQuote=()=>{},docxBlocked=()=>false,pptxBlocked=()=>false;
            const docxReadonly=()=>null,docxQuoteAnchor=()=>null,pptxQuoteAnchor=()=>null;
            const findCounterpart=()=>null,updatePairText=()=>{};
            let quote="",quoteDocx=null,quotePptx=null,PPTX=false,selShown=0;
            function showSelbar(){selShown++;$("selbar").classList.add("on")}
            const assert=require("assert").strict;
            """,
            """
            focusMode=true; Presenter.syncFocus();
            $("presenterToolSlot").append($("presenterPointerBtn"));
            $("presenterBar").append($("presenterToolSlot"));
            document.dispatch("mousedown",{target:$("presenterPointerBtn"),clientX:20,clientY:20});
            document.dispatch("mouseup",{target:$("presenterPointerBtn"),clientX:20,clientY:20});
            assert.equal(selShown,0,"点演示工具栏重新弹出了选区条");
            assert.ok(!$("selbar").classList.contains("on"));
            document.dispatch("mousedown",{target:$("slide"),clientX:400,clientY:280});
            document.dispatch("mouseup",{target:$("presenterPointerBtn"),clientX:20,clientY:20});
            assert.equal(selShown,1,"从稿件拖到工具栏松开仍应弹出选区条");
            document.dispatch("mouseup",{target:$("slide"),clientX:400,clientY:300});
            assert.equal(selShown,2,"在稿件上松开仍应弹出选区条");
            return true;
            """,
        )


class PresenterExtensionAndIsolationTests(unittest.TestCase):
    def test_register_tool_and_action_populate_slots_and_bind_hotkeys(self):
        _check_contract(
            """
            const log=[];
            let disabled=true;
            Presenter.registerTool({id:"rect",key:"r",iconSvg:"<svg/>",cursor:"crosshair",
              onGestureStart:ctx=>log.push(["start",ctx.point.x,ctx.point.y,ctx.pageKey]),
              onGestureMove:ctx=>log.push(["move",ctx.point.x,ctx.point.y]),
              onGestureEnd:ctx=>log.push(["end",ctx.point.x,ctx.point.y])});
            Presenter.registerAction({id:"clear-page",iconSvg:"<svg/>",
              onClick:()=>log.push("clear"),isDisabled:()=>disabled});
            focusMode=true; Presenter.syncFocus(); fit();
            const rect=$("presenterToolSlot").querySelector('[data-presenter-tool="rect"]');
            const clear=$("presenterActionSlot").querySelector('[data-presenter-action="clear-page"]');
            assert.ok(clear.disabled&&!$("presenterToolSlot").hidden&&!$("presenterActionSlot").hidden);
            disabled=false;Presenter.syncToolbar();clear.click();
            Presenter.keydown({preventDefault(){}},'r');
            const layer=sr.getElementById("ae-presenter-layer");
            assert.equal(rect.getAttribute("aria-pressed"),"true");
            assert.equal(layer.style.getPropertyValue("cursor"),"crosshair");
            layer.dispatch("pointerdown",{clientX:500,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:387.5});
            layer.dispatch("pointerup",{clientX:700,clientY:387.5});
            assert.deepEqual(log,["clear",["start",.5,.5,"k:cover"],["move",.75,.75],["end",.75,.75]]);
            Presenter.keydown({preventDefault(){}},'m');
            assert.equal(rect.getAttribute("aria-pressed"),"false");
            assert.equal($("presenterPointerBtn").getAttribute("aria-pressed"),"true");
            """
        )

    def test_hide_system_cursor_only_when_presenter_pointer_is_located(self):
        _check_contract(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            const layer=sr.getElementById("ae-presenter-layer");
            const cursors=()=>[$("presenterCursor").hidden,layer.style.getPropertyValue("cursor")];
            assert.deepEqual(cursors(),[true,"auto"]);
            layer.dispatch("pointerenter",{clientX:500,clientY:275});
            assert.deepEqual(cursors(),[false,"none"]);
            layer.dispatch("pointerleave");
            assert.deepEqual(cursors(),[true,"auto"]);
            layer.dispatch("pointerdown",{clientX:500,clientY:275});
            assert.deepEqual(cursors(),[false,"none"]);
            window.dispatch("blur");
            assert.deepEqual(cursors(),[true,"auto"]);
            """
        )

    def test_pointer_interruption_cancels_once_and_never_sticks(self):
        _check_contract(
            """
            const events=[];
            Presenter.setPointerGestureHandler({
              onGestureStart:()=>events.push("down"),
              onGestureCancel:ctx=>events.push(ctx.reason),
              onGestureEnd:()=>events.push("up")});
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            const layer=sr.getElementById("ae-presenter-layer");
            for(const extra of [{button:2},{isPrimary:false},{clientX:0}])
              layer.dispatch("pointerdown",{clientX:500,clientY:275,...extra});
            assert.deepEqual(events,[]);
            const down=()=>layer.dispatch("pointerdown",{clientX:500,clientY:275});
            down();layer.dispatch("pointercancel");layer.dispatch("lostpointercapture");
            down();window.dispatch("blur");layer.dispatch("pointerup");
            down();go(1);layer.dispatch("pointerup");
            down();Presenter.setTool("off");Presenter.setTool("pointer");
            down();layer.dispatch("pointerup");
            down();focusMode=false; Presenter.syncFocus();
            assert.deepEqual(events,["down","pointercancel","down","blur","down","page-change",
              "down","tool-change","down","up","down","focus-exit"]);
            """
        )

    def test_presenter_writes_no_notes_or_storage_and_coordinates_clamp(self):
        _check_contract(
            """
            focusMode=true; Presenter.syncFocus(); fit();
            Presenter.toggleTool("pointer");
            Presenter.selectPointerStyle("04");
            Presenter.openMenu();
            Presenter.selectPointerStyle("06");
            go(1);
            const point=Presenter.clientToNorm(500,275);
            assert.deepEqual(point,{x:.5,y:.5,inside:true});
            assert.deepEqual(Presenter.clientToNorm(2000,-50),{x:1,y:0,inside:false});
            const canvas=Presenter.getCanvas("marks");
            assert.notEqual(canvas,Presenter.getCanvas("trail"));
            assert.deepEqual(Presenter.normToCanvas(point,canvas),{x:400,y:225});
            frame._rect={left:50,top:20,width:1000,height:500};
            Presenter.syncLayout();
            assert.deepEqual(Presenter.normToCanvas(point,canvas),{x:500,y:250});
            focusMode=false; Presenter.syncFocus();
            assert.deepEqual(notes,[]);
            assert.equal(sideEffects.storageWrites+sideEffects.sessionWrites+sideEffects.fetches,0);
            """
        )

    def test_presenter_i18n_keys(self):
        # 词典成对齐全且英文无中文
        zh = i18n.load_catalog("zh-CN")["messages"]
        en = i18n.load_catalog("en")["messages"]
        required_keys = (
            "viewer.presenter.bar",
            "viewer.presenter.pointer",
            "viewer.presenter.pointerTitle",
            "viewer.presenter.style",
            "viewer.presenter.styleTitle",
            "viewer.presenter.styleMenu",
            "viewer.presenter.style.01",
            "viewer.presenter.style.04",
            "viewer.presenter.style.06",
            "viewer.presenter.pageStat",
        )
        for key in required_keys:
            self.assertIn(key, zh, f"zh-CN.json 缺少 {key}")
            self.assertIn(key, en, f"en.json 缺少 {key}")
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", en[key]), f"en.json 的 {key} 不得含中文")


if __name__ == "__main__":
    unittest.main()

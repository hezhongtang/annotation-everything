"""全屏演示的标注框、画笔与清除本页：按页保留的演示标记。"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

from tests.test_presenter_core import (
    CORE_END,
    CORE_START,
    MARKS_END,
    MARKS_START,
    _run_presenter_program,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "annotation-everything" / "scripts"))
import i18n  # noqa: E402

HOST_KEYDOWN = (
    'document.addEventListener("keydown",e=>{\n  if(overviewShown())',
    "// ---------- Analysis view helpers ----------",
)

_RECORDER = r"""
// 画布替身：记录绘制调用，CSS 像素取到百万分之一位。上次清空之后的调用，就是此刻留在画布上的图形。
const marksPaint=[];
Element.prototype.getContext=function(){
  if(this._fake)return this._fake;
  const ctx={strokeStyle:"#000000",fillStyle:"#000000",lineWidth:1,lineCap:"butt",lineJoin:"miter"};
  const px=v=>typeof v==="number"?Math.round(v*1e6)/1e6:v;
  let path=[];
  const shape=()=>{
    const only=path.length===1?path[0].map(px):null;
    if(only&&only[0]==="rect")return["rect",...only.slice(1),ctx.strokeStyle,ctx.lineWidth];
    if(only&&only[0]==="arc")return["dot",...only.slice(1),ctx.fillStyle];
    return["line",path.map(p=>p.slice(1).map(px)),ctx.strokeStyle,ctx.lineWidth,ctx.lineCap,ctx.lineJoin]};
  const put=record=>marksPaint.push({canvas:this,record});
  return this._fake=Object.assign(ctx,{
    setTransform(){},clearRect(x,y,w,h){put(["clear",x,y,w,h])},beginPath(){path=[]},
    moveTo(x,y){path.push(["moveTo",x,y])},lineTo(x,y){path.push(["lineTo",x,y])},arc(x,y,r){path.push(["arc",x,y,r])},
    strokeRect(x,y,w,h){path=[["rect",x,y,w,h]];marksJoins.push(ctx.lineJoin);put(shape())},
    stroke(){put(shape())},fill(){put(shape())}});
};
const marksJoins=[];   // 每次画矩形时上下文里的 lineJoin
// 和真实画布一样：改宽高会清空画布。
for(const dim of ["width","height"])Object.defineProperty(Element.prototype,dim,{configurable:true,
  get(){return this["_"+dim]||0},
  set(v){if(this["_"+dim]!==v&&this._fake)marksPaint.push({canvas:this,record:["clear"]});this["_"+dim]=v}});
const boxOf=record=>{
  if(record[0]==="rect")return[record[1],record[2],record[1]+record[3],record[2]+record[4]];
  if(record[0]==="dot"){const r=record[3];return[record[1]-r,record[2]-r,record[1]+r,record[2]+r]}
  const xs=record[1].map(p=>p[0]),ys=record[1].map(p=>p[1]);
  return[Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)]};
// 清空的参数是 CSS 像素：方框没有被完全盖住的图形留在画布上。改宽高带来的清空没有参数，等于整张清空。
const erase=(visible,[x,y,w,h])=>w===undefined?[]:visible.filter(record=>{
  const b=boxOf(record);return b[0]<x-1e-6||b[1]<y-1e-6||b[2]>x+w+1e-6||b[3]>y+h+1e-6});
const marksVisible=()=>{
  const visible=[];
  for(const item of marksPaint){
    if(item.canvas!==Presenter.getCanvas("marks"))continue;
    if(item.record[0]==="clear")visible.splice(0,visible.length,...erase(visible,item.record.slice(1)));
    else visible.push(item.record);
  }
  return visible;
};
"""


def _marks(expression: str, *host_parts: tuple[str, str], setup: str = "", **constants):
    """演示核心、#248 切片与宿主桥接一起载入，用断言报告具体失败行；constants 以同名常量进入程序。"""
    declared = "".join(f"const {name}={json.dumps(value, ensure_ascii=False)};" for name, value in constants.items())
    _run_presenter_program(
        [(CORE_START, CORE_END), (MARKS_START, MARKS_END), *host_parts],
        'const assert=require("assert").strict;\n' + declared + _RECORDER + setup,
        expression + "\nreturn true;",
    )


class PresenterMarksToolbarTests(unittest.TestCase):
    def test_rect_and_pen_switch_by_hotkey_and_by_button_with_clear_pressed_state(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit();
            const rect=$("presenterToolSlot").querySelector('[data-presenter-tool="rect"]'),
                  pen=$("presenterToolSlot").querySelector('[data-presenter-tool="pen"]');
            assert.ok(rect&&pen,"工具插槽里出现标注框和画笔按钮");
            assert.deepEqual([rect.attrs["aria-label"],rect.title,pen.attrs["aria-label"],pen.title],
              ["标注框","标注框（R）：拖出红色矩形，按页保留","画笔","画笔（B）：自由画线，按页保留"]);
            assert.deepEqual([rect.attrs["aria-pressed"],pen.attrs["aria-pressed"]],["false","false"]);
            document.dispatchKey("r");
            assert.deepEqual([Presenter.getTool(),rect.attrs["aria-pressed"],pen.attrs["aria-pressed"]],["rect","true","false"]);
            document.dispatchKey("b");
            assert.deepEqual([Presenter.getTool(),rect.attrs["aria-pressed"],pen.attrs["aria-pressed"]],["pen","false","true"]);
            document.dispatchKey("m");
            assert.deepEqual([Presenter.getTool(),rect.attrs["aria-pressed"],pen.attrs["aria-pressed"],
              $("presenterPointerBtn").attrs["aria-pressed"]],["pointer","false","false","true"]);
            rect.click();
            assert.deepEqual([Presenter.getTool(),rect.attrs["aria-pressed"]],["rect","true"]);
            rect.click();
            assert.equal(Presenter.getTool(),"off");
            pen.click();
            assert.deepEqual([Presenter.getTool(),pen.attrs["aria-pressed"]],["pen","true"]);
            """,
            HOST_KEYDOWN,
        )


class PresenterMarksGestureTests(unittest.TestCase):
    """稿件框 800×450、devicePixelRatio 2：归一化坐标 (0.25, 0.25) 到 (0.75, 0.75) 落在 200,112.5 起、400×225 的框上。"""

    BOX = ["rect", 200, 112.5, 400, 225, "#ff354b", 3]

    def test_rect_drag_in_any_direction_leaves_one_red_3px_box(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("rect");
            const layer=sr.getElementById("ae-presenter-layer");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointermove",{clientX:500,clientY:275});
            assert.deepEqual(marksVisible(),[["rect",200,112.5,200,112.5,"#ff354b",3]],"拖动时红框跟着长大");
            layer.dispatch("pointerup",{clientX:700,clientY:387.5});
            assert.deepEqual(marksVisible(),[BOX],"松手后框留在画布上");
            const corners=[[700,387.5,300,162.5],[700,162.5,300,387.5],[300,387.5,700,162.5]];
            for(const [x0,y0,x1,y1] of corners){
              layer.dispatch("pointerdown",{clientX:x0,clientY:y0});
              layer.dispatch("pointerup",{clientX:x1,clientY:y1});
            }
            assert.deepEqual(marksVisible(),[BOX,BOX,BOX,BOX],"反着拖、从下往上拖，都是同一个框");
            """,
            BOX=self.BOX,
        )

    def test_rect_click_or_drag_under_4px_on_both_sides_leaves_no_mark(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("rect");
            const layer=sr.getElementById("ae-presenter-layer");
            const drag=(x0,y0,x1,y1)=>{layer.dispatch("pointerdown",{clientX:x0,clientY:y0});
              layer.dispatch("pointerup",{clientX:x1,clientY:y1})};
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            assert.deepEqual(marksVisible(),[],"原地按下不画框");
            layer.dispatch("pointerup",{clientX:300,clientY:162.5});
            drag(300,162.5,303,165);
            assert.deepEqual(marksVisible(),[],"3 × 2.5 CSS px 的拖动不画框");
            drag(500,300,503,303);
            assert.deepEqual(marksVisible(),[],"右上角的小拖动同样不画框");
            // 下限本身要留：从稿件框左上角起拖，4 CSS px 的宽高都没有舍入误差。
            const LIMIT=["rect",0,0,4,4,"#ff354b",3];
            drag(100,50,104,54);
            assert.deepEqual(marksVisible(),[LIMIT],"恰好 4 × 4 CSS px 是下限本身，照画");
            drag(300,162.5,500,164.5);
            assert.deepEqual(marksVisible(),[LIMIT,["rect",200,112.5,200,2,"#ff354b",3]],"只有高不到 4 px 的细长框照画");
            drag(500,300,506,306);
            assert.deepEqual(marksVisible(),[LIMIT,["rect",200,112.5,200,2,"#ff354b",3],["rect",400,250,6,6,"#ff354b",3]],"6 × 6 CSS px 照画");
            """,
        )

    def test_cancelled_rect_gesture_leaves_no_mark_and_no_preview(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("rect");
            const layer=sr.getElementById("ae-presenter-layer");
            const down=()=>layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            const move=()=>layer.dispatch("pointermove",{clientX:700,clientY:387.5});
            const up=()=>layer.dispatch("pointerup",{clientX:700,clientY:387.5});
            const interrupts=[()=>window.dispatch("blur"),()=>layer.dispatch("pointercancel"),
              ()=>layer.dispatch("lostpointercapture"),()=>{Presenter.setTool("pointer");Presenter.setTool("rect")}];
            for(const interrupt of interrupts){
              down();move();interrupt();up();
              assert.deepEqual(marksVisible(),[],"中断的那一笔不留框，迟到的松手也不补画");
            }
            down();move();
            assert.deepEqual(marksVisible(),[BOX],"没被中断的拖动照常显示");
            up();
            assert.deepEqual(marksVisible(),[BOX]);
            """,
            BOX=self.BOX,
        )

    def test_missing_pointerup_still_keeps_the_rect(self):
        # 移动事件里左键已经松开，但没收到 pointerup：按松手提交，不把整笔丢掉。
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("rect");
            const layer=sr.getElementById("ae-presenter-layer");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointermove",{clientX:700,clientY:387.5});
            layer.dispatch("pointermove",{clientX:700,clientY:387.5,buttons:0});
            assert.deepEqual(marksVisible(),[BOX],"左键已松开时，这一框按松手留下");
            layer.dispatch("pointerup",{clientX:700,clientY:387.5});
            assert.deepEqual(marksVisible(),[BOX],"随后迟到的松手不另画一框");
            """,
            BOX=self.BOX,
        )

    def test_pen_click_while_overlay_is_open_leaves_no_dot(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pen");
            const layer=sr.getElementById("ae-presenter-layer");
            $("pinpop").classList.add("on");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointerup",{clientX:300,clientY:162.5});
            assert.deepEqual(marksVisible(),[],"浮层还开着时，点稿件只是关浮层，不留圆点");
            $("pinpop").classList.remove("on");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointerup",{clientX:300,clientY:162.5});
            assert.deepEqual(marksVisible(),[["dot",200,112.5,2.5,"#ff354b"]],"浮层关掉之后，单击仍留下圆点");
            """,
        )

    def test_pen_click_that_closes_the_style_menu_leaves_no_dot(self):
        # 款式菜单在捕获阶段先关掉。测试按这个顺序派发：先 document，再图层。
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pen");
            const layer=sr.getElementById("ae-presenter-layer");
            Presenter.openMenu();
            assert.ok(Presenter.isMenuOpen());
            document.dispatch("pointerdown",{target:layer,clientX:300,clientY:162.5});
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointerup",{clientX:300,clientY:162.5});
            assert.ok(!Presenter.isMenuOpen());
            assert.deepEqual(marksVisible(),[],"点稿件关掉指针款式菜单时不留圆点");
            document.dispatch("pointerdown",{target:layer,clientX:500,clientY:275});
            layer.dispatch("pointerdown",{clientX:500,clientY:275});
            layer.dispatch("pointerup",{clientX:500,clientY:275});
            assert.deepEqual(marksVisible(),[["dot",400,225,2.5,"#ff354b"]],"菜单关掉之后，单击仍留下圆点");
            """,
        )

    def test_pen_drag_leaves_a_freehand_red_5px_round_line(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pen");
            const layer=sr.getElementById("ae-presenter-layer");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointermove",{clientX:500,clientY:275});
            assert.deepEqual(marksVisible(),[["line",[[200,112.5],[400,225]],"#ff354b",5,"round","round"]],"拖动时线条跟着走");
            layer.dispatch("pointermove",{clientX:700,clientY:387.5});
            layer.dispatch("pointerup",{clientX:500,clientY:275});
            assert.deepEqual(marksVisible(),[["line",[[200,112.5],[400,225],[600,337.5],[400,225]],"#ff354b",5,"round","round"]],
              "松手后整条线留在画布上，松手的位置也算了进去");
            """,
        )

    def test_pen_click_without_drag_leaves_one_dot(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pen");
            const layer=sr.getElementById("ae-presenter-layer");
            const dot=["dot",200,112.5,2.5,"#ff354b"];
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            assert.deepEqual(marksVisible(),[dot],"落笔就是一个红点");
            layer.dispatch("pointerup",{clientX:300,clientY:162.5});
            assert.deepEqual(marksVisible(),[dot],"单击不拖动，留下一个圆点");
            layer.dispatch("pointerdown",{clientX:500,clientY:275});
            layer.dispatch("pointermove",{clientX:500,clientY:275});
            layer.dispatch("pointerup",{clientX:500,clientY:275});
            assert.deepEqual(marksVisible(),[dot,["dot",400,225,2.5,"#ff354b"]],"原地微动拉不出线，仍是一个点");
            """,
        )

    def test_cancelled_pen_gesture_leaves_no_stroke(self):
        _marks(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pen");
            const layer=sr.getElementById("ae-presenter-layer");
            const interrupts=[()=>window.dispatch("blur"),()=>layer.dispatch("pointercancel"),
              ()=>{focusMode=false;Presenter.syncFocus()}];
            for(const interrupt of interrupts){
              layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
              layer.dispatch("pointermove",{clientX:700,clientY:387.5});
              interrupt();
              layer.dispatch("pointerup",{clientX:700,clientY:387.5});
              assert.deepEqual(marksVisible(),[],"中断的那一笔不留笔迹，迟到的松手也不补画");
            }
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pen");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointermove",{clientX:700,clientY:387.5});
            layer.dispatch("pointermove",{clientX:700,clientY:387.5,buttons:0});
            assert.deepEqual(marksVisible(),[["line",[[200,112.5],[600,337.5]],"#ff354b",5,"round","round"]],
              "左键已松开时，这一笔按松手留下");
            """,
        )


class PresenterMarksCornerTests(unittest.TestCase):
    def test_rect_corners_do_not_inherit_the_round_join_of_an_earlier_pen_stroke(self):
        _marks(
            """
            const focus=on=>{focusMode=on;Presenter.syncFocus();fit()};
            const layer=sr.getElementById("ae-presenter-layer");
            const down=()=>layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            const up=()=>layer.dispatch("pointerup",{clientX:700,clientY:387.5});
            focus(true); Presenter.setTool("pen");
            down();up();
            Presenter.setTool("rect");
            down();up();
            focus(false);focus(true);
            assert.equal(marksJoins.at(-1),"miter","画过笔迹之后，标注框仍是方角，不继承上一笔留下的圆角");
            """,
        )


class PresenterMarksPageTests(unittest.TestCase):
    """翻页、切换工具和退出全屏时，标记的去留。真实宿主翻页时先 fit() 再 syncPage()。"""

    BOX = ["rect", 200, 112.5, 400, 225, "#ff354b", 3]
    SMALL = ["rect", 0, 0, 200, 112.5, "#ff354b", 3]

    def test_pages_keep_their_own_marks_and_flipping_keeps_the_tool(self):
        _marks(
            """
            const enter=()=>{focusMode=true;Presenter.syncFocus();fit()};
            const turn=to=>{fit();go(to)};   // 宿主 render() 的顺序：先 fit() 再 syncPage()
            const layer=sr.getElementById("ae-presenter-layer");
            const box=(x0,y0,x1,y1)=>{layer.dispatch("pointerdown",{clientX:x0,clientY:y0});
              layer.dispatch("pointerup",{clientX:x1,clientY:y1})};
            enter(); Presenter.setTool("rect");
            box(300,162.5,700,387.5);
            turn(1);
            assert.deepEqual(marksVisible(),[],"第 2 页不带第 1 页的框");
            assert.equal(Presenter.getTool(),"rect","翻页保留工具");
            box(100,50,300,162.5);
            assert.deepEqual(marksVisible(),[SMALL]);
            turn(0);
            assert.deepEqual(marksVisible(),[BOX],"回到第 1 页，它的框还在");
            turn(1);
            assert.deepEqual(marksVisible(),[SMALL],"第 2 页只有自己的框");
            """,
            BOX=self.BOX,
            SMALL=self.SMALL,
        )

    def test_focus_exit_hides_marks_and_focus_entry_shows_them_again(self):
        _marks(
            """
            const focus=on=>{focusMode=on;Presenter.syncFocus();fit()};   // 宿主 applyFocus() 的顺序
            const turn=to=>{fit();go(to)};
            const layer=sr.getElementById("ae-presenter-layer");
            const box=(x0,y0,x1,y1)=>{layer.dispatch("pointerdown",{clientX:x0,clientY:y0});
              layer.dispatch("pointerup",{clientX:x1,clientY:y1})};
            focus(true); Presenter.setTool("rect");
            box(300,162.5,700,387.5);
            turn(1);
            box(100,50,300,162.5);
            focus(false);
            assert.deepEqual(marksVisible(),[],"退出全屏后画布上不再有标记");
            assert.equal(Presenter.getTool(),"off");
            focus(true);
            assert.deepEqual(marksVisible(),[SMALL],"重新进入全屏，恢复当前页的标记");
            assert.equal(Presenter.getTool(),"off");
            turn(0);
            assert.deepEqual(marksVisible(),[BOX],"退出前的标记仍在内存里，回到第 1 页就看得到");
            """,
            BOX=self.BOX,
            SMALL=self.SMALL,
        )

    def test_window_resize_keeps_marks_aligned_with_the_page(self):
        _marks(
            """
            const focus=on=>{focusMode=on;Presenter.syncFocus();fit()};
            const layer=sr.getElementById("ae-presenter-layer");
            const box=(x0,y0,x1,y1)=>{layer.dispatch("pointerdown",{clientX:x0,clientY:y0});
              layer.dispatch("pointerup",{clientX:x1,clientY:y1})};
            focus(true); Presenter.setTool("rect");
            box(300,162.5,700,387.5);
            Presenter.setTool("pen");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointerup",{clientX:300,clientY:162.5});
            // 窗口变宽变矮：稿件框从 100,50 起 800×450 变成 50,20 起 1000×500
            frame._rect={left:50,top:20,width:1000,height:500}; fit();
            assert.deepEqual(marksVisible(),[["rect",250,125,500,250,"#ff354b",3],["dot",250,125,2.5,"#ff354b"]],
              "窗口变化后，框和点仍落在稿件的同一位置");
            Presenter.setTool("rect");
            box(550,270,1050,520);
            assert.deepEqual(marksVisible(),[["rect",250,125,500,250,"#ff354b",3],["dot",250,125,2.5,"#ff354b"],
              ["rect",500,250,500,250,"#ff354b",3]],"变化后的新框按新的稿件框落位");
            frame._rect={left:10,top:10,width:600,height:337.5}; fit();
            assert.deepEqual(marksVisible(),[["rect",150,84.375,300,168.75,"#ff354b",3],["dot",150,84.375,2.5,"#ff354b"],
              ["rect",300,168.75,300,168.75,"#ff354b",3]],"再变窄变矮，仍然对准");
            """,
        )


class PresenterMarksClearPageTests(unittest.TestCase):
    BOX = ["rect", 200, 112.5, 400, 225, "#ff354b", 3]

    def test_clear_page_removes_only_the_current_page_marks(self):
        _marks(
            """
            const focus=on=>{focusMode=on;Presenter.syncFocus();fit()};
            const turn=to=>{fit();go(to)};
            const layer=sr.getElementById("ae-presenter-layer");
            const box=()=>{layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
              layer.dispatch("pointerup",{clientX:700,clientY:387.5})};
            const clear=$("presenterActionSlot").querySelector('[data-presenter-action="clear-page"]');
            focus(true);
            assert.deepEqual([clear.attrs["aria-label"],clear.title],["清除本页","清除本页的演示标记，不影响正式批注"]);
            assert.equal(clear.disabled,true,"本页没有标记时，清除本页不可用");
            Presenter.setTool("rect");
            box();
            assert.equal(clear.disabled,false,"画下标记后，清除本页随之可用");
            turn(1);
            assert.equal(clear.disabled,true,"翻到没有标记的页，清除本页不可用");
            Presenter.setTool("pen");
            layer.dispatch("pointerdown",{clientX:500,clientY:275});
            layer.dispatch("pointerup",{clientX:500,clientY:275});
            assert.equal(clear.disabled,false);
            clear.click();
            assert.deepEqual(marksVisible(),[],"本页的标记清空");
            assert.equal(clear.disabled,true,"清空后按钮随之不可用");
            assert.equal(Presenter.getTool(),"pen","清除本页不改变当前工具");
            turn(0);
            assert.deepEqual(marksVisible(),[BOX],"其他页的标记不受影响");
            assert.equal(clear.disabled,false);
            """,
            BOX=self.BOX,
        )

    def test_page_flip_and_clear_page_empty_the_canvas_at_every_device_pixel_ratio(self):
        """浏览器缩放低于 100% 时 devicePixelRatio 小于 1。核心把上下文缩放成这个比值，清屏若按设备像素数来清，
        只盖住画布的左上一部分：右侧和下侧的标记翻页后串到新页，清除本页后还在。"""
        _marks(
            """
            const layer=sr.getElementById("ae-presenter-layer");
            const box=(x0,y0,x1,y1)=>{layer.dispatch("pointerdown",{clientX:x0,clientY:y0});
              layer.dispatch("pointerup",{clientX:x1,clientY:y1})};
            const clear=$("presenterActionSlot").querySelector('[data-presenter-action="clear-page"]');
            for(const ratio of [0.9,0.75,1,2]){
              go(0);   // 上一轮结束时停在第二页：每一轮都从第一页开始，翻页才是真的翻页
              marksPaint.length=0;window.devicePixelRatio=ratio;
              focusMode=true;Presenter.syncFocus();fit();Presenter.setTool("rect");
              box(100,50,900,500);
              box(700,350,890,485);
              // 比值 0.75 时画布高取整为 338，反算出的 CSS 高是 450.67：期望值跟着画布的实际尺寸走。
              const full=Presenter.normToCanvas({x:1,y:1},Presenter.getCanvas("marks"));
              const near=(a,b)=>Math.abs(a-b)<1e-3;
              const drawn=marksVisible();
              assert.ok(drawn.some(r=>r[0]==="rect"&&near(r[1]+r[3],full.x)&&near(r[2]+r[4],full.y))
                &&drawn.some(r=>r[0]==="rect"&&r[1]+r[3]>full.x*0.9&&r[2]+r[4]>full.y*0.9&&r[3]<full.x*0.5),
                "比值 "+ratio+"：整页的框和右下角的框都画上了");
              clear.click();
              assert.deepEqual(marksVisible(),[],"比值 "+ratio+"：清除本页后画布上什么都不剩");
              box(100,50,900,500);
              go(1);
              assert.deepEqual(marksVisible(),[],"比值 "+ratio+"：翻页后上一页的框不留在新页");
            }
            """
        )


# hasPrivateUnsaved() 读到的宿主状态，全部换成可控的替身；函数本身取自模板。
UNSAVED_SETUP = (
    "\nlet PRIVATE={},FILE=null,flushing=null;const pend={get:()=>[]},failed={get:()=>[]},drafts={},editBuf={},"
    "hasCurrentComposerDraft=()=>false;\n"
)

MARKS_KEYS = (
    "viewer.presenter.rect",
    "viewer.presenter.rectTitle",
    "viewer.presenter.pen",
    "viewer.presenter.penTitle",
    "viewer.presenter.clearPage",
    "viewer.presenter.clearPageTitle",
)

# 第 1 页画一个框、点一个点，翻到第 2 页再点一个点，然后清除第 2 页。
GESTURES = """
    const focus=on=>{focusMode=on;Presenter.syncFocus();fit()};
    const layer=sr.getElementById("ae-presenter-layer");
    const down=(x,y)=>layer.dispatch("pointerdown",{clientX:x,clientY:y});
    const up=(x,y)=>layer.dispatch("pointerup",{clientX:x,clientY:y});
    focus(true); Presenter.setTool("rect");
    down(300,162.5);up(700,387.5);
    Presenter.setTool("pen");
    down(300,162.5);up(300,162.5);
    fit();go(1);
    down(500,275);up(500,275);
    $("presenterActionSlot").querySelector('[data-presenter-action="clear-page"]').click();
    """


class PresenterMarksIsolationTests(unittest.TestCase):
    BOX = ["rect", 200, 112.5, 400, 225, "#ff354b", 3]
    DOT = ["dot", 200, 112.5, 2.5, "#ff354b"]

    def test_switching_tools_keeps_marks_and_shows_boxes_and_strokes_together(self):
        _marks(
            GESTURES
            + """
            fit();go(0);
            for(const tool of ["pen","pointer","off","rect","pen"])Presenter.setTool(tool);
            assert.deepEqual(marksVisible(),[BOX,DOT],"框和笔迹一起留在画布上，切换工具不丢");
            focus(false);focus(true);
            assert.deepEqual(marksVisible(),[BOX,DOT],"退出再进入全屏，框和笔迹一起恢复");
            """,
            BOX=self.BOX,
            DOT=self.DOT,
        )

    def test_marks_never_become_annotations_storage_or_unsaved_work(self):
        _marks(
            """
            assert.equal(hasPrivateUnsaved(),false);
            """
            + GESTURES
            + """
            focus(false);focus(true);
            assert.equal(hasPrivateUnsaved(),false,"演示标记不算未保存的工作");
            drafts["999"]="别的页的草稿";
            assert.equal(hasPrivateUnsaved(),true);
            Presenter.setTool("pen");
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});layer.dispatch("pointerup",{clientX:700,clientY:387.5});
            const clear=$("presenterActionSlot").querySelector('[data-presenter-action="clear-page"]');
            assert.equal(clear.disabled,false,"本页有标记，清除本页可点");
            clear.click();
            assert.equal(clear.disabled,true,"清除本页确实执行了");
            assert.equal(hasPrivateUnsaved(),true,"已有的草稿不会因为画标记或清除本页而消失");
            assert.deepEqual(notes,[],"演示标记不进批注");
            assert.equal(sideEffects.storageWrites+sideEffects.sessionWrites+sideEffects.fetches,0,"不写浏览器存储，不发请求");
            """,
            ("function hasPrivateUnsaved(", "function renderPrivateFileBlocked("),
            setup=UNSAVED_SETUP,
        )

    def test_rect_uses_crosshair_pen_uses_round_dot_cursor_and_icons_follow_button_color(self):
        _marks(
            r"""
            focusMode=true;Presenter.syncFocus();fit();
            const layer=sr.getElementById("ae-presenter-layer");
            const rect=$("presenterToolSlot").querySelector('[data-presenter-tool="rect"]'),
                  pen=$("presenterToolSlot").querySelector('[data-presenter-tool="pen"]'),
                  clear=$("presenterActionSlot").querySelector('[data-presenter-action="clear-page"]');
            Presenter.setTool("rect");
            assert.equal(layer.style.getPropertyValue("cursor"),"crosshair","标注框用十字光标");
            Presenter.setTool("pen");
            const cursor=layer.style.getPropertyValue("cursor");
            assert.ok(/^url\("data:image\/svg\+xml,.+"\) 10 10, crosshair$/.test(cursor),"画笔用圆点光标，读不出图片时退回十字");
            assert.ok(decodeURIComponent(cursor).includes('fill="#ff354b"'),"圆点用标注红");
            // 图片残缺时浏览器不报错，只是悄悄退回十字：这里核对它是一份完整的 SVG。
            const svg=decodeURIComponent(/^url\("data:image\/svg\+xml,(.+)"\) 10 10, crosshair$/.exec(cursor)[1]);
            assert.ok(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">')&&svg.endsWith("</svg>")
              &&(svg.match(/<circle [^>]*\/>/g)||[]).length===3,
              "圆点光标是一份完整的 SVG 文档");
            assert.ok(rect.innerHTML.includes('<rect x="4.5" y="5.5" width="11" height="9"/>')
              &&(rect.innerHTML.match(/<circle cx="/g)||[]).length===4,"标注框图标：细线矩形加四角控制点");
            for(const b of [rect,pen,clear]){
              assert.ok(b.innerHTML.startsWith('<svg viewBox="0 0 20 20" fill="none" stroke="currentColor"')
                &&b.innerHTML.includes('aria-hidden="true"'),"图标是 20 px 的内联 SVG，对读屏隐藏");
              assert.ok(!/#[0-9a-f]{3,8}/i.test(b.innerHTML),"图标不写死颜色，随按钮的默认色与选中色变化");
              assert.equal((b.innerHTML.match(/ stroke-width="/g)||[]).length===1,true,"描边宽度只写一次：写两次时浏览器取第一个");
            }
            assert.ok(rect.innerHTML.includes(' stroke-width="1.3"'),"标注框图标是细线矩形");
            """,
        )

    def test_selection_replace_pair_inputs_and_overlays_keep_their_own_r_and_b(self):
        _marks(
            """
            focusMode=true;Presenter.syncFocus();fit();
            const tool=id=>$("presenterToolSlot").querySelector('[data-presenter-tool="'+id+'"]');
            const state=()=>[Presenter.getTool(),tool("rect").attrs["aria-pressed"],tool("pen").attrs["aria-pressed"]];
            const quiet=["off","false","false"];
            for(const extra of [{target:{tagName:"TEXTAREA"}},{target:{tagName:"INPUT"}},{target:{isContentEditable:true}},
              {ctrlKey:true},{altKey:true},{metaKey:true},{isComposing:true}]){
              for(const key of ["r","b"])assert.ok(!document.dispatchKey(key,extra).defaultPrevented,"输入框和组合键里的按键不归演示工具");
            }
            assert.deepEqual(state(),quiet);
            $("selbar").classList.add("on");sel={pair:{}};
            document.dispatchKey("r");
            assert.deepEqual(sideEffects.selActions,["replace"],"选区上的 R 仍是「改为」");
            document.dispatchKey("b");
            assert.equal($("pairOn").checked,true,"选区上的 B 仍是「同时改」");
            assert.deepEqual(state(),quiet,"选区快捷键没有顺手打开演示工具");
            $("selbar").classList.remove("on");sel=null;
            for(const el of [modalEl,$("pinpop"),$("repbox"),$("skillList"),$("stylemenu")]){
              el.classList.add("on");document.dispatchKey("r");document.dispatchKey("b");
              assert.deepEqual(state(),quiet,"浮层打开时不误触");
              el.classList.remove("on");
            }
            focusComposer=true;document.dispatchKey("r");
            assert.deepEqual(state(),quiet,"浮动输入框打开时不误触");
            focusComposer=false;
            document.dispatchKey("b");
            assert.deepEqual(state(),["pen","false","true"],"没有选区和浮层时，B 才切到画笔");
            """,
            HOST_KEYDOWN,
        )

    def test_marks_locale_keys_exist_in_both_catalogs(self):
        zh = i18n.load_catalog("zh-CN")["messages"]
        en = i18n.load_catalog("en")["messages"]
        for key in MARKS_KEYS:
            self.assertIn(key, zh, f"zh-CN.json 缺少 {key}")
            self.assertIn(key, en, f"en.json 缺少 {key}")
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", en[key]), f"en.json 的 {key} 不得含中文")
        self.assertEqual(zh["viewer.presenter.rect"], "标注框")
        self.assertEqual(zh["viewer.presenter.pen"], "画笔")
        self.assertEqual(zh["viewer.presenter.clearPage"], "清除本页")
        titles = _run_presenter_program(
            [(CORE_START, CORE_END), (MARKS_START, MARKS_END)],
            "",
            """
            focusMode=true; Presenter.syncFocus(); fit();
            const button=(slotName,attr,value)=>$(slotName).children.find(b=>b.getAttribute(attr)===value);
            return [button("presenterToolSlot","data-presenter-tool","rect").title,
              button("presenterToolSlot","data-presenter-tool","pen").title,
              button("presenterActionSlot","data-presenter-action","clear-page").title];
            """,
            locale="en",
        )
        self.assertEqual(
            titles,
            [
                "Rectangle (R): drag a red box, kept per page",
                "Pen (B): draw freehand, kept per page",
                "Clear presentation marks on this page; annotations stay unchanged",
            ],
        )


if __name__ == "__main__":
    unittest.main()

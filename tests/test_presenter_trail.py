"""全屏演示指针拖线：起笔、跟随、停留、淡出与各类打断。

测试缝由 #246 / #247 工单约定，不加新的缝：

- 单元缝：`Presenter` 公开接口与 `#ae-presenter-layer` 上的手势事件，沿用 test_presenter_core 的
  Node 宿主。结果从公开接口、记录下来的画布调用和词典观察，不测私有函数。
- 浏览器缝：focus-mode 场景，真实按键、点击、拖动与页面截图的像素，见 e2e_browser.py 的 presenter_trail_checks。

替身只放在系统边界：时钟、定时器、动画帧和画布 2D 上下文。
"""

from __future__ import annotations

import re
import unittest

from tests.test_presenter_core import CORE_END, CORE_START, TEMPLATE, TRAIL_END, TRAIL_START, _run_presenter_program


def _between(source: str, start: str, end: str) -> str:
    a = source.index(start)
    return source[a : source.index(end, a)]


_BOUNDARY_STUBS = r"""
const assert=require("assert").strict;
// 时钟、定时器与动画帧：由测试拨动，不依赖真实时间。
let clock=0;
const performance={now:()=>clock};
let timerSeq=0;const timers=new Map();
const setTimeout=(fn,ms)=>{timers.set(++timerSeq,{fn,at:clock+ms});return timerSeq};
const clearTimeout=id=>timers.delete(id);
let frameSeq=0;const frames=new Map();
const requestAnimationFrame=fn=>{frames.set(++frameSeq,fn);return frameSeq};
const cancelAnimationFrame=id=>frames.delete(id);
// advance(ms)：按时序触发这段时间内到期的定时器，最后跑一轮已排队的动画帧。
function advance(ms){
  const until=clock+ms;
  for(;;){
    const due=[...timers].filter(([,x])=>x.at<=until).sort((a,b)=>a[1].at-b[1].at)[0];
    if(!due)break;
    clock=due[1].at;timers.delete(due[0]);due[1].fn();
  }
  clock=until;
  const pending=[...frames.values()];frames.clear();
  for(const fn of pending)fn();
}
// 画布 2D 上下文替身。content 是自上次清空以来画上的图形，等于「这块画布上现在看得见什么」；
// 每个图形记下位置 pts、颜色 style、透明度 alpha、线宽 width、线帽 cap、接合 join、画法 op 与圆点半径 radius。
Element.prototype.getContext=function(){
  if(this._2d)return this._2d;
  let path=null;
  const ctx=this._2d={
    globalAlpha:1,strokeStyle:"#000000",fillStyle:"#000000",lineWidth:1,lineCap:"butt",lineJoin:"miter",content:[],
    setTransform(){},save(){},restore(){},
    clearRect(x,y,w,h){ctx.content=[];ctx.cleared=[x,y,w,h]},
    beginPath(){path={style:"",alpha:1,width:1,cap:"butt",join:"miter",pts:[]}},
    moveTo(x,y){path.pts.push([x,y])},
    lineTo(x,y){path.pts.push([x,y])},
    arc(x,y,r){path.pts.push([x,y]);path.radius=r},
    stroke(){path.style=ctx.strokeStyle;path.op="stroke";finish()},
    fill(){path.style=ctx.fillStyle;path.op="fill";finish()},
  };
  const finish=()=>{
    Object.assign(path,{alpha:ctx.globalAlpha,width:ctx.lineWidth,cap:ctx.lineCap,join:ctx.lineJoin});
    ctx.content.push(path);path=null;
  };
  return ctx;
};
const trail=()=>Presenter.getCanvas("trail").getContext("2d");
"""


def _check_trail(expression: str) -> None:
    """核心在前、拖线切片在后；用 Node 断言报告具体失败行。"""
    _run_presenter_program(
        [(CORE_START, CORE_END), (TRAIL_START, TRAIL_END)],
        _BOUNDARY_STUBS,
        expression + "\nreturn true;",
    )


class PresenterTrailDrawingTests(unittest.TestCase):
    def test_drag_draws_from_the_arrow_tip_and_a_plain_move_draws_nothing(self):
        _check_trail(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            const layer=sr.getElementById("ae-presenter-layer");
            // 点击工具栏不落笔：工具栏不在稿件上，按下根本到不了绘制层。
            $("presenterStyleBtn").click();Presenter.closeMenu();
            assert.deepEqual(trail().content,[]);
            // 单纯移动不留线。
            layer.dispatch("pointermove",{clientX:700,clientY:162.5});
            assert.deepEqual(trail().content,[]);
            // 落笔在箭尖（鼠标位置）：稿件坐标 (0.25, 0.5)，即画布上的 CSS 像素 (200, 225)。
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            const [dot]=trail().content;
            assert.deepEqual(dot.pts,[[200,225]]);
            assert.deepEqual([dot.style,dot.alpha,dot.width,dot.cap],["#ff354b",1,5,"round"]);
            assert.deepEqual([dot.op,dot.radius],["fill",2.5],"只有一个点时是实心圆点，半径为线宽的一半");
            // 拖动时连续跟随。
            for(const [x,y] of [[500,275],[700,387.5],[700,162.5]])
              layer.dispatch("pointermove",{clientX:x,clientY:y});
            const [line]=trail().content;
            assert.deepEqual(line.pts,[[200,225],[400,225],[600,337.5],[600,112.5]]);
            assert.deepEqual([line.op,line.style,line.alpha,line.width,line.cap,line.join],
              ["stroke","#ff354b",1,5,"round","round"]);
            // 松手位置要补进轨迹：快速甩动时它比最后一次移动远，否则线停在松手点之前。
            // 稿件框 left 100、top 50、800×450；client (800, 300) 即 CSS 像素 (700, 250)。
            layer.dispatch("pointerup",{clientX:800,clientY:300});
            assert.deepEqual(trail().content[0].pts,[[200,225],[400,225],[600,337.5],[600,112.5],[700,250]]);
            """
        )


class PresenterTrailLifetimeTests(unittest.TestCase):
    def test_released_stroke_holds_600_ms_then_fades_900_ms_then_is_removed(self):
        _check_trail(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            const layer=sr.getElementById("ae-presenter-layer");
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            advance(2000);                                    // 按住多久都从松手那一刻起算
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            const alphaAfter=ms=>{advance(ms);return trail().content.map(s=>s.alpha)};
            assert.deepEqual(alphaAfter(599),[1]);            // 停留 600 ms
            assert.deepEqual(alphaAfter(1),[1]);
            assert.deepEqual(alphaAfter(225),[0.75]);         // 600 + 225：淡出四分之一
            assert.deepEqual(alphaAfter(225),[0.5]);
            assert.deepEqual(alphaAfter(225),[0.25]);
            assert.deepEqual(trail().content[0].pts,[[200,225],[600,225]]);   // 淡出期间轨迹不动
            assert.deepEqual(alphaAfter(225),[]);             // 1500 ms 后移除
            assert.deepEqual([timers.size,frames.size],[0,0]);                // 定时器与动画帧全部收尾
            """
        )

    def test_each_stroke_keeps_its_own_timeline(self):
        # 三笔交叠：第一笔松手 450 ms 后拖第二笔；1050 ms 时第一笔淡出一半，第三笔按下不松手。
        _check_trail(
            """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            const layer=sr.getElementById("ae-presenter-layer");
            const draw=y=>{layer.dispatch("pointerdown",{clientX:300,clientY:y});
              layer.dispatch("pointermove",{clientX:700,clientY:y});layer.dispatch("pointerup",{clientX:700,clientY:y})};
            const view=()=>trail().content.map(s=>[s.pts[0][1],s.alpha]);     // [起点纵坐标, 透明度]
            draw(275);
            advance(450);draw(162.5);
            assert.deepEqual(view(),[[225,1],[112.5,1]]);
            advance(600);
            layer.dispatch("pointerdown",{clientX:300,clientY:387.5});
            layer.dispatch("pointermove",{clientX:700,clientY:387.5});
            assert.deepEqual(view(),[[225,0.5],[112.5,1],[337.5,1]]);
            advance(225);
            assert.deepEqual(view(),[[225,0.25],[112.5,0.75],[337.5,1]]);     // 按住的一笔不淡出
            layer.dispatch("pointerup",{clientX:700,clientY:387.5});          // 1275 松手
            advance(225);
            assert.deepEqual(view(),[[112.5,0.5],[337.5,1]]);                 // 1500：第一笔移除，其余照常
            advance(225);
            assert.deepEqual(view(),[[112.5,0.25],[337.5,1]]);
            advance(375);                                                     // 2100：第二笔已移除，第三笔淡出四分之一
            assert.deepEqual(view(),[[337.5,0.75]]);
            advance(675);
            assert.deepEqual(view(),[]);                                      // 2775：第三笔移除
            assert.deepEqual([timers.size,frames.size],[0,0]);
            """
        )


# 打断与隔离用例共用的起点：全屏、指针开启。layer 是接收手势的绘制层，view() 给出各笔的横坐标与透明度。
_FOCUS_WITH_POINTER = """
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            const layer=sr.getElementById("ae-presenter-layer");
            const view=()=>trail().content.map(s=>[s.pts.map(p=>p[0]),s.alpha]);     // [各点横坐标, 透明度]
            """


class PresenterTrailInterruptionTests(unittest.TestCase):
    def test_switching_tool_mid_drag_ends_the_stroke_on_the_normal_schedule(self):
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            advance(450);
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointermove",{clientX:500,clientY:162.5});
            Presenter.setTool("off");                                    // 拖到一半关掉指针
            assert.deepEqual(view(),[[[200,600],1],[[200,400],1]]);
            // 鼠标仍按着：后续移动不再延长这一笔，松手也不新建一笔
            layer.dispatch("pointermove",{clientX:700,clientY:162.5});
            layer.dispatch("pointerup",{clientX:700,clientY:162.5});
            assert.deepEqual(view(),[[[200,600],1],[[200,400],1]]);
            advance(600);
            assert.deepEqual(view(),[[[200,600],0.5],[[200,400],1]]);    // 前一笔照常淡出，这一笔刚停留满
            advance(225);
            assert.deepEqual(view(),[[[200,600],0.25],[[200,400],0.75]]);
            advance(225);
            assert.deepEqual(view(),[[[200,400],0.5]]);
            advance(450);
            assert.deepEqual(view(),[]);
            assert.deepEqual([timers.size,frames.size],[0,0]);
            """
        )

    def test_page_change_removes_every_stroke_and_coming_back_restores_none(self):
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});     // 第二笔拖到一半
            layer.dispatch("pointermove",{clientX:500,clientY:162.5});
            assert.equal(trail().content.length,2);
            go(1);                                                        // 翻页：松手的与画到一半的一起清掉
            assert.deepEqual(trail().content,[]);
            assert.deepEqual([timers.size,frames.size],[0,0]);
            layer.dispatch("pointermove",{clientX:700,clientY:162.5});    // 鼠标仍按着：不串到新页
            layer.dispatch("pointerup",{clientX:700,clientY:162.5});
            assert.deepEqual(trail().content,[]);
            go(0);                                                        // 回到原页不恢复
            assert.deepEqual(trail().content,[]);
            advance(5000);
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            """
        )

    def test_leaving_focus_removes_every_stroke_and_re_entering_restores_none(self):
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});     // 第二笔拖到一半
            layer.dispatch("pointermove",{clientX:500,clientY:162.5});
            focusMode=false; Presenter.syncFocus();
            assert.deepEqual(trail().content,[]);
            assert.deepEqual([timers.size,frames.size],[0,0]);
            focusMode=true; Presenter.syncFocus(); fit(); Presenter.setTool("pointer");
            assert.deepEqual(trail().content,[]);
            advance(5000);
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            """
        )

    def test_page_turn_or_focus_exit_clears_strokes_that_nobody_is_drawing(self):
        # 最常见的路径：画完松手，再去翻页或退出。这时没有手势在进行，取消手势的处理函数帮不上忙。
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            const stroke=()=>{layer.dispatch("pointerdown",{clientX:300,clientY:275});
              layer.dispatch("pointermove",{clientX:700,clientY:275});
              layer.dispatch("pointerup",{clientX:700,clientY:275})};
            stroke();
            advance(700);                                   // 第一笔已进入淡出，第二笔在停留期
            stroke();
            assert.ok(Math.abs(view()[0][1]-8/9)<1e-9&&view()[1][1]===1,"第一笔在淡出，第二笔在停留");
            go(1);                                          // 翻页：没有手势在进行，两笔也都立即清掉
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            advance(5000);
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            stroke();
            focusMode=false; Presenter.syncFocus();         // 退出全屏：同样立即清掉
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            advance(5000);
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            """
        )

    def test_blur_and_pointer_interruptions_remove_only_the_stroke_in_progress(self):
        # 每轮先留一笔在停留期，再把第二笔拖到一半后打断。
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            for(const interrupt of [
              ()=>window.dispatch("blur"),
              ()=>layer.dispatch("pointercancel"),
              ()=>layer.dispatch("lostpointercapture")]){
              layer.dispatch("pointerdown",{clientX:300,clientY:275});
              layer.dispatch("pointermove",{clientX:700,clientY:275});
              layer.dispatch("pointerup",{clientX:700,clientY:275});
              layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
              layer.dispatch("pointermove",{clientX:500,clientY:162.5});
              interrupt();
              assert.deepEqual(view(),[[[200,600],1]],String(interrupt));   // 只去掉画到一半的一笔
              layer.dispatch("pointermove",{clientX:700,clientY:162.5});    // 鼠标仍按着：后续移动不留线
              layer.dispatch("pointerup",{clientX:700,clientY:162.5});
              assert.deepEqual(view(),[[[200,600],1]]);
              advance(1050);                                              // 松手的那一笔按原时间淡出
              assert.deepEqual(view(),[[[200,600],0.5]]);
              advance(450);
              assert.deepEqual(view(),[]);
            }
            assert.deepEqual([timers.size,frames.size],[0,0]);
            """
        )

    def test_a_release_the_page_never_saw_ends_the_stroke_like_a_release(self):
        # 移动时左键已松开（核心以 buttons 打断）：这一笔停在最后按住的位置，照常停留和淡出。
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:500,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275,buttons:0});
            assert.deepEqual(view(),[[[200,400],1]]);
            advance(1050);
            assert.deepEqual(view(),[[[200,400],0.5]]);
            advance(450);
            assert.deepEqual(view(),[]);
            assert.deepEqual([timers.size,frames.size],[0,0]);
            """
        )

    def test_relayout_drops_old_strokes_and_never_redraws_them(self):
        # 窗口尺寸变化：核心清空画布并发出 layout。已画的拖线不重绘，仍按着的拖动按新尺寸从下一点重新起笔。
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});     // 第二笔拖到一半
            layer.dispatch("pointermove",{clientX:500,clientY:162.5});
            frame._rect={left:50,top:20,width:1000,height:500};
            fit();
            assert.deepEqual(trail().content,[]);                          // 旧拖线不重绘
            assert.deepEqual([timers.size,frames.size],[0,0]);
            layer.dispatch("pointermove",{clientX:550,clientY:270});       // 仍按着：从下一点重新起笔
            assert.deepEqual(view(),[[[500],1]]);
            layer.dispatch("pointermove",{clientX:1050,clientY:270});
            layer.dispatch("pointerup",{clientX:1050,clientY:270});
            assert.deepEqual(trail().content[0].pts,[[500,250],[1000,250]]);
            advance(1500);
            assert.deepEqual([trail().content.length,timers.size,frames.size],[0,0,0]);
            """
        )

    def test_relayout_that_keeps_the_canvas_size_leaves_strokes_untouched(self):
        # 核心每次 fit() 都发出 layout，但稿件尺寸不变时并不清空画布（轮询、横幅等重画都会调用 fit()）。
        # 这种重新布局不能抹掉正在停留或淡出的拖线，也不能打断画到一半的一笔。
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            advance(450);
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});     // 第二笔拖到一半
            layer.dispatch("pointermove",{clientX:500,clientY:162.5});
            fit();                                                          // 尺寸不变的重新布局
            assert.deepEqual(view(),[[[200,600],1],[[200,400],1]]);
            layer.dispatch("pointermove",{clientX:700,clientY:162.5});     // 按住的一笔继续延伸
            layer.dispatch("pointerup",{clientX:700,clientY:162.5});       // 450 ms 松手
            assert.deepEqual(view(),[[[200,600],1],[[200,400,600],1]]);
            advance(600);
            assert.deepEqual(view(),[[[200,600],0.5],[[200,400,600],1]]);   // 1050：第一笔淡出一半，第二笔刚停留满
            advance(450);
            assert.deepEqual(view(),[[[200,400,600],0.5]]);                 // 1500：第一笔移除，第二笔淡出一半
            advance(450);
            assert.deepEqual(view(),[]);
            assert.deepEqual([timers.size,frames.size],[0,0]);
            """
        )


class PresenterTrailIsolationTests(unittest.TestCase):
    def test_fading_and_clearing_the_trail_leave_other_marks_and_storage_untouched(self):
        # marks 画布上先留一个标记（#248 的标注框与笔迹画在那里），再让拖线走完淡出、翻页、退出与重新布局。
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            const marks=Presenter.getCanvas("marks").getContext("2d");
            marks.strokeStyle="#ff354b";marks.lineWidth=3;marks.beginPath();marks.moveTo(40,30);marks.lineTo(300,200);marks.stroke();
            const marksBefore=JSON.stringify([marks.content,marks.cleared]);
            const stroke=()=>{layer.dispatch("pointerdown",{clientX:300,clientY:275});
              layer.dispatch("pointermove",{clientX:700,clientY:275});layer.dispatch("pointerup",{clientX:700,clientY:275});
              advance(1500)};
            stroke();
            stroke();go(1);go(0);
            stroke();focusMode=false;Presenter.syncFocus();focusMode=true;Presenter.syncFocus();fit();Presenter.setTool("pointer");
            stroke();fit();
            assert.deepEqual(trail().content,[]);
            assert.equal(JSON.stringify([marks.content,marks.cleared]),marksBefore);
            assert.deepEqual([sideEffects.storageWrites,sideEffects.sessionWrites,sideEffects.fetches,notes.length],[0,0,0,0]);
            """
        )

    def test_pointer_off_draws_nothing_and_leaves_the_fading_trail_to_finish(self):
        _check_trail(
            _FOCUS_WITH_POINTER
            + """
            layer.dispatch("pointerdown",{clientX:300,clientY:275});
            layer.dispatch("pointermove",{clientX:700,clientY:275});
            layer.dispatch("pointerup",{clientX:700,clientY:275});
            Presenter.toggleTool("pointer");                 // M 关闭指针
            assert.equal(Presenter.getTool(),"off");
            assert.equal(layer.style.getPropertyValue("pointer-events"),"none");   // 绘制层不再拦截，原有操作恢复
            layer.dispatch("pointerdown",{clientX:300,clientY:162.5});
            layer.dispatch("pointermove",{clientX:700,clientY:162.5});
            layer.dispatch("pointerup",{clientX:700,clientY:162.5});
            assert.deepEqual(view(),[[[200,600],1]]);      // 指针关闭后不再落笔
            advance(1500);
            assert.deepEqual(view(),[]);                    // 已画的拖线照常淡出
            """
        )


class PresenterTrailHelpTests(unittest.TestCase):
    def test_shortcut_help_describes_the_trail_in_both_languages(self):
        # 说明与快捷键帮助不进词典，按 data-ae-lang 整段维护；两种语言都要讲到拖线，以及停留与淡出的时长。
        help_box = _between(TEMPLATE.read_text(encoding="utf-8"), '<div class="modal" id="help">', "<script>")
        zh = _between(help_box, 'data-ae-lang="zh-CN"', 'data-ae-lang="en"')
        en = help_box[help_box.index('data-ae-lang="en"') :]
        for text in (zh, en):
            for seconds in ("0.6", "0.9"):
                self.assertIn(seconds, text)
        self.assertIn("指针拖线", zh)
        self.assertIn("按住鼠标左键", zh)
        self.assertIn("不留线", zh)
        self.assertIn("Pointer trail", en)
        self.assertIn("left mouse button", en)
        self.assertIn("draws nothing", en)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", en), "英文说明不得含中文")


if __name__ == "__main__":
    unittest.main()

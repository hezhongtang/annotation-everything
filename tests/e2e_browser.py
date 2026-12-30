"""浏览器端到端测试（真 Chrome）。测试专用依赖 playwright，skill 本身不依赖它。

  uv run --no-project --with playwright python tests/e2e_browser.py             # 全部注册场景
  uv run --no-project --with playwright python tests/e2e_browser.py --list     # 场景清单
  uv run --no-project --with playwright python tests/e2e_browser.py --only skill-i18n

场景注册表（稳定 ID、行为、fixture、隔离与旧参数别名）在 tests/e2e_scenarios.py，
无浏览器依赖、单元发现可导入；本文件只挂执行函数（SCENARIO_RUNNERS），两侧由
入口启动时的一致性检查把关。每个场景独立浏览器上下文与临时审阅目录，能单独运行。

覆盖：
1. 无服务（file://）：本地文件模式、刷新后批注仍在、两个标签页同时写不互相覆盖、CSP 拦住注入的内联事件、
   发现并导入旧版批注、导出、「交给 Agent」退回为复制；
2. 报告样式保真：:root 变量、外壳同名变量不渗入、body 布局写法不把幻灯片挤偏、rem 按报告根字号；
3. 有服务：落盘、刷新恢复、选中文字快捷删除 / 改为、快捷键与按键提示、输入框停靠底部、
   轮询不打断草稿、翻页草稿保留、「回到上次」提示、交给 Agent → wait 唤醒 → 处理中 → 已处理；
4. 断线暂存补传（同文不同标点两条都在、「交给 Agent」排在批注之后）；
5. 服务端写入失败（5xx）不丢、恢复后补传；孤立代理字符（半个 emoji）不卡住队列；
6. 服务卡死（SIGSTOP）：请求超时后转暂存，重启后补传；
7. 同一端口换成另一份审阅：切换后立刻写也不会写进别人的 notes.json；换回后补传；
8. 恶意网页写批注全部失败；导入带恶意 id / 内容的批注不执行脚本；旧版 Markdown 导入保留状态。
9. 语言：单文件内嵌词典；file:// 与服务模式都能加批注；计数覆盖 0/1/2；切换语言不写批注、不改审阅标识；auto 跟随浏览器语言。
10. 讲稿语言：英文讲稿在两种界面语言下逐页浏览（栏目标签跟界面，正文和时长跟讲稿）；缺页时 --lenient 显示空讲稿。
11. 双语导出与跨语言导入：中英文 Markdown 往返、页面↔CLI 互导、解析与界面语言无关、旧中文格式不退步、认不出的文字有明确提示。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

import e2e_scenarios as scenarios
import e2e_waits
from e2e_servers import CLEANUP, free_port, install, start_server, stop

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
FIXTURE = ROOT / "fixtures" / "sample"
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-e2e-home-")  # 测试不碰用户真实的审阅台账；子进程继承
os.environ["HOME"] = tempfile.mkdtemp(prefix="ae-e2e-user-")  # 技能扫描只使用合成目录
os.environ["USERPROFILE"] = os.environ["HOME"]
os.environ["CODEX_HOME"] = str(Path(os.environ["HOME"]) / ".codex")
os.environ["CLAUDE_SKILLS_DIR"] = str(Path(os.environ["HOME"]) / ".claude" / "skills")
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

import fsutil
import host_isolation
from tests.report_inputs import bind_verified_inputs

# 直跑本脚本（uv run …）与 verify.py 的浏览器组共用同一隔离协议：启动任何真实服务前先取宿主机资源锁；
# 被 verify.py 拉起时父入口已持锁，环境变量会让这次获取按借入处理，不会自锁
host_isolation.require_for_module("tests.e2e_browser")

# 等待层的超时识别：playwright 的 TimeoutError 视为「等待超时」，其他异常原样传播
e2e_waits.register_timeout_errors(PlaywrightTimeoutError)

install()  # 兜底清理：正常退出、未捕获异常、Ctrl-C 走 atexit，SIGTERM / SIGHUP 另接
CLEANUP.add_dir(Path(os.environ["AE_HOME"]))
CLEANUP.add_dir(Path(os.environ["HOME"]))
RESULTS: list[tuple[bool, str]] = []
STAGE = "document.getElementById('host').shadowRoot.getElementById('ae-stage')"


def ok(cond, label):
    RESULTS.append((bool(cond), label))
    print(("PASS  " if cond else "FAIL  ") + label, flush=True)


def describe_page(page):
    """仅在等待超时时读取页面状态。视频只附带数值和播放状态，不输出媒体地址。"""
    try:
        state = page.evaluate("""() => {
            const g = id => { const el = document.getElementById(id); return el ? el.textContent : null };
            const root = document.getElementById('host')?.shadowRoot, media = {};
            for (const id of ['videoPlayer', 'videoCompareBefore', 'videoCompareAfter']) {
                const v = root?.getElementById(id);
                if (!v?.currentSrc) continue;
                const label = root.getElementById(id === 'videoPlayer' ? 'videoFrame' : id + 'Frame');
                const readout = (label?.value ?? label?.textContent ?? '').match(/[0-9]+$/);
                media[id] = {currentTime:v.currentTime, duration:v.duration, paused:v.paused, seeking:v.seeking,
                             ended:v.ended, readyState:v.readyState, error:v.error?.code ?? 0,
                             frame:readout ? Number(readout[0]) : null};
            }
            return {mode: g('mode'), toast: g('toast'), hand: g('handState'),
                    notes: (g('nlist') || '').slice(0, 120), media};
        }""")
        snapshot = "mode=%r toast=%r handState=%r nlist=%r" % (
            state.get("mode"),
            state.get("toast"),
            state.get("hand"),
            state.get("notes"),
        )
        return snapshot + (" media=%r" % state["media"] if state.get("media") else "")
    except Exception as exc:  # 页面已关闭等：快照失败不能掩盖等待超时本身
        return "（页面快照失败：%s: %s）" % (type(exc).__name__, exc)


def wait_dom(page, expression, seconds, arg=None, condition=None):
    """等浏览器里的可观察状态（wait_for_function 浏览器侧自动重试），超时 False + 诊断。"""
    return e2e_waits.wait_dom(
        page, expression, seconds, arg=arg, condition=condition, describe=lambda: describe_page(page)
    )


def wait_poll(page, seconds=10, condition=None):
    """等一次页面轮询往返确实发生（GET /api/notes 请求与应答都到达）。"""
    return e2e_waits.wait_poll(page, seconds, condition=condition, describe=lambda: describe_page(page))


def wait_rev(page, before, seconds=10):
    """等页面应用一次新的服务端修订（全局 rev 离开基线），作为「轮询推进」的证据。"""
    return e2e_waits.wait_rev(page, before, seconds, describe=lambda: describe_page(page))


def wait_response(page, predicate, seconds, condition=None, action=None):
    """等下一个匹配的网络事件完成（expect_response 事件驱动，不靠固定间隔）。"""
    return e2e_waits.wait_response(
        page, predicate, seconds, condition=condition, describe=lambda: describe_page(page), action=action
    )


# 常用可观察条件的 JS 表达式（全部是页面自身的状态，不需要往页面加测试钩子）
JS_MODE_CLASS = "c => document.getElementById('mode').classList.contains(c)"
JS_TOAST_TEXT = "t => document.getElementById('toast').textContent.includes(t)"
JS_CARD_MORE = "n => document.querySelectorAll('#nlist [data-note]').length > n"
JS_LIST_TEXT = "t => document.getElementById('nlist').textContent.includes(t)"
JS_PAGE_IS = "n => localStorage.getItem('ae.' + RID + '.page') === String(n)"
JS_BATCHES_ON = "() => document.getElementById('batches').classList.contains('on')"


def wait_card(page, before, seconds=5, condition=None):
    """等批注列表出现新卡片：添加动作的可观察结果（比固定等待短，也不会误等）。"""
    return wait_dom(page, JS_CARD_MORE, seconds, arg=before, condition=condition or "批注列表出现新卡片")


def wait_mode(page, class_name, seconds=10, condition=None):
    """等 mode 徽标进入指定状态（server / offline / mismatch / old）。"""
    return wait_dom(
        page, JS_MODE_CLASS, seconds, arg=class_name, condition=condition or "mode 徽标进入 %r 状态" % class_name
    )


def wait_toast(page, text, seconds=10, condition=None):
    """等提示条出现指定文字（toast 文案是页面处理结果的直接证据）。"""
    return wait_dom(page, JS_TOAST_TEXT, seconds, arg=text, condition=condition or "提示条出现 %r" % text)


def wait_batches(page, text, seconds=8, condition=None):
    """等处理记录弹窗打开且载入了期望内容。

    openBatches 先显示弹窗，再经 GET /api/handoff 异步取全量历史：弹窗打开 ≠ 内容就绪，
    读 #batchList 前必须等内容（此前靠固定等待垫住这个时差）。
    """
    return wait_until(
        lambda: page.is_visible("#batches") and text in page.inner_text("#batchList"),
        page,
        seconds,
        condition=condition or "处理记录显示 %r" % text,
    )


def build(
    out: Path,
    report: Path = FIXTURE / "report.html",
    script: Path | None = FIXTURE / "script.md",
    name: str | None = None,
    locale: str | None = None,
    lenient: bool = False,
):
    cmd = [sys.executable, str(SCRIPTS / "build_viewer.py"), "--report", str(report), "--out", str(out)]
    if script:
        cmd += ["--script", str(script)]
    if name:
        cmd += ["--name", name]
    if locale:
        cmd += ["--locale", locale]
    if lenient:
        cmd += ["--lenient"]
    subprocess.run(cmd, check=True, capture_output=True)


def disk_notes(d: Path):
    f = d / "notes.json"
    return json.loads(f.read_text())["notes"] if f.exists() else []


def add_note(page, text, pin=None):
    """添加一条批注，并等到它作为新卡片出现在列表里（添加动作的可观察结果）。

    列表重绘是 mutate 的同步结果；服务模式下的落盘由调用方按磁盘状态另行等待。
    """
    before = page.locator("#nlist [data-note]").count()
    if pin:
        page.click('[data-act="pin"]')
        box = page.locator("#slide").bounding_box()
        page.mouse.click(box["x"] + box["width"] * pin[0], box["y"] + box["height"] * pin[1])
    page.fill("#ntext", text)
    page.click('[data-act="add"]')
    wait_card(page, before, condition="新批注 %r 出现在列表里" % text[:30])


def wait_until(cond, page, seconds: float, condition=None) -> bool:
    """有界轮询 Python 侧条件（磁盘文件、DOM 与磁盘的组合），超时 False + 诊断。

    每圈先做一次不等待的 evaluate，让 playwright 事件循环跑一圈：排队的网络
    事件（request / response 回调）及时进入测试侧计数器——时序与旧的
    wait_for_timeout 轮询一致，但不引入任何固定时间等待。
    """

    def probe():
        try:
            page.evaluate("() => null")
        except Exception:
            pass  # 页面跳转 / 关闭中的抖动让位给条件本身或后续异常路径
        return cond()

    return e2e_waits.bounded_poll(probe, seconds, condition=condition, describe=lambda: describe_page(page))


def go_page(page, n):
    page.select_option("#jump", str(n - 1))
    # render() 同步把当前页写进 localStorage（ae.<RID>.page），与界面语言无关
    wait_dom(page, JS_PAGE_IS, 5, arg=n, condition="翻页后当前页是第 %d 页" % n)


def drag_select(page, locator):
    """真实的鼠标拖选（报告在 Shadow DOM 里，locator 能穿透）。

    mouseup 的处理是同步的：选区条、待确认状态的出现与否在返回时已确定，
    由调用方按各自的可观察状态断言（不再垫固定等待）。
    """
    b = locator.bounding_box()
    y = b["y"] + min(12, b["height"] / 2)  # 第一行文字上，避免落在两行之间的空隙
    page.mouse.move(b["x"] + 2, y)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] - 2, y, steps=8)
    page.mouse.up()


def capture_screenshot(page, path):
    # 视口变化后等字体和布局帧就绪，避免截到 Chrome 尚未更新的合成帧。
    page.evaluate("""async () => {
        await document.fonts.ready;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }""")
    page.screenshot(path=str(path), animations="disabled")


def console_layout_checks(browser, tmp: Path):
    review, other = tmp / "console", tmp / "console-other"
    build(review, name="合成布局审阅")
    build(other)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    artifacts = os.environ.get("AE_LAYOUT_ARTIFACTS")
    output = Path(artifacts) if artifacts else None
    if output:
        output.mkdir(parents=True, exist_ok=True)
    try:
        page = ctx.new_page()
        page.goto((review / "index.html").as_uri())
        ready = page.locator("#sideToggle").count() == 1
        ok(ready, "标题栏提供三个抽屉与全屏入口")
        if not ready:
            return
        ok(page.inner_text("#reviewTitle") == "合成布局审阅", "标题栏显示审阅名")
        for locale in ("zh-CN", "en"):
            page.select_option("#localePick", locale)
            for width, height in ((1280, 800), (1440, 900)):
                page.set_viewport_size({"width": width, "height": height})
                metrics = page.evaluate("""() => {
                    const header = document.querySelector('header'), button = document.getElementById('handBtn');
                    const h = header.getBoundingClientRect(), b = button.getBoundingClientRect();
                    return {width: innerWidth, headerHeight: h.height, buttonTop: b.top, buttonBottom: b.bottom,
                            buttonRight: b.right, labelWidth: button.scrollWidth, buttonWidth: button.clientWidth,
                            fits: h.height <= 52 && b.top >= h.top && b.bottom <= h.bottom && b.right <= innerWidth
                                  && button.scrollWidth <= button.clientWidth};
                }""")
                ok(metrics["fits"], "%s：%spx 标题栏单行，主按钮完整显示（%s）" % (locale, width, metrics))
                page.locator("#modeSwitch").evaluate("el => el.hidden = false")
                ok(
                    page.evaluate("""() => {
                    const r = document.getElementById('modeSwitch').getBoundingClientRect();
                    const title = document.getElementById('reviewTitle').getBoundingClientRect();
                    const controls = document.querySelector('.layout-controls').getBoundingClientRect();
                    const hand = document.getElementById('handBtn').getBoundingClientRect();
                    return Math.abs((r.left + r.right) / 2 - innerWidth / 2) < 1
                           && title.right <= r.left && r.right <= controls.left && hand.right <= innerWidth;
                }"""),
                    "%s：%spx 分析模式插槽居中，标题与右侧按钮不重叠" % (locale, width),
                )
                page.locator("#modeSwitch").evaluate("el => el.hidden = true")
                if output:
                    stem = "%s.%s" % (width, locale)
                    (output / (stem + ".json")).write_text(json.dumps(metrics, indent=2), encoding="utf-8")
                    capture_screenshot(page, output / (stem + ".png"))
            for width in (720, 960):
                page.set_viewport_size({"width": width, "height": 780})
                page.locator("#modeSwitch").evaluate("el => el.hidden = false")
                metrics = page.evaluate("""() => {
                    const ids=['annotationMode','analysisMode','sideToggle','scriptToggle','panelToggle','focusBtn','handBtn'];
                    const targets=ids.map(id=>{
                        const element=document.getElementById(id),r=element.getBoundingClientRect();
                        const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                        return {id,inside:r.left>=0&&r.right<=innerWidth,hit:hit?.closest('button')?.id||null};
                    });
                    return {targets,fits:targets.every(target=>target.inside&&target.hit===target.id)};
                }""")
                ok(metrics["fits"], "%s：%spx 模式与抽屉按钮都可见且无遮挡（%s）" % (locale, width, metrics))
                page.locator("#modeSwitch").evaluate("el => el.hidden = true")
            page.set_viewport_size({"width": 1440, "height": 900})
        ok(
            page.locator("#modeSwitch").is_hidden() and page.locator("#analysisQueue").is_hidden(),
            "服务未支持分析时，模式切换和分析队列插槽隐藏",
        )
        page.fill("#ntext", "\n".join("合成的长批注意见" for _ in range(60)))
        ok(
            page.evaluate("""() => {
            const f = document.getElementById('nform').getBoundingClientRect();
            const p = document.getElementById('panelBody').getBoundingClientRect();
            const add = document.getElementById('addBtn').getBoundingClientRect();
            return f.bottom <= p.bottom + 1 && add.bottom <= p.bottom + 1;
        }"""),
            "长批注输入不挤出底部面板，添加按钮仍在面板内",
        )
        page.fill("#ntext", "")
        for toggle, panel, key in (
            ("sideToggle", "sidebar", "["),
            ("scriptToggle", "scriptPane", "]"),
            ("panelToggle", "panelBody", "\\"),
        ):
            page.click("#" + toggle)
            ok(page.locator("#" + panel).is_hidden(), "%s：鼠标收起抽屉" % toggle)
            page.reload()
            ok(page.locator("#" + panel).is_hidden(), "%s：刷新保留收起状态" % toggle)
            page.keyboard.press(key)
            ok(page.locator("#" + panel).is_visible(), "%s：快捷键展开抽屉" % toggle)
        page.fill("#ntext", "[ ] \\ f")
        page.keyboard.press("[")
        ok(page.locator("#sidebar").is_visible(), "输入框聚焦时不触发布局快捷键")
        page.fill("#ntext", "")
        page.keyboard.press("Escape")
        for toggle in ("sideToggle", "scriptToggle", "panelToggle"):
            page.click("#" + toggle)
        ok(
            page.locator("#seeList").is_visible() and page.locator("#scriptHandle").is_visible(),
            "抽屉收起后保留底部页签和讲稿展开条",
        )
        if output:
            capture_screenshot(page, output / "drawers-closed.png")
        page.goto((other / "index.html").as_uri())
        ok(
            page.locator("#sidebar").is_visible() and page.locator("#panelBody").is_visible(),
            "另一份审阅不继承本审阅的抽屉状态",
        )
        page.set_viewport_size({"width": 820, "height": 900})
        page.reload()
        ok(page.locator("#sidebar").is_hidden() and page.locator("#scriptPane").is_hidden(), "窄屏侧栏和讲稿默认收起")
        page.click("#scriptHandle")
        ok(
            page.evaluate("""() => document.getElementById('scriptPane').getBoundingClientRect().top
            >= document.getElementById('reportPane').getBoundingClientRect().bottom - 1"""),
            "窄屏展开讲稿后报告与讲稿上下排列",
        )
        if output:
            capture_screenshot(page, output / "narrow.png")
        page.click("#seeList")
        add_note(page, "窄屏合成批注")
        ok("窄屏合成批注" in page.inner_text("#nlist"), "窄屏仍能添加批注")
        page.click("#notesBtn")
        ok(page.is_visible("#allnotes"), "窄屏活动栏可打开全部批注")
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 390, "height": 844})
        mobile = page.evaluate("""() => {
            const b = document.getElementById('handBtn').getBoundingClientRect();
            return {fits: b.left >= 0 && b.right <= innerWidth && document.documentElement.scrollWidth === innerWidth,
                    buttonRight: b.right, documentWidth: document.documentElement.scrollWidth, viewport: innerWidth,
                    overflow: [...document.querySelectorAll('body *')].filter(el => el.getClientRects().length
                        && el.getBoundingClientRect().right > innerWidth + 1).slice(0, 8)
                        .map(el => ({tag: el.tagName, id: el.id, width: el.getBoundingClientRect().width}))};
        }""")
        ok(mobile["fits"], "390px 窄屏标题栏分行，主按钮和入口仍在视口内（%s）" % mobile)
        if output:
            capture_screenshot(page, output / "narrow-mobile.png")
    finally:
        ctx.close()


def presenter_pointer_checks(page):
    bar = page.get_by_role("toolbar", name="演示工具栏")
    pointer = bar.get_by_role("button", name="演示指针", exact=True)
    style = bar.get_by_role("button", name="指针款式")
    menu = bar.get_by_role("menu", name="选择指针款式")
    bar.wait_for(state="visible", timeout=3000)
    bounds = bar.bounding_box()
    ok(
        abs(bounds["x"] + bounds["width"] / 2 - page.viewport_size["width"] / 2) < 2
        and bounds["y"] > page.viewport_size["height"] * 0.8,
        "演示工具栏位于底部中央",
    )
    ok(pointer.get_attribute("aria-pressed") == "false" and "01" in style.inner_text(), "默认关闭指针，显示 01")
    style.click()
    ok(
        menu.get_by_role("menuitem").count() == 2 and menu.bounding_box()["y"] < bounds["y"],
        "款式菜单向上展开另外两款",
    )
    page.keyboard.press("Escape")
    ok(menu.is_hidden() and bar.is_visible(), "Esc 先关闭款式菜单")
    style.click()
    menu.get_by_role("menuitem", name="珊瑚折纸").click()
    ok(
        menu.is_hidden() and "04" in style.inner_text() and pointer.get_attribute("aria-pressed") == "true",
        "选择珊瑚折纸后收起菜单并启用指针",
    )
    for key in ("6", "1", "4"):
        page.keyboard.press(key)
        ok("0" + key in style.inner_text(), f"数字键 {key} 切换指针")
    cursor = page.locator("#presenterCursor")
    for direction, heading in (("下一页", "目录"), ("上一页", "示例咖啡")):
        bar.get_by_role("button", name=direction).click()
        ok(page.get_by_role("heading", name=heading).first.is_visible(), f"工具栏{direction}切到{heading}")
        page.mouse.move(640, 410)
        system_cursor = page.evaluate("""() => {
            let target = document.elementFromPoint(640, 410);
            if (target.shadowRoot) target = target.shadowRoot.elementFromPoint(640, 410);
            return getComputedStyle(target).cursor;
        }""")
        box = cursor.bounding_box()
        ok(
            box
            and abs(box["x"] + 6 - 640) < 1
            and abs(box["y"] + 6 - 410) < 1
            and box["width"] == box["height"] == 60
            and system_cursor == "none"
            and "04" in style.inner_text(),
            "深浅背景翻页保留单一指针，箭尖对齐鼠标",
        )
    if output := os.environ.get("AE_LAYOUT_ARTIFACTS"):
        capture_screenshot(page, Path(output) / "focus-pointer.png")
    page.mouse.down()
    page.mouse.move(790, 485, steps=6)
    page.mouse.up()
    ok(page.locator("#selbar").is_hidden() and page.locator("#nform").is_hidden(), "指针拖动不会打开选区或批注")
    page.keyboard.press("m")
    ok(cursor.is_hidden() and pointer.get_attribute("aria-pressed") == "false", "M 恢复系统指针")
    pointer.click()
    page.keyboard.press("p")
    ok(pointer.get_attribute("aria-pressed") == "false", "正式标注与演示工具互斥")
    page.keyboard.press("m")
    ok(pointer.get_attribute("aria-pressed") == "true", "M 从标注切回演示")
    bar.get_by_role("button", name="退出全屏").click()
    ok(wait_dom(page, "() => !document.fullscreenElement", 3) and bar.is_hidden(), "工具栏可退出全屏")
    page.mouse.move(640, 410)
    page.keyboard.press("f")
    bar.wait_for(state="visible", timeout=3000)
    ok(pointer.get_attribute("aria-pressed") == "false", "再次全屏时默认关闭演示指针")
    page.keyboard.press("m")
    ok(
        wait_dom(
            page,
            """() => {
                const cursor = document.getElementById('presenterCursor');
                const box = cursor.getBoundingClientRect();
                return !cursor.hidden && Math.abs(box.x + 6 - 640) < 1 && Math.abs(box.y + 6 - 410) < 1;
            }""",
            3,
            condition="全屏后鼠标静止时开启指针",
        ),
        "不移动鼠标，键盘开启指针后箭尖就在原位",
    )
    page.keyboard.press("s")
    ok(page.is_visible("#stylemenu"), "开启演示指针后仍可打开风格优化菜单")
    page.mouse.click(640, 410)
    page.keyboard.press("6")
    ok(page.is_hidden("#stylemenu") and "06" in style.inner_text(), "点击稿件收起风格菜单，数字键恢复切换指针")
    page.keyboard.press("m")


def _png_center_rgb(raw: bytes) -> tuple[int, int, int]:
    """解码 8 位 RGB/RGBA PNG 截图切片，返回中心像素 (r, g, b)。"""
    import zlib

    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    width = height = color_type = 0
    idat = bytearray()
    while pos < len(raw):
        length, kind = struct.unpack(">I4s", raw[pos : pos + 8])
        data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", data[:10])
            assert bit_depth == 8 and color_type in (2, 6), (bit_depth, color_type)
        elif kind == b"IDAT":
            idat.extend(data)
        elif kind == b"IEND":
            break
    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    raw_rows = zlib.decompress(bytes(idat))
    prev = bytearray(stride)
    rows: list[bytes] = []
    offset = 0
    for _ in range(height):
        flt = raw_rows[offset]
        offset += 1
        cur = bytearray(raw_rows[offset : offset + stride])
        offset += stride
        if flt == 1:
            for j in range(bpp, stride):
                cur[j] = (cur[j] + cur[j - bpp]) & 0xFF
        elif flt == 2:
            for j in range(stride):
                cur[j] = (cur[j] + prev[j]) & 0xFF
        elif flt == 3:
            for j in range(stride):
                left = cur[j - bpp] if j >= bpp else 0
                cur[j] = (cur[j] + ((left + prev[j]) >> 1)) & 0xFF
        elif flt == 4:
            for j in range(stride):
                a = cur[j - bpp] if j >= bpp else 0
                b = prev[j]
                c = prev[j - bpp] if j >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[j] = (cur[j] + pr) & 0xFF
        elif flt != 0:
            raise AssertionError(f"unsupported PNG filter {flt}")
        rows.append(bytes(cur))
        prev = cur
    cx, cy = width // 2, height // 2
    px = rows[cy][cx * bpp : cx * bpp + 3]
    return px[0], px[1], px[2]


def presenter_trail_checks(page):
    """#247 指针拖线：箭尖对齐、停留后淡出、连续两笔互不打断、翻页与退出清除、关指针恢复选区。

    结果取自页面截图的中心像素：redness = r - max(g, b)，红色拖线（#ff354b）约 180，白底与深色页约 0。
    采样前把鼠标移到稿件右上角，避免自定义指针遮住采样点。时间相关的结论都用逐次采样推出，不写固定睡等。
    """
    bar = page.get_by_role("toolbar", name="演示工具栏")
    pointer = bar.get_by_role("button", name="演示指针", exact=True)
    box = page.locator("#host #ae-frame").bounding_box()
    x0 = round(box["x"] + box["width"] * 0.25)
    xm = round(box["x"] + box["width"] * 0.45)
    x1 = round(box["x"] + box["width"] * 0.65)
    y1 = round(box["y"] + box["height"] * 0.55)
    y2 = round(box["y"] + box["height"] * 0.72)
    park = (round(box["x"] + box["width"] * 0.85), round(box["y"] + box["height"] * 0.20))

    def redness(x: int, y: int) -> int:
        rgb = _png_center_rgb(page.screenshot(clip={"x": x - 1, "y": y - 1, "width": 3, "height": 3}))
        return rgb[0] - max(rgb[1], rgb[2])

    def draw(y: int, x_end: int = x1, steps: int = 6) -> None:
        page.mouse.move(x0, y)
        page.mouse.down()
        page.mouse.move(x_end, y, steps=steps)
        page.mouse.up()
        page.mouse.move(*park)

    # 单纯移动、点击工具栏与款式菜单都不落笔。菜单向上展开，压在稿件下沿上方，所以也要采菜单项所在位置。
    page.keyboard.press("1")
    page.mouse.move(x0, y1)
    page.mouse.move(x1, y1, steps=6)
    page.mouse.move(*park)
    plain = [redness(x0, y1), redness(xm, y1)]
    ok(max(plain) <= 5, f"演示指针单纯移动不留线（{plain}）")
    bar.get_by_role("button", name="指针款式").click()
    item = bar.get_by_role("menu", name="选择指针款式").get_by_role("menuitem", name="珊瑚折纸")
    item_box = item.bounding_box()
    item.click()
    page.mouse.move(*park)
    clicked = [
        redness(x0, y1),
        redness(xm, y1),
        redness(round(item_box["x"] + item_box["width"] / 2), round(item_box["y"] + 14)),
    ]
    ok(max(clicked) <= 5, f"点击演示工具栏与款式菜单不落笔（{clicked}）")

    # 按住拖动：起笔在箭尖，拖到哪画到哪，线宽正常，且不触发选区或批注输入框。
    page.mouse.move(x0, y1)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=8)
    at_tip = redness(x0, y1)
    before_tip = redness(x0 - 5, y1)
    at_mid = redness(xm, y1)
    above_line = redness(xm, y1 - 8)
    ok(
        at_tip >= 140 and before_tip <= 5 and at_mid >= 140 and above_line <= 5,
        f"落笔与箭尖对齐，拖动时连续画出红线（tip={at_tip}, before={before_tip}, mid={at_mid}, above={above_line}）",
    )
    page.mouse.up()
    t_up = time.monotonic()
    page.mouse.move(*park)
    ok(page.locator("#selbar").is_hidden() and page.locator("#nform").is_hidden(), "拖线不触发文本选区或批注输入")

    # 松手后先停留、再逐渐淡出、最后移除。全程逐次采样，从样本推出三个阶段的时刻。
    samples: list[tuple[float, int]] = []

    def gone() -> bool:
        value = redness(xm, y1)
        samples.append((time.monotonic() - t_up, value))
        return value <= 5

    cleared = wait_until(gone, page, 4.0, condition="指针拖线淡出并完全移除")
    held = [t for t, value in samples if value >= 140]
    fading = [t for t, value in samples if 15 < value < 140]
    removed = samples[-1][0] if cleared else 0.0
    ok(
        cleared
        and bool(held)
        and held[-1] >= 0.5
        and bool(fading)
        and fading[0] <= 1.15
        and 1.25 <= removed <= 2.2
        and redness(x0, y1) <= 5,
        f"拖线松手后停留约 600 ms，再用约 900 ms 淡出并移除（最后全显 {held[-1] if held else None}s，"
        f"首次变淡 {fading[0] if fading else None}s，移除 {removed:.2f}s）",
    )

    # 连续两笔：第一笔开始淡出后再画第二笔，第二笔不重置也不清掉第一笔；第一笔按时移除时第二笔还在。
    page.keyboard.press("1")
    draw(y1)
    ok(
        wait_until(lambda: redness(xm, y1) < 135, page, 2.5, condition="第一笔进入淡出阶段"),
        "第一笔按自己的时间开始淡出",
    )
    page.keyboard.press("6")
    draw(y2)
    first_after = redness(xm, y1)
    second_fresh = redness(xm, y2)
    first_removed = wait_until(lambda: redness(xm, y1) <= 5, page, 2.5, condition="第一笔完全移除")
    second_kept = redness(xm, y2)
    second_removed = wait_until(lambda: redness(xm, y2) <= 5, page, 3.0, condition="第二笔随后完全移除")
    ok(
        40 <= first_after <= 150 and second_fresh >= 140 and first_removed and second_kept >= 100 and second_removed,
        f"连续两笔各按自己的时间淡出，互不打断（第一笔 {first_after}→移除，第二笔 {second_fresh}→{second_kept}→移除）",
    )

    # 翻页立即清掉拖线，不串到新页；深色页上同样能画；回到原页不恢复。
    draw(y1)
    ok(redness(xm, y1) >= 140, "翻页前拖线可见")
    page.keyboard.press("ArrowRight")
    page.get_by_role("heading", name="目录").first.wait_for(state="visible", timeout=3000)
    next_page_clean = redness(xm, y1)
    draw(y2)
    dark_trail = redness(xm, y2)
    page.keyboard.press("ArrowLeft")
    page.get_by_role("heading", name="示例咖啡").first.wait_for(state="visible", timeout=3000)
    back = [redness(xm, y1), redness(xm, y2)]
    ok(
        next_page_clean <= 5 and dark_trail >= 140 and max(back) <= 5,
        f"翻页清除拖线不串页，深色页可画，回到原页不恢复（新页 {next_page_clean}，深色页 {dark_trail}，返回 {back}）",
    )

    # 退出全屏再进入：拖线不恢复。
    draw(y1)
    bar.get_by_role("button", name="退出全屏").click()
    # 等原生全屏真正退出后再按 F，重新进入仍走原生全屏。主动退出后晚一帧到的
    # fullscreenchange 由页面忽略，见 test_late_native_exit_event_does_not_close_reentered_focus。
    ok(
        wait_dom(page, "() => !document.fullscreenElement", 3)
        and not page.evaluate("document.body.classList.contains('focus-mode')")
        and bar.is_hidden(),
        "退出全屏收起工具栏",
    )
    page.keyboard.press("f")
    bar.wait_for(state="visible", timeout=3000)
    after_return = redness(xm, y1)
    ok(after_return <= 5, f"退出全屏再进入不恢复拖线（{after_return}）")

    # 拖到一半按 M：立即停笔，不粘笔；已画的部分照常淡出。
    page.keyboard.press("m")
    page.mouse.move(x0, y1)
    page.mouse.down()
    page.mouse.move(xm, y1, steps=5)
    page.keyboard.press("m")
    page.mouse.move(x1, y1, steps=5)
    page.mouse.up()
    page.mouse.move(*park)
    drawn = redness((x0 + xm) // 2, y1)
    after_switch = redness(x1, y1)
    partial_removed = wait_until(
        lambda: redness((x0 + xm) // 2, y1) <= 5, page, 3.5, condition="切换工具时结束的拖线完全移除"
    )
    ok(
        pointer.get_attribute("aria-pressed") == "false" and drawn >= 140 and after_switch <= 5 and partial_removed,
        f"拖动中按 M 立即停笔不粘笔，已画部分照常淡出（已画 {drawn}，之后 {after_switch}）",
    )

    # 指针已关闭：拖动恢复为文本选区。
    drag_select(page, page.locator("#host h1").first)
    selbar_shown = page.is_visible("#selbar")
    page.keyboard.press("Escape")
    ok(
        selbar_shown and page.locator("#selbar").is_hidden() and bar.is_visible(),
        "指针关闭后拖动恢复文本选区，Esc 关闭选区条并保持全屏",
    )


def focus_mode_checks(browser, tmp: Path):
    review = tmp / "focus"
    report = tmp / "focus-contrast.html"
    report.write_text(
        (FIXTURE / "report.html")
        .read_text(encoding="utf-8")
        .replace("</style>", "#page-toc{background:#172033} #page-toc :is(h2,a){color:white}</style>"),
        encoding="utf-8",
    )
    build(review, report=report, locale="zh-CN")
    for fallback in (False, True):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        server = None
        try:
            if fallback:
                ctx.add_init_script(
                    "Element.prototype.requestFullscreen = () => Promise.reject(new Error('synthetic unavailable'))"
                )
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            if fallback:
                page.goto((review / "index.html").as_uri())
            else:
                port = free_port()
                server = start_server(review, port)
                page.goto(f"http://127.0.0.1:{port}/")
                ok(wait_mode(page, "server"), "全屏场景连接真实本地服务")
            ready = page.locator("#focusBtn").count() == 1
            ok(ready, "全屏专注入口存在（fallback=%s）" % fallback)
            if not ready:
                continue
            page.keyboard.press("6")
            page.keyboard.press("m")
            ok(page.get_by_role("toolbar", name="演示工具栏").is_hidden(), "普通窗口不启用演示工具")
            page.click("#focusBtn")
            ok(
                wait_dom(page, "() => document.body.classList.contains('focus-mode')", 3),
                "进入全屏专注（fallback=%s）" % fallback,
            )
            ok(
                wait_dom(page, "expected => Boolean(document.fullscreenElement) === expected", 3, arg=not fallback),
                "优先原生全屏，不可用时使用 CSS 退路",
            )
            ok(
                page.locator("header").is_hidden()
                and page.locator("#statusbar").is_hidden()
                and page.locator("#slide").is_visible(),
                "全屏收起常规页面控件",
            )
            before = disk_notes(review)
            presenter_pointer_checks(page)
            ok(disk_notes(review) == before, "演示指针不改变落盘批注")
            presenter_trail_checks(page)
            ok(disk_notes(review) == before, "指针拖线不改变落盘批注")
            page.keyboard.press("c")
            page.keyboard.type("m146")
            ok(page.input_value("#ntext") == "m146", "浮动输入框正常接收指针快捷键")
            page.fill("#ntext", "全屏合成批注")
            ok(page.evaluate("document.activeElement.id") == "ntext", "全屏 C 打开原有输入框")
            artifacts = os.environ.get("AE_LAYOUT_ARTIFACTS")
            if artifacts and not fallback:
                capture_screenshot(page, Path(artifacts) / "focus-composer.png")
            page.keyboard.press("Control+Enter")
            ok(wait_dom(page, "() => notes.some(n => n.text === '全屏合成批注')", 3), "全屏 Ctrl+Enter 成功添加批注")
            if not fallback:
                ok(
                    wait_until(lambda: any(n["text"] == "全屏合成批注" for n in disk_notes(review)), page, 5),
                    "全屏添加的批注经服务落盘",
                )
            page.keyboard.press("c")
            page.fill("#ntext", "全屏未完成草稿")
            page.keyboard.press("Escape")
            ok(
                page.locator("#nform").is_hidden() and page.evaluate("document.body.classList.contains('focus-mode')"),
                "Esc 先关闭浮动输入框，仍保留全屏",
            )
            page.keyboard.press("ArrowRight")
            page.keyboard.press("c")
            ok(page.input_value("#ntext") == "", "全屏翻页不把上一页草稿带进空白页")
            page.fill("#ntext", "第二页自己的草稿")
            page.keyboard.press("Escape")
            page.keyboard.press("ArrowLeft")
            page.keyboard.press("c")
            ok(page.input_value("#ntext") == "全屏未完成草稿", "全屏返回上一页恢复该页草稿")
            page.keyboard.press("Escape")
            page.keyboard.press("ArrowRight")
            page.keyboard.press("c")
            ok(page.input_value("#ntext") == "第二页自己的草稿", "全屏翻页保留目的页原有草稿")
            page.keyboard.press("Escape")
            page.keyboard.press("ArrowLeft")
            page.keyboard.press("p")
            ok(page.evaluate("markMode"), "全屏 P 进入标注")
            page.keyboard.press("Escape")
            ok(
                not page.evaluate("markMode") and page.evaluate("document.body.classList.contains('focus-mode')"),
                "Esc 先取消标注，仍保留全屏",
            )
            page.keyboard.press("p")
            stage_box = page.locator("#host #ae-stage").bounding_box()
            page.mouse.click(stage_box["x"] + stage_box["width"] * 0.4, stage_box["y"] + stage_box["height"] * 0.5)
            page.fill("#ntext", "全屏标注批注")
            page.keyboard.press("Control+Enter")
            mark = page.locator("#host .ae-pin:not(.pending)").first
            mark.click()
            ok(page.is_visible("#pinpop") and page.evaluate("focusMode"), "全屏点击已有标注只预览，保持专注")
            page.keyboard.press("Escape")
            ok(page.locator("#pinpop").is_hidden() and page.evaluate("focusMode"), "Esc 只关闭标注预览")
            mark.click()
            page.click('#pinpop [data-pp="edit"]')
            ok(not page.evaluate("focusMode") and page.is_visible("#etext"), "明确编辑标注时退出专注并显示原有编辑卡片")
            page.click('#nlist [data-act="cancel"]')
            page.keyboard.press("f")
            page.keyboard.press("s")
            ok(page.is_visible("#stylemenu"), "全屏 S 打开风格菜单")
            page.keyboard.press("1")
            ok(page.locator("#nform").is_visible(), "选择风格后可在全屏浮层写批注")
            page.keyboard.press("Escape")
            # 真实鼠标选中报告文字，沿用原有 D / R / C 与「同时改」的流程。
            for action in ("d", "r", "c"):
                drag_select(page, page.locator("#host h1").first)
                selected = page.is_visible("#selbar")
                ok(selected, "全屏选区浮层可见（%s）" % action.upper())
                if not selected:
                    continue
                page.keyboard.press(action)
                if action == "d":
                    page.keyboard.press("d")
                    ok(page.evaluate("notes.some(n => n.edit?.op === 'delete')"), "全屏 D 两次确认删除")
                elif action == "r":
                    page.fill("#repText", "合成改写标题")
                    page.keyboard.press("Enter")
                    ok(page.evaluate("notes.some(n => n.edit?.to === '合成改写标题')"), "全屏 R 改写选区")
                else:
                    page.fill("#ntext", "全屏选区引用批注")
                    page.keyboard.press("Control+Enter")
                    ok(
                        page.evaluate("notes.some(n => n.text === '全屏选区引用批注' && n.quote)"),
                        "全屏 C 引用选中文字添加批注",
                    )
            presenter_marks_checks(page, review)
            page.keyboard.press("ArrowRight")
            ok(page.evaluate("i") == 1, "全屏方向键翻页")
            page.keyboard.press("Escape")
            ok(wait_dom(page, "() => !document.body.classList.contains('focus-mode')", 3), "没有浮层时 Esc 退出全屏")
            ok(page.locator("header").is_visible() and not errors, "退出全屏恢复布局，无页面异常")
        finally:
            ctx.close()
            if server:
                stop(server)


# #248 演示标记画在缩放舞台旁的画布上。像素是页面渲染出的可见结果，从这里读，不读内部变量。
# 探针取图层里的第一个画布：演示核心按 marks、trail 的顺序往图层里放画布。顺序一改，
# 第一条正向断言（拖出红色标注框）就会失败，不会悄悄读成另一张画布。
MARKS_LAYER = "document.getElementById('host').shadowRoot.getElementById('ae-presenter-layer')"


def marks_ink(page):
    """演示标记画布上的颜色：覆盖面积（alpha 加权，CSS 像素）、外接框（CSS 像素，相对画布）和一个不透明像素的颜色。

    比较的是面积和外接框，不是逐像素个数：这里反复 getImageData 之后，Chrome 会把这块画布改成软件栅格化，
    同一组图形的边缘抗锯齿会跟着变（实测面积差 0.2% 以内、外接框不变），按像素个数比会把渲染方式的变化当成标记变了。
    """
    return page.evaluate(
        """() => {
            const canvas = ("""
        + MARKS_LAYER
        + """).querySelector('canvas');
            const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
            const k = devicePixelRatio || 1;
            let ink = 0, x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, color = null;
            for (let p = 0; p * 4 < data.length; p++) {
                const alpha = data[p * 4 + 3];
                if (!alpha) continue;
                const x = p % canvas.width, y = Math.floor(p / canvas.width);
                ink += alpha;
                x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x + 1); y1 = Math.max(y1, y + 1);
                if (!color && alpha === 255) color = [data[p * 4], data[p * 4 + 1], data[p * 4 + 2]];
            }
            return {ink: +(ink / 255 / (k * k)).toFixed(1), box: ink ? [x0 / k, y0 / k, x1 / k, y1 / k] : null, color};
        }"""
    )


def same_marks(actual, expected, tolerance=1.5):
    """两份画布读数是不是同一组标记：外接框各边对得上，覆盖面积相差不到 1%。"""
    if actual["box"] is None or expected["box"] is None:
        return actual["box"] == expected["box"]
    return all(abs(a - b) <= tolerance for a, b in zip(actual["box"], expected["box"])) and abs(
        actual["ink"] - expected["ink"]
    ) <= max(1.0, expected["ink"] * 0.01)


def marks_row_ink(page, fy):
    """横扫演示标记画布的一行，返回每段颜色的 [中点横坐标, 覆盖宽度]（CSS 像素）。

    覆盖宽度按 alpha 加权，与线条落在像素的哪个位置无关：3 px 的线读出 3，5 px 读出 5。
    """
    return page.evaluate(
        """fy => {
            const canvas = ("""
        + MARKS_LAYER
        + """).querySelector('canvas'), k = devicePixelRatio || 1;
            const data = canvas.getContext('2d').getImageData(0, Math.round(fy * canvas.height), canvas.width, 1).data;
            const runs = [];
            let ink = 0;
            for (let x = 0; x < canvas.width; x++) {
                const alpha = data[x * 4 + 3];
                ink += alpha / 255;
                if (ink && (!alpha || x === canvas.width - 1)) {
                    runs.push([+((x - ink / 2 + (alpha ? 1 : 0)) / k).toFixed(2), +(ink / k).toFixed(2)]);
                    ink = 0;
                }
            }
            return runs;
        }""",
        fy,
    )


def marks_ink_near(page, fx, fy, radius):
    """以稿件相对坐标 (fx, fy) 为中心、边长 2 × radius + 1 CSS 像素的方格里，颜色的覆盖面积（CSS 像素）。"""
    return page.evaluate(
        """([fx, fy, radius]) => {
            const canvas = ("""
        + MARKS_LAYER
        + """).querySelector('canvas'), k = devicePixelRatio || 1;
            const w = Math.round(radius * k), cx = Math.round(fx * canvas.width), cy = Math.round(fy * canvas.height);
            const data = canvas.getContext('2d').getImageData(cx - w, cy - w, 2 * w + 1, 2 * w + 1).data;
            let ink = 0;
            for (let p = 3; p < data.length; p += 4) ink += data[p] / 255;
            return +(ink / (k * k)).toFixed(2);
        }""",
        [fx, fy, radius],
    )


def presenter_marks_checks(page, review):
    """#248 标注框、画笔与清除本页：真实按键、点击、拖动，结果从演示标记画布的像素读出。

    第一页依次留下：框 A（0.25, 0.30 到 0.70, 0.70）、框 B（标点处 0.40, 0.50 到 0.52, 0.65）、
    折线笔迹（0.15, 0.78 起，含一段竖线）和圆点（0.85, 0.15）。坐标都是稿件框内的相对位置，各行扫描只穿过要量的线。
    结束时停在第一页、全屏内、没有绘制工具也没有浮层，交回给后续检查。
    """
    if not page.evaluate("FILE"):
        # 前面的步骤刚添加过批注：等它们都落盘再取基线，免得把在途写入算到演示标记头上。
        ok(
            wait_until(
                lambda: (
                    sorted(n["id"] for n in disk_notes(review)) == page.evaluate("() => notes.map(n => n.id).sort()")
                ),
                page,
                5,
                condition="已有批注全部落盘",
            ),
            "演示标记检查开始前，已有批注都已落盘",
        )
        disk_before = disk_notes(review)
    bar = page.get_by_role("toolbar", name="演示工具栏")
    pointer = bar.get_by_role("button", name="演示指针", exact=True)
    rect = bar.get_by_role("button", name="标注框", exact=True)
    pen = bar.get_by_role("button", name="画笔", exact=True)
    clear = bar.get_by_role("button", name="清除本页", exact=True)
    off = ["false", "false", "false"]

    def pressed():
        return [b.get_attribute("aria-pressed") for b in (pointer, rect, pen)]

    def settled(button, prop):
        # 按钮有 120 ms 的颜色过渡：等它自己的动画结束，再读计算样式。
        return button.evaluate(
            "(el, prop) => Promise.all(el.getAnimations().map(a => a.finished)).then(() => getComputedStyle(el)[prop])",
            prop,
        )

    def at(fx, fy):
        box = page.locator("#host #ae-stage").bounding_box()
        return box["x"] + box["width"] * fx, box["y"] + box["height"] * fy

    def drag(points):
        x, y = at(*points[0])
        page.mouse.move(x, y)
        page.mouse.down()
        for point in points[1:]:
            x, y = at(*point)
            page.mouse.move(x, y, steps=6)
        page.mouse.up()

    def cursor():
        x, y = at(0.5, 0.5)
        return page.evaluate(
            """([x, y]) => {
                let target = document.elementFromPoint(x, y);
                if (target.shadowRoot) target = target.shadowRoot.elementFromPoint(x, y);
                return getComputedStyle(target).cursor;
            }""",
            [x, y],
        )

    def formal():
        pins = page.locator("#host .ae-pin, #host .ae-region").evaluate_all(
            "els => els.map(el => [el.dataset.id, el.style.left, el.style.top, el.style.width, el.style.height])"
        )
        return page.evaluate("() => notes.map(n => [n.id, n.text, n.pin || null, n.edit || null])"), pins

    console = []

    def on_console(message):
        console.append(message.text)

    page.on("console", on_console)
    unsaved = page.evaluate("hasPrivateUnsaved()")
    formal_before = formal()
    ok(rect.count() == 1 and pen.count() == 1 and clear.count() == 1, "全屏工具栏提供标注框、画笔和清除本页")
    ok(
        pressed() == off and clear.is_disabled() and marks_ink(page)["ink"] == 0,
        "默认不选绘制工具；本页没有演示标记，清除本页不可用",
    )
    ok(
        settled(rect, "color") == settled(pointer, "color") and float(settled(clear, "opacity")) < 0.7,
        "标注框图标与演示指针同为默认白色；不可用的清除本页明显变暗",
    )

    page.keyboard.press("r")
    ok(pressed() == ["false", "true", "false"] and cursor() == "crosshair", "R 选中标注框，稿件上变成十字光标")
    ok(settled(rect, "color") == "rgb(22, 101, 52)", "选中的标注框图标是深绿色")
    rect.click()
    ok(pressed() == off, "再点一次标注框按钮取消选择")
    rect.click()
    pen.click()
    rect.click()
    ok(marks_ink(page)["ink"] == 0 and pressed() == ["false", "true", "false"], "点击工具栏按钮不绘图")
    rect.click()
    drag_select(page, page.locator("#host h1").first)
    ok(page.is_visible("#selbar"), "关掉绘制工具后，稿件上仍能拖出文字选区")
    rect.click()
    ok(
        page.is_hidden("#selbar") and page.is_hidden("#repbox") and pressed() == ["false", "true", "false"],
        "有旧选区时点击工具栏不重新弹出选区条",
    )

    box = page.locator("#host #ae-stage").bounding_box()
    drag([(0.7, 0.7), (0.25, 0.3)])
    ink = marks_ink(page)
    want = [0.25 * box["width"] - 1.5, 0.3 * box["height"] - 1.5, 0.7 * box["width"] + 1.5, 0.7 * box["height"] + 1.5]
    ok(
        ink["box"] is not None
        and all(abs(a - b) <= 1.5 for a, b in zip(ink["box"], want))
        and ink["color"] == [255, 53, 75]
        and page.is_hidden("#selbar"),
        "从右下往左上拖出红色 #FF354B 标注框，不产生文字选区",
    )
    runs = marks_row_ink(page, 0.4)
    ok(len(runs) == 2 and all(abs(run[1] - 3) <= 0.35 for run in runs), "框线宽 3 px")

    # 起笔点落在已有批注的标点上：演示层接住这次拖动，标点的预览和拖动都不发生。
    mark = page.locator("#host .ae-pin:not(.pending)").first
    pin_box = mark.bounding_box()
    pin_at = mark.evaluate("el => [el.style.left, el.style.top]")
    page.mouse.move(pin_box["x"] + pin_box["width"] / 2, pin_box["y"] + pin_box["height"] / 2)
    page.mouse.down()
    x, y = at(0.52, 0.65)
    page.mouse.move(x, y, steps=6)
    page.mouse.up()
    runs = marks_row_ink(page, 0.575)
    ok(
        page.is_hidden("#pinpop")
        and mark.evaluate("el => [el.style.left, el.style.top]") == pin_at
        and len(runs) == 4
        and all(
            abs(run[0] - edge) <= 1
            for run, edge in zip(
                runs, (0.25 * box["width"], 0.4 * box["width"], 0.52 * box["width"], 0.7 * box["width"])
            )
        )
        and all(abs(run[1] - 3) <= 0.35 for run in runs),
        "从已有批注的标点上起笔照样画框，不弹出批注预览，也不拖动标点",
    )

    page.keyboard.press("b")
    pen_cursor = cursor()
    ok(
        pressed() == ["false", "false", "true"]
        and pen_cursor.startswith('url("data:image/svg+xml,')
        and pen_cursor.endswith('") 10 10, crosshair'),
        "B 选中画笔，稿件上换成圆点光标",
    )
    before_menu = marks_ink(page)
    page.click("#presenterStyleBtn")
    ok(page.locator("#presenterStyleMenu").is_visible(), "画笔开启时可以打开指针款式菜单")
    page.mouse.click(*at(0.50, 0.20))
    ok(
        page.locator("#presenterStyleMenu").is_hidden() and same_marks(marks_ink(page), before_menu),
        "点稿件关掉指针款式菜单时不留下圆点",
    )
    drag([(0.15, 0.78), (0.15, 0.92), (0.35, 0.8), (0.5, 0.92), (0.65, 0.8)])
    x, y = at(0.85, 0.15)
    page.mouse.click(x, y)
    ok(
        all(marks_ink_near(page, fx, fy, 3) > 5 for fx, fy in ((0.15, 0.78), (0.35, 0.8), (0.5, 0.92), (0.65, 0.8)))
        and abs(marks_ink_near(page, 0.85, 0.15, 6) - 19.6) <= 1.5,
        "画笔沿拖动轨迹留下红色笔迹；单击不拖动留下一个直径 5 px 的圆点",
    )
    runs = marks_row_ink(page, 0.85)
    ok(
        any(abs(run[0] - 0.15 * box["width"]) <= 1 and abs(run[1] - 5) <= 0.35 for run in runs),
        "笔迹宽 5 px",
    )
    ok(not clear.is_disabled(), "画下标记后清除本页可用")

    first = marks_ink(page)
    page.keyboard.press("m")
    ok(pressed() == ["true", "false", "false"] and same_marks(marks_ink(page), first), "M 从画笔回到演示指针，标记不丢")
    page.keyboard.press("m")
    ok(pressed() == off and same_marks(marks_ink(page), first), "关闭演示工具后标记仍在")
    page.keyboard.press("b")
    page.keyboard.press("ArrowRight")
    ok(page.evaluate("i") == 1 and pressed() == ["false", "false", "true"], "翻页保留画笔")
    ok(marks_ink(page)["ink"] == 0 and clear.is_disabled(), "新一页不带上一页的演示标记")
    page.keyboard.press("r")
    drag([(0.2, 0.2), (0.5, 0.5)])
    ok(marks_ink(page)["ink"] > 0 and not clear.is_disabled(), "第二页画自己的标注框")
    page.keyboard.press("ArrowLeft")
    ok(
        page.evaluate("i") == 0 and same_marks(marks_ink(page), first),
        "回到第一页，框、笔迹和圆点原样恢复，第二页的框没有跟来",
    )

    wide = page.evaluate("() => (%s).getBoundingClientRect().width" % STAGE)
    page.set_viewport_size({"width": 1200, "height": 760})
    wait_dom(
        page,
        "w => Math.abs((%s).getBoundingClientRect().width - w) > 20" % STAGE,
        3,
        arg=wide,
        condition="窗口变化后稿件重新排版",
    )
    box = page.locator("#host #ae-stage").bounding_box()
    ink = marks_ink(page)
    want = [
        0.15 * box["width"] - 2.5,
        0.15 * box["height"] - 2.5,
        0.85 * box["width"] + 2.5,
        0.92 * box["height"] + 2.5,
    ]
    ok(
        box["width"] < wide - 20
        and ink["box"] is not None
        and all(abs(a - b) <= 1.5 for a, b in zip(ink["box"], want)),
        "窗口尺寸变化后，框、笔迹和圆点仍对准稿件上的原位置",
    )
    page.set_viewport_size({"width": 1440, "height": 900})
    wait_dom(
        page,
        "w => Math.abs((%s).getBoundingClientRect().width - w) < 1" % STAGE,
        3,
        arg=wide,
        condition="恢复窗口后稿件排回原尺寸",
    )
    ok(same_marks(marks_ink(page), first), "恢复窗口尺寸后，标记与原先一致")

    page.keyboard.press("Escape")
    ok(wait_dom(page, "() => !document.body.classList.contains('focus-mode')", 3), "没有浮层时 Esc 退出全屏")
    ok(
        not page.evaluate("() => (%s).checkVisibility()" % MARKS_LAYER) and marks_ink(page)["ink"] == 0,
        "退出全屏后演示标记隐藏",
    )
    # 退出原生全屏是异步的：等它真的退出再重新进入，否则退出完成的那一刻会把刚进入的全屏关掉。
    wait_dom(page, "() => !document.fullscreenElement", 3, condition="原生全屏退出完成")
    page.keyboard.press("f")
    bar.wait_for(state="visible", timeout=3000)
    ok(pressed() == off and same_marks(marks_ink(page), first), "重新进入全屏，恢复本页演示标记，绘制工具关闭")

    clear.click()
    ok(marks_ink(page)["ink"] == 0 and clear.is_disabled(), "清除本页移除本页的演示标记")
    ok(formal() == formal_before, "清除本页后，正式批注和标点不变")
    page.keyboard.press("ArrowRight")
    ok(marks_ink(page)["ink"] > 0 and not clear.is_disabled(), "其他页的演示标记保留")
    page.keyboard.press("ArrowLeft")
    ok(marks_ink(page)["ink"] == 0 and clear.is_disabled(), "清除过的页保持空白")

    heading = page.locator("#host h1").first
    drag_select(page, heading)
    page.keyboard.press("r")
    ok(page.is_visible("#repbox") and pressed() == off, "选区上的 R 仍是「改为」，不会切到标注框")
    page.keyboard.press("Escape")
    # 第 3 页的标题与讲稿有对应句：选中后 B 切换「同时改」，不切到画笔。
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    drag_select(page, page.locator("#host h2").first)
    pair_before = page.is_checked("#pairOn")
    page.keyboard.press("b")
    ok(
        page.is_visible("#selbar") and page.is_checked("#pairOn") != pair_before and pressed() == off,
        "选区上的 B 仍切换「同时改」，不会切到画笔",
    )
    page.keyboard.press("Escape")
    page.keyboard.press("Home")
    page.keyboard.press("c")
    typed = page.input_value("#ntext")
    page.fill("#ntext", "")
    page.keyboard.type("rb")
    typed_rb = page.input_value("#ntext") == "rb"
    page.fill("#ntext", typed)
    page.keyboard.press("Escape")
    # 浮动输入框打开期间工具栏是隐藏的，关掉它再读按钮状态。
    ok(typed_rb and pressed() == off, "浮动输入框里的 R、B 是文字，不切换工具")
    page.keyboard.press("h")
    page.keyboard.press("r")
    page.keyboard.press("b")
    ok(page.is_visible("#help") and pressed() == off, "说明浮层打开时不误触")
    page.keyboard.press("Escape")
    ok(page.is_hidden("#help") and page.evaluate("focusMode"), "Esc 关闭说明浮层，仍留在全屏")
    ok(formal() == formal_before, "画框、书写和切换工具都没有改动正式批注")

    page.keyboard.press("ArrowRight")
    ok(marks_ink(page)["ink"] > 0, "刷新前第二页仍有演示标记")
    page.reload()
    if not page.evaluate("FILE"):
        ok(wait_mode(page, "server"), "刷新后重新连上本地服务")
    page.click("#focusBtn")
    ok(wait_dom(page, "() => document.body.classList.contains('focus-mode')", 3), "刷新后重新进入全屏")
    bar.wait_for(state="visible", timeout=3000)
    ok(pressed() == off, "刷新后重新进入全屏：绘制工具关闭")
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    ok(page.evaluate("i") == 1 and marks_ink(page)["ink"] == 0 and clear.is_disabled(), "刷新后第二页的演示标记清空")
    page.keyboard.press("Home")
    ok(marks_ink(page)["ink"] == 0 and clear.is_disabled(), "刷新后第一页的演示标记清空")

    mark.click()
    ok(page.is_visible("#pinpop") and pressed() == off, "关闭绘制工具后，点击标点仍打开批注预览")
    page.keyboard.press("Escape")
    ok(page.is_hidden("#pinpop"), "Esc 关闭批注预览")
    ok(page.evaluate("hasPrivateUnsaved()") == unsaved, "演示标记不改变未保存状态")
    ok(not any("Content Security Policy" in text for text in console), "圆点光标的图片没有被内容安全策略拦下")
    page.remove_listener("console", on_console)
    if not page.evaluate("FILE"):
        ok(disk_notes(review) == disk_before, "画框、书写和清除本页都没有改动落盘批注")
    presenter_combined_checks(page, review)


def presenter_combined_checks(page, review):
    """#245 组合验证：#247 的拖线与 #248 的按页标记同处一页。

    画框和书写后按 M 拖线：拖线自己淡出，框与笔迹还在；翻页返回后框与笔迹仍在；
    第二页画框后回第一页「清除本页」，只清掉第一页，第二页与正式批注不变。
    拖线在不在取页面截图的像素，演示标记取标记画布的读数。结束时停在第一页、全屏内、工具全关。
    """
    bar = page.get_by_role("toolbar", name="演示工具栏")
    pointer = bar.get_by_role("button", name="演示指针", exact=True)
    clear = bar.get_by_role("button", name="清除本页", exact=True)
    served = page.url.startswith("http")

    def at(fx, fy):
        box = page.locator("#host #ae-stage").bounding_box()
        return box["x"] + box["width"] * fx, box["y"] + box["height"] * fy

    def redness(fx, fy):
        x, y = at(fx, fy)
        rgb = _png_center_rgb(page.screenshot(clip={"x": x - 1, "y": y - 1, "width": 3, "height": 3}))
        return rgb[0] - max(rgb[1], rgb[2])

    def trail_redness():
        # 采样点在拖线上、框与笔迹之外，也避开标点（0.40, 0.50）。
        return [redness(0.30, 0.55), redness(0.60, 0.55)]

    def drag(points):
        x, y = at(*points[0])
        page.mouse.move(x, y)
        page.mouse.down()
        for point in points[1:]:
            x, y = at(*point)
            page.mouse.move(x, y, steps=6)
        page.mouse.up()

    def park():
        # 自定义指针有 60 px 大：停到稿件右侧空白，不压住采样点和演示标记。
        page.mouse.move(*at(0.93, 0.55))

    def go(key, heading):
        page.keyboard.press(key)
        page.get_by_role("heading", name=heading).first.wait_for(state="visible", timeout=3000)

    def pins():
        return page.locator("#host .ae-pin, #host .ae-region").evaluate_all(
            "els => els.map(el => [el.dataset.id, el.style.left, el.style.top, el.style.width, el.style.height])"
        )

    first_pins, disk_before = pins(), disk_notes(review) if served else None

    # 第一页留下一个框（第 0.30 到 0.45 行）和一笔笔迹（第 0.72 行以下）。
    page.keyboard.press("r")
    drag([(0.20, 0.30), (0.60, 0.45)])
    page.keyboard.press("b")
    drag([(0.20, 0.80), (0.60, 0.85), (0.70, 0.72)])
    park()
    marks = marks_ink(page)
    ok(marks["ink"] > 0 and redness(0.40, 0.30) >= 140, "组合检查起点：第一页有框和笔迹")

    # 按 M 在第 0.55 行拖一条线：不压着框和笔迹，穿过两者之间的空白。
    page.keyboard.press("m")
    park()
    blank = trail_redness()
    drag([(0.25, 0.55), (0.65, 0.55)])
    park()
    seen = trail_redness()
    faded = wait_until(
        lambda: max(trail_redness()) <= max(blank) + 5, page, 4.0, condition="组合检查里的拖线淡出并移除"
    )
    ok(
        min(seen) - max(blank) >= 140 and faded,
        f"画框和书写后按 M 拖线，拖线照常淡出（背景 {blank}，画后 {seen}）",
    )
    ok(
        same_marks(marks_ink(page), marks) and redness(0.40, 0.30) >= 140,
        "拖线淡出后只剩框与笔迹",
    )

    # 正式标注按页各记一份：标点和框只属于所在页，换页后不能拿另一页的来比。
    go("ArrowRight", "目录")
    second_pins = pins()
    go("ArrowLeft", "示例咖啡")
    ok(same_marks(marks_ink(page), marks) and pins() == first_pins, "翻页返回后，框、笔迹和正式标注仍在")

    go("ArrowRight", "目录")
    page.keyboard.press("r")
    drag([(0.30, 0.35), (0.70, 0.55)])
    page.keyboard.press("m")
    other = marks_ink(page)
    go("ArrowLeft", "示例咖啡")
    ok(same_marks(marks_ink(page), marks) and not clear.is_disabled(), "回到第一页：框与笔迹仍在，可以清除本页")
    clear.click()
    ok(marks_ink(page)["ink"] == 0 and pins() == first_pins, "清除本页只移除第一页的演示标记")
    go("ArrowRight", "目录")
    ok(same_marks(marks_ink(page), other) and pins() == second_pins, "清除本页不影响第二页的演示标记和正式标注")
    ok(
        disk_before is None or disk_notes(review) == disk_before,
        "拖线、画框和清除本页都不改变落盘批注",
    )

    clear.click()
    go("ArrowLeft", "示例咖啡")
    page.keyboard.press("m")
    ok(pointer.get_attribute("aria-pressed") == "false", "组合检查结束：回到第一页，工具全关")


def inline_handoff_checks(browser, tmp: Path):
    """#244 批注栏「添加并交给 Agent 改稿」：单条直交、跨页合并、只添加、全屏内反馈与失败重试，
    一直验证到 notes.py claim / done 与处理记录。全部使用 fixtures/sample 的合成材料。"""
    import analysis_store
    import notes_store as store

    d = tmp / "inline-handoff"
    build(d)
    port = free_port()
    server = start_server(d, port)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    handoff_file = d / "handoff.json"
    app = "annotation-everything"

    def batches():
        return json.loads(handoff_file.read_text(encoding="utf-8"))["items"] if handoff_file.exists() else []

    def cli(*args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), *args], capture_output=True, text=True, timeout=30, check=True
        )

    def feedback(page):
        return page.inner_text("#addHandFeedbackText")

    def finish(seq, note_ids):
        """Agent 侧收尾：逐条标为已处理，再把这一批记为完成。"""
        for note_id in note_ids:
            cli("resolve", str(d), note_id, "--seq", str(seq), "--note", "合成改稿完成")
        return cli("done", str(d), "--seq", str(seq), "--summary", "第 %d 批合成改稿完成" % seq)

    JS_FEEDBACK = (
        "() => !document.getElementById('addHandFeedback').hidden "
        "&& document.getElementById('addHandFeedbackText').textContent"
    )
    try:
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="批注栏直交场景连接真实本地服务")
        ready = page.locator("#addHandBtn").count() == 1
        ok(ready, "批注栏提供「添加并交给 Agent 改稿」按钮")
        if not ready:
            return
        rid = json.loads((d / "review.json").read_text(encoding="utf-8"))["reviewId"]
        # 上次提交弹窗记住的改稿选项与弹窗写入的是同一份存储：这里预先记住「允许派发子代理」
        page.evaluate(
            "([key, value]) => localStorage.setItem(key, JSON.stringify(value))",
            [f"ae.{rid}.handOpts", {"target": "final", "sub": True, "fullCheck": False}],
        )

        # ── 单条直交：没有积累的批注时，输入一条点新按钮即交出含这一条的批次 ──
        ok(
            page.is_visible("#addBtn") and page.is_visible("#addHandBtn"),
            "普通审阅：批注栏内「添加批注」与「添加并交给 Agent 改稿」都可见",
        )
        ok(
            page.is_hidden("#addHandCount") and page.is_hidden("#addHandFeedback"),
            "没有可提交的批注时不显示条数，也没有状态行",
        )
        page.click('[data-act="pin"]')
        box = page.locator("#slide").bounding_box()
        page.mouse.click(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.5)
        page.fill("#nskills", "copy-editing")
        page.fill("#ntext", "封面：单条直交的合成意见")
        ok(page.inner_text("#addHandCount") == "共 1 条", "输入一条后按钮旁提示共 1 条")
        page.click("#addHandBtn")
        ok(
            wait_until(lambda: len(batches()) == 1, page, 6, condition="单条直交生成第 1 批"),
            "没有积累时交出含这一条的批次",
        )
        first = batches()[0] if batches() else {}
        added = [n for n in disk_notes(d) if n["text"] == "封面：单条直交的合成意见"]
        ok(
            first.get("status") == "pending" and first.get("openCount") == 1 and added,
            "第 1 批等待接收，只含这一条",
        )
        ok(
            first.get("allowSubagents") is True and first.get("target") == "final",
            "沿用上次提交记住的改稿选项",
        )
        ok(
            len(added) == 1
            and first.get("openIds") == [added[0]["id"]]
            and added[0]["page"] == 1
            and added[0]["target"] == "报告"
            and added[0].get("pin")
            and added[0].get("skills") == ["copy-editing"],
            "直交保存的批注与单独添加时字段相同：页码、对象、标注位置与技能",
        )
        ok(
            page.evaluate("i") == 0 and page.is_visible("#addBtn") and page.input_value("#ntext") == "",
            "提交后仍停留在原页，输入框清空，批注栏照常可用",
        )
        shown = wait_dom(page, JS_FEEDBACK, 6, condition="状态行显示这一批的批号、条数与交接状态")
        line = feedback(page)
        ok(shown and "第 1 批" in line and "共 1 条" in line and "等待接收" in line, "状态行：%s" % line)
        claimed = cli("claim", str(d))
        ok(claimed.returncode == 0, "Agent 接收第 1 批")
        received = json.loads(claimed.stdout) if claimed.returncode == 0 else {}
        ok(
            received.get("seq") == 1 and received.get("noteIds") == first.get("openIds"),
            "Agent 收到的正是这一条，且只出现一次",
        )
        ok(
            wait_dom(page, JS_FEEDBACK + ".includes('处理中')", 10, condition="认领后状态行显示处理中"),
            "状态行随实际交接状态更新为处理中",
        )

        # ── 只添加：两页各记一条，不产生提交；另备一条已处理、一条被分析搁住 ──
        go_page(page, 2)
        add_note(page, "目录：先记下，暂不提交")
        go_page(page, 3)
        add_note(page, "第三页：先记下，暂不提交")
        ok(
            wait_until(lambda: len(disk_notes(d)) == 3, page, 5, condition="两条「只添加」的批注落盘")
            and len(batches()) == 1,
            "只点「添加批注」仍只保存，不触发提交",
        )
        _, held = store.add(d, {"page": 3, "target": "报告", "text": "第三页：被分析搁住的意见"})
        analysis, round_no = analysis_store.start(d, held["id"], by="page")
        _, finished = store.add(d, {"page": 3, "target": "报告", "text": "第三页：已经处理过的意见"})
        store.set_status(d, finished["id"], "resolved", by="page")
        synced = wait_dom(
            page,
            "() => notes.some(n => n.status === 'held') && notes.some(n => n.status === 'resolved')",
            10,
            condition="页面同步到一条搁住、一条已处理的批注",
        )
        go_page(page, 4)
        ok(synced and page.inner_text("#addHandCount") == "已有 2 条待提交", "搁住、已处理与已交出的批注不计入待提交")

        # ── 跨页合并：前两页各一条未提交，这一页再输入一条，共 3 条 ──
        page.fill("#ntext", "第四页：连同前两页的一起交")
        ok(page.inner_text("#addHandCount") == "共 3 条", "提交前提示共 3 条（两条积累的加这一条）")
        page.click("#addHandBtn")
        ok(wait_until(lambda: len(batches()) == 2, page, 6, condition="跨页合并生成第 2 批"), "只生成 1 批")
        second = batches()[1] if len(batches()) > 1 else {}
        stash = [n["id"] for n in disk_notes(d) if n["text"].endswith("先记下，暂不提交")]
        newest = [n["id"] for n in disk_notes(d) if n["text"] == "第四页：连同前两页的一起交"]
        ok(
            second.get("openCount") == 3 and sorted(second.get("openIds") or []) == sorted(stash + newest),
            "第 2 批共 3 条：各页积累的两条加这一条，每条只出现一次",
        )
        ok(
            held["id"] not in (second.get("openIds") or [])
            and finished["id"] not in (second.get("openIds") or [])
            and first.get("openIds")[0] not in (second.get("openIds") or []),
            "搁住、已处理与已交出的批注不带入这一批",
        )
        wait_dom(page, JS_FEEDBACK + ".includes('第 2 批')", 6, condition="显示第二批结果")
        line = feedback(page)
        ok("第 2 批" in line and "共 3 条" in line and "等待接收" in line, "跨页合并后的状态行：%s" % line)
        ok(page.evaluate("i") == 3, "跨页合并后仍停留在第 4 页")
        finish(1, first["openIds"])
        # 搁住批注时排入的分析轮次早于第 2 批，Agent 必须先处理它。
        claimed_round = analysis_store.claim(d, by="Synthetic", seq=round_no)
        analysis_store.writeback(d, analysis["id"], round_no, claimed_round["baseRev"], [], by="Synthetic")
        received = cli("claim", str(d))
        ok(
            received.returncode == 0 and json.loads(received.stdout).get("noteIds") == second.get("openIds"),
            "Agent 收到三条，每条只出现一次",
        )
        page.keyboard.press("j")
        ok(
            wait_batches(page, "第 2 批", condition="处理记录列出第 2 批")
            and "第 1 批" in page.inner_text("#batchList"),
            "处理记录里有这两批",
        )
        page.keyboard.press("Escape")
        finish(2, second.get("openIds") or [])
        ok(
            wait_dom(page, JS_FEEDBACK + ".includes('已处理')", 10, condition="第 2 批处理后状态行显示已处理"),
            "Agent 处理完后状态行显示实际结果",
        )

        # ── 全屏：不退出全屏就能交出，并看到批号、条数与交接状态 ──
        go_page(page, 5)
        page.click("#focusBtn")
        ok(
            wait_dom(page, "() => document.body.classList.contains('focus-mode')", 3, condition="进入全屏专注"),
            "进入全屏",
        )
        page.keyboard.press("c")
        page.fill("#ntext", "第五页：全屏里直接交出")
        ok(
            page.is_visible("#addBtn") and page.is_visible("#addHandBtn"),
            "全屏浮动输入框里两个按钮都可操作",
        )
        page.click("#addHandBtn")
        ok(wait_until(lambda: len(batches()) == 3, page, 6, condition="全屏内直交生成第 3 批"), "全屏内直接交出")
        ok(
            page.evaluate("document.body.classList.contains('focus-mode') && i === 4"),
            "提交后仍停留在原页和原全屏状态",
        )
        shown = wait_dom(
            page,
            """() => {
                const status = document.getElementById('focusHandStatus');
                return status.getClientRects().length > 0 && status.textContent.includes('第 3 批');
            }""",
            6,
            condition="全屏底部提示条出现",
        )
        pill = page.inner_text("#focusHandStatus")
        ok(
            shown
            and page.get_by_role("toolbar", name="演示工具栏").is_visible()
            and "共 1 条" in pill
            and "等待接收" in pill,
            "全屏演示工具栏与批次状态同时可见：%s" % pill,
        )
        cli("claim", str(d))
        finish(3, batches()[2].get("openIds") or [])
        ok(
            wait_dom(
                page,
                "() => document.getElementById('focusHandStatus').textContent.includes('已处理')",
                10,
                condition="全屏提示条更新为已处理",
            ),
            "Agent 处理后，全屏内的提示条更新为实际状态",
        )
        page.click("#focusHandStatus")
        ok(wait_batches(page, "第 3 批", condition="全屏内打开处理记录"), "全屏内点提示条可查看处理记录")
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        ok(wait_dom(page, "() => !document.body.classList.contains('focus-mode')", 3), "退出全屏")

        # ── 连点只算一次；交接被拒时说明已保存、尚未交出，重试不重复 ──
        go_page(page, 6)
        rejected = {"handoff": 0, "notes": 0}

        def reject_handoff(route):
            rejected["handoff"] += 1
            route.fulfill(
                status=409,
                content_type="application/json",
                body=json.dumps(
                    {"error": "接收会话已变更（合成拒绝）", "code": "receiver-mismatch", "app": app},
                    ensure_ascii=False,
                ),
            )

        page.route("**/api/handoff", reject_handoff)
        before_notes, before_batches = len(disk_notes(d)), len(batches())
        page.fill("#ntext", "第六页：交接被拒后重试的意见")
        page.evaluate("() => { const b = document.getElementById('addHandBtn'); b.click(); b.click(); }")
        retriable = wait_dom(
            page, "() => !document.getElementById('addHandRetryBtn').hidden", 8, condition="出现重试按钮"
        )
        line = feedback(page)
        ok(
            retriable
            and rejected["handoff"] == 1
            and len(disk_notes(d)) == before_notes + 1
            and len(batches()) == before_batches,
            "连续点击只保存一条、只提交一次；交接被拒时不产生批次",
        )
        ok("已保存" in line and "接收会话已变更" in line, "交接失败时明确提示已保存、尚未交出：%s" % line)
        page.unroute("**/api/handoff", reject_handoff)
        page.click("#addHandRetryBtn")
        ok(
            wait_until(lambda: len(batches()) == before_batches + 1, page, 6, condition="重试后生成第 4 批"),
            "可以重试",
        )
        fourth = batches()[-1] if batches() else {}
        ok(
            fourth.get("openCount") == 1
            and len(disk_notes(d)) == before_notes + 1
            and rejected["handoff"] == 1
            and page.is_hidden("#addHandRetryBtn"),
            "重试只交出这一条：不重复添加批注，也不重复成批",
        )

        # ── 保存被拒：内容留在输入框，之前攒的批注不交出 ──
        def reject_add(route):
            if route.request.method != "POST":
                route.continue_()
                return
            rejected["notes"] += 1
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps(
                    {"error": "批注内容无效（合成拒绝）", "code": "bad-request", "app": app}, ensure_ascii=False
                ),
            )

        page.route("**/api/notes", reject_add)
        kept = "第六页：保存被拒的批注"
        page.fill("#ntext", kept)
        page.click("#addHandBtn")
        refused = wait_dom(page, JS_FEEDBACK + ".includes('没能保存')", 8, condition="状态行提示没能保存")
        ok(
            refused
            and page.input_value("#ntext") == kept
            and rejected["notes"] == 1
            and len(batches()) == before_batches + 1,
            "保存失败时内容留在输入框，不交出之前攒的批注",
        )
        page.unroute("**/api/notes", reject_add)
        page.click("#addHandBtn")
        merged = wait_until(
            lambda: batches()[-1].get("openCount") == 2 if batches() else False,
            page,
            6,
            condition="并入等待接收的第 4 批",
        )
        wait_dom(page, JS_FEEDBACK + ".includes('共 2 条')", 6, condition="显示合并后的条数")
        line = feedback(page)
        ok(
            merged and len(disk_notes(d)) == before_notes + 2 and len(batches()) == before_batches + 1,
            "恢复后重新提交：并入还在等待接收的第 4 批，不另起一批",
        )
        ok("第 4 批" in line and "共 2 条" in line, "并入后的状态行：%s" % line)

        # ── 英文界面：按钮、条数与状态行跟随语言 ──
        page.select_option("#localePick", "en")
        page.fill("#ntext", "English annotation")
        ok(
            page.inner_text("#addHandLabel") == "Add and hand to agent"
            and page.inner_text("#addBtn") == "Add annotation"
            and page.inner_text("#addHandCount") == "1 total",
            "英文界面显示对应文案与条数",
        )
        line = feedback(page)
        ok(line.startswith("Batch 4 (2 annotations)"), "英文状态行：%s" % line)
        page.select_option("#localePick", "zh-CN")
        page.fill("#ntext", "")
        cli("claim", str(d))
        finish(4, batches()[-1].get("openIds") or [])

        # 只有发起页断网。另一标签页拿到补传锁，先被拒，再补传同一次交接。
        page.route("**/api/notes", lambda route: route.abort())
        ok(wait_mode(page, "offline"), "发起页断线，另一标签页可继续补传")
        page.fill("#ntext", "另一标签页补传的合成意见")
        page.click("#addHandBtn")
        submit_id = page.evaluate("addHand.op.submitId")
        peer = ctx.new_page()
        peer.on("pageerror", lambda error: errors.append(str(error)))
        peer.route("**/api/handoff", reject_handoff)
        peer.goto(page.url)
        ok(
            wait_dom(page, "() => !document.getElementById('addHandRetryBtn').hidden", 10, condition="跨页收到拒绝")
            and "接收会话已变更" in feedback(page)
            and len(batches()) == 4,
            "别页补传被拒，发起页显示拒绝原因和重试入口",
        )
        peer.unroute("**/api/handoff", reject_handoff)
        page.click("#addHandRetryBtn")
        ok(
            wait_dom(page, JS_FEEDBACK + ".includes('第 5 批')", 10, condition="跨页收到成功回执")
            and "共 1 条" in feedback(page)
            and page.is_hidden("#addHandRetryBtn")
            and len(batches()) == 5
            and batches()[-1]["submitId"] == submit_id
            and len([n for n in disk_notes(d) if n["text"] == "另一标签页补传的合成意见"]) == 1,
            "别页重试成功，仍离线的发起页收到原提交的批号和条数，批注只保存一次",
        )
        peer.close()
        page.unroute("**/api/notes")
        ok(not errors, "全程无页面异常")

        # ── 本地文件模式连不到 Agent：批注照常保存，并说明原因 ──
        file_review = tmp / "inline-handoff-file"
        build(file_review)
        local = ctx.new_page()
        local.goto((file_review / "index.html").as_uri())
        wait_mode(local, "file", condition="本地文件模式就绪")
        local.fill("#ntext", "文件模式下的合成意见")
        local.click("#addHandBtn")
        ok(
            local.evaluate("notes.length") == 1 and "本地文件模式" in local.inner_text("#addHandFeedbackText"),
            "本地文件模式：批注照常保存，并说明没有交给 Agent 的原因",
        )
        local.close()
    finally:
        ctx.close()
        stop(server)


def review_overview_checks(browser, tmp: Path):
    workspace = tmp / "overview-workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True, capture_output=True)
    current, stopped, missing = [workspace / name for name in ("current", "stopped", "missing")]
    build(current, name="Synthetic current review")
    material = workspace / "synthetic-material"
    material.mkdir()
    report = material / "report.html"
    shutil.copyfile(FIXTURE / "report.en.html", report)
    record = {
        "schema": "ae-report-record/1",
        "generatedAt": "2026-11-03T12:00:00Z",
        "summary": "Revenue grew. <b>Review costs.</b>",
        "request": {
            "purpose": "Quarterly decision",
            "audience": "经营委员会",
            "coreQuestions": ["Why growth?", "Which costs?"],
        },
        "sources": [],
        "method": {},
        "links": {"report": "report.html", "sha256": {"report": hashlib.sha256(report.read_bytes()).hexdigest()}},
        "findings": [],
        "gaps": [],
        "checks": [],
        "openItems": [],
        "verdict": {},
    }
    (material / "report-record.json").write_text(json.dumps(record), encoding="utf-8")
    build(stopped, report=report, script=FIXTURE / "script.en.md", name="Synthetic stopped review")
    build(missing, name="Synthetic missing review")
    shutil.rmtree(missing)
    srv = start_server(current, free_port())
    port = json.loads((current / ".annotation-server.json").read_text())["port"]
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/#overview")
        ready = wait_dom(
            page,
            "() => document.getElementById('overviewList')?.querySelector('[data-review-id]') != null",
            8,
            condition="总览显示合成审阅列表",
        )
        ok(ready, "地址 #overview 直接打开审阅总览")
        if not ready:
            return
        detail = page.inner_text("#overviewDetail")
        ok(
            "（无摘要）" in detail and "示例咖啡 2030 年三季度经营回顾" in detail,
            "无记录审阅显示无摘要和报告封面真实标题",
        )
        ok(page.is_visible("#overviewBack") and page.is_visible("#overviewScope"), "总览提供范围切换和返回当前审阅")
        for state in ("running", "stopped", "invalid"):
            ok(page.locator('[data-overview-group="%s"]' % state).count() == 1, "总览显示 %s 分组" % state)
        stopped_id = json.loads((stopped / "review.json").read_text())["reviewId"]
        page.click('[data-review-id="%s"]' % stopped_id)
        ok("Synthetic stopped review" in page.inner_text("#overviewDetail"), "选择审阅后详情与列表一致")
        detail = page.inner_text("#overviewDetail")
        ok(
            all(
                text in detail
                for text in (record["summary"], "Quarterly decision", "经营委员会", "Why growth?", "Which costs?")
            ),
            "详情显示摘要、用途、读者和核心问题原文",
        )
        ok(
            record["summary"] in detail and page.locator("#overviewDetail b, #overviewDetail img").count() == 0,
            "核验记录中的 HTML 只显示为文字",
        )
        ok(
            "stopped" in page.inner_text("#overviewDetail") and str(workspace) not in page.inner_text("#overview"),
            "详情显示相对路径，不暴露工作区绝对路径",
        )
        start = page.locator("#overviewStart")
        ok(start.count() == 1, "已停审阅提供启动并打开操作")
        if start.count():
            pending = []
            ctx.route("**/api/overview/start", lambda route: pending.append(route))
            with page.expect_popup() as first_popup:
                start.click()
            empty = first_popup.value
            ok(
                wait_until(lambda: bool(pending), page, 5) and empty.url == "about:blank",
                "点击时同步预留新标签页，启动请求尚未完成",
            )
            ok(
                page.locator("#overviewStart").is_disabled() and "启动中" in page.inner_text("#overviewStart"),
                "等待启动时显示启动中并阻止重复点击",
            )
            pending.pop(0).fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps(
                    {
                        "app": "annotation-everything",
                        "code": "overview-start-failed",
                        "error": "Synthetic launch failure",
                    }
                ),
            )
            ok(wait_until(empty.is_closed, page, 5), "启动失败关闭预留的空白标签页")
            ok(
                page.locator("#overviewStart").is_enabled() and "重试" in page.inner_text("#overviewStartError"),
                "启动失败提供可重试提示并恢复操作",
            )
            for status, code, zh, en in (
                (409, "overview-port-busy", "请释放端口后重试", "Free the port and retry"),
                (404, "overview-review-unknown", "不在本机台账里", "not in the local ledger"),
                (409, "overview-review-invalid", "目录或标识已失效", "directory or identity is invalid"),
            ):
                with page.expect_popup() as failed_popup:
                    page.click("#overviewStart")
                failed = failed_popup.value
                if not wait_until(lambda: bool(pending), page, 5):
                    ok(False, "启动请求到达：" + code)
                    failed.close()
                    continue
                pending.pop(0).fulfill(
                    status=status,
                    content_type="application/json",
                    body=json.dumps(
                        {"app": "annotation-everything", "code": code, "error": "Synthetic recovery guidance"}
                    ),
                )
                ok(wait_until(failed.is_closed, page, 5), "失败关闭空白标签页：" + code)
                ok(
                    page.locator("#overviewStart").is_enabled() and zh in page.inner_text("#overviewStartError"),
                    "保留具体启动恢复提示：" + code,
                )
                page.click("#overviewBack")
                page.select_option("#localePick", "en")
                page.click("#overviewBtn")
                ok(
                    wait_dom(
                        page,
                        "text => document.getElementById('overviewStartError')?.textContent.includes(text)",
                        5,
                        arg=en,
                        condition="启动错误的英文恢复提示",
                    ),
                    "启动恢复提示随界面切换英文：" + code,
                )
                page.click("#overviewBack")
                page.select_option("#localePick", "zh-CN")
                page.click("#overviewBtn")
            with page.expect_popup() as second_popup:
                page.click("#overviewStart")
            opened = second_popup.value
            ok(wait_until(lambda: bool(pending), page, 5), "失败后可以再次发起启动")
            pending.pop(0).continue_()
            navigated = wait_until(lambda: opened.url.startswith("http://127.0.0.1:"), page, 10)
            owned = json.loads((Path(os.environ["AE_HOME"]) / "reviews.json").read_text())["reviews"][stopped_id][
                "port"
            ]
            ok(
                navigated and opened.url == f"http://127.0.0.1:{owned}/" and wait_mode(opened, "server"),
                "重试成功后在专属端口的新标签页打开目标审阅",
            )
            ok(opened.evaluate("window.opener === null"), "新审阅标签页不保留 opener")
            opened.close()
            ctx.unroute("**/api/overview/start")
        invalid = page.locator('[data-overview-group="invalid"] [data-review-id]').first
        invalid.click()
        ok(
            "serve.py forget " in page.inner_text("#overviewDetail") and page.locator("#overviewDetail a").count() == 0,
            "失效审阅只能复制清理命令，不能打开",
        )
        current_id = json.loads((current / "review.json").read_text())["reviewId"]
        page.click('[data-review-id="%s"]' % current_id)
        archive_available = page.locator("#overviewArchive").count() == 1
        ok(archive_available, "当前审阅详情提供归档操作")
        if not archive_available:
            return
        page.click("#overviewArchive")
        archived = wait_dom(
            page,
            "() => !document.getElementById('overviewArchiveBanner').hidden",
            8,
            condition="归档当前审阅后显示总览横幅",
        )
        ok(archived, "归档当前审阅后总览显示已归档横幅")
        if not archived:
            return
        ok(
            not page.is_checked("#overviewShowArchived")
            and page.is_visible("#overviewHiddenArchived")
            and page.locator('[data-overview-group="archived"] [data-review-id]').count() == 0,
            "已归档分组默认隐藏，只保留可展开提示",
        )
        page.click("#overviewExpandArchived")
        ok(
            page.is_checked("#overviewShowArchived")
            and page.locator('[data-overview-group="archived"] [data-review-id]').count() == 1,
            "展开提示打开开关并显示已归档审阅",
        )
        page.uncheck("#overviewShowArchived")
        page.click("#overviewBack")
        viewer_banner = wait_dom(
            page,
            "() => !document.body.classList.contains('overview-mode') && !document.getElementById('archiveBanner').hidden",
            5,
            condition="回到已归档审阅后显示对照页横幅",
        )
        ok(viewer_banner and page.is_visible("#ntext"), "已归档对照页仍显示批注区和取消归档按钮")
        page.click("#archiveUnarchive")
        restored = wait_dom(
            page,
            "() => document.getElementById('archiveBanner').hidden && document.getElementById('overviewArchiveBanner').hidden",
            8,
            condition="对照页取消归档后横幅消失",
        )
        ok(restored and not (current / ".annotation-archived").exists(), "对照页取消归档移除标记和两处横幅")
        page.click("#overviewBtn")
        page.click('[data-review-id="%s"]' % current_id)
        page.click("#overviewArchive")
        archived_again = wait_dom(
            page,
            "() => !document.getElementById('overviewArchiveBanner').hidden",
            8,
            condition="再次归档后可在总览撤销",
        )
        if archived_again:
            page.click("#overviewUnarchive")
        ok(
            archived_again
            and wait_dom(
                page,
                "() => document.getElementById('overviewArchiveBanner').hidden",
                8,
                condition="总览取消归档后横幅消失",
            ),
            "总览横幅也能取消归档",
        )
        page.click("#overviewBack")
        returned = wait_dom(
            page,
            "() => document.getElementById('overview').hidden && !document.body.classList.contains('overview-mode')",
            5,
            condition="hashchange 后恢复当前审阅",
        )
        ok(returned and page.is_visible("#ntext"), "返回当前审阅恢复批注界面")
        page.select_option("#localePick", "en")
        page.click("#overviewBtn")
        ok(
            wait_dom(
                page,
                """() => document.body.classList.contains('overview-mode')
                   && !document.getElementById('overview').hidden
                   && Array.from(document.querySelectorAll('#overviewDetail dt')).some(el => el.textContent === 'Status')
                   && document.querySelector('[data-overview-group="running"] h2')?.textContent.includes('Running')""",
                5,
                condition="hashchange 后总览详情和分组已按英文重绘",
            ),
            "英文界面的总览标题已翻译",
        )
        current_id = json.loads((current / "review.json").read_text())["reviewId"]
        page.click('[data-review-id="%s"]' % current_id)
        detail = page.inner_text("#overviewDetail")
        ok("(No summary)" in detail and "示例咖啡 2030 年三季度经营回顾" in detail, "英文无摘要提示保留中文封面原文")
        page.click('[data-review-id="%s"]' % stopped_id)
        detail = page.inner_text("#overviewDetail")
        ok(
            all(text in detail for text in ("Summary", "Purpose", "Audience", "Core questions", "经营委员会")),
            "英文详情翻译系统标签并保留核验记录原文",
        )
        system_copy = page.locator(
            ".overview-top, .overview-group h2, .overview-row-meta, "
            "#overviewDetail dt, #overviewDetail h3, .overview-actions"
        ).all_text_contents()
        ok(not any("\u4e00" <= char <= "\u9fff" for char in "".join(system_copy)), "英文总览的系统文案没有中文残留")
        artifacts = os.environ.get("AE_OVERVIEW_ARTIFACTS")
        if artifacts:
            output = Path(artifacts)
            output.mkdir(parents=True, exist_ok=True)
            # 行为断言完成后，用同一组合成审阅采集文档截图。
            # 保留真实列表与 API，只把安全用例的正文换成可读的报告样例。
            page.click("#overviewBack")
            page.wait_for_function("() => !document.body.classList.contains('overview-mode')")
            add_note(page, "请写清收入增长的对比期间（合成批注）")
            page.click("#handBtn")
            page.fill("#handMsg", "请同步核对报告和讲稿（合成提交）")
            page.click("#doHand")
            target_info = stopped / ".annotation-server.json"
            target_port = json.loads(target_info.read_text())["port"]
            target_url = f"http://127.0.0.1:{target_port}"
            response = ctx.request.post(
                target_url + "/api/server/stop",
                data={},
                headers={"Origin": target_url, "X-AE-Review": stopped_id, "Content-Type": "application/json"},
            )
            if not response.ok or not wait_until(lambda: not target_info.exists(), page, 5):
                raise RuntimeError("截图前未能停止合成目标审阅")
            archived_sample = workspace / "archived"
            build(archived_sample, name="Sample Coffee · Previous review")
            archived_id = json.loads((archived_sample / "review.json").read_text())["reviewId"]
            source_url = f"http://127.0.0.1:{port}"
            response = ctx.request.post(
                source_url + "/api/overview/archive",
                data={"reviewId": archived_id, "archived": True},
                headers={"Origin": source_url, "X-AE-Review": current_id, "Content-Type": "application/json"},
            )
            if not response.ok:
                raise RuntimeError("截图前未能归档合成样例")
            samples = (
                (
                    "zh-CN",
                    "zh",
                    "示例咖啡 · 三季度经营回顾",
                    "示例咖啡 · 成本复盘",
                    "汇总三季度经营表现，重点复核增长来源与成本变化。",
                    {
                        "purpose": "为下一季度经营安排提供依据",
                        "audience": "经营委员会",
                        "coreQuestions": ["收入增长由哪些因素带动？", "哪些成本需要进一步核实？"],
                    },
                ),
                (
                    "en",
                    "en",
                    "Sample Coffee · Q3 business review",
                    "Sample Coffee · Cost review",
                    "Review Q3 business performance, with a focus on growth drivers and changes in costs.",
                    {
                        "purpose": "Inform next quarter's operating plan",
                        "audience": "Operating committee",
                        "coreQuestions": ["What drove revenue growth?", "Which costs need further verification?"],
                    },
                ),
            )
            for locale, suffix, current_name, stopped_name, summary, request in samples:
                source_report = FIXTURE / ("report.en.html" if locale == "en" else "report.html")
                source_script = FIXTURE / ("script.en.md" if locale == "en" else "script.md")
                shutil.copyfile(source_report, report)
                record.update(summary=summary, request=request)
                record["links"]["sha256"]["report"] = hashlib.sha256(report.read_bytes()).hexdigest()
                (material / "report-record.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                build(current, report=source_report, script=source_script, name=current_name, locale=locale)
                build(stopped, report=report, script=source_script, name=stopped_name, locale=locale)
                page.goto(source_url + "/")
                page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
                page.select_option("#localePick", locale)
                page.click("#overviewBtn")
                page.wait_for_function(
                    "name => document.getElementById('overviewList').textContent.includes(name)", arg=stopped_name
                )
                page.click('[data-review-id="%s"]' % stopped_id)
                page.wait_for_function(
                    "summary => document.getElementById('overviewDetail').textContent.includes(summary)", arg=summary
                )
                page.locator("#toast").wait_for(state="hidden")
                page.screenshot(path=str(output / ("overview.%s.png" % suffix)))
    finally:
        info_path = stopped / ".annotation-server.json"
        if info_path.exists():
            info = json.loads(info_path.read_text())
            target_url = f"http://127.0.0.1:{info['port']}"
            try:
                health = ctx.request.get(target_url + "/api/health").json()
                if health.get("reviewId") == stopped_id:
                    ctx.request.post(
                        target_url + "/api/server/stop",
                        data={},
                        headers={"Origin": target_url, "X-AE-Review": stopped_id, "Content-Type": "application/json"},
                    )
                    wait_until(lambda: not info_path.exists(), page, 5, condition="回收总览启动的合成审阅服务")
            except Exception as error:
                ok(False, "总览启动服务清理失败：%s" % error)
        ctx.close()
        stop(srv)


def receiver_binding_checks(browser, tmp: Path):
    d = tmp / "receiver-binding"
    build(d)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "wakeup.py"),
            "bind",
            str(d),
            "--adapter",
            "wait",
            "--harness",
            "Claude Code",
            "--session",
            "browser-session-a",
        ],
        check=True,
        capture_output=True,
    )
    srv = start_server(d, free_port())
    port = json.loads((d / ".annotation-server.json").read_text())["port"]
    waiter = None
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        # 让页面自己注册的轮询定时器推进。等待者启动后仍等自然轮询，验证后台状态会自动出现。
        page.clock.install()
        poll_interval_ms = 4_000
        page.goto(f"http://127.0.0.1:{json.loads((d / '.annotation-server.json').read_text())['port']}/")
        wait_mode(page, "server")
        visible = page.locator("#receiver").count() > 0
        ok(visible, "页面常显接收方身份")
        if not visible:
            return
        text = page.inner_text("#receiver")
        ok(
            "Claude Code" in text and "browser-" in text and "接收不可用" in text,
            "harness、会话短标识与接收不可用状态同时可见",
        )
        page.click("#handBtn")
        ok("Claude Code" in page.inner_text("#handReceiver"), "提交前再次明确接收方")
        page.keyboard.press("Escape")
        add_note(page, "请简化这一页的标题（合成批注）")
        identity_flags = ["--harness", "Claude Code", "--session", "browser-session-a"]

        def start_waiter():
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(SCRIPTS / "notes.py"),
                    "wait",
                    str(d),
                    "--timeout",
                    "30",
                    "--interval",
                    ".1",
                    *identity_flags,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            CLEANUP.add(process)
            return process

        waiter = start_waiter()
        waiting = "() => document.getElementById('receiver').textContent.includes('等待中')"
        ok(wait_dom(page, waiting, 8), "真实绑定等待者启动后显示等待中")
        artifacts = Path(os.environ["AE_RECEIVER_ARTIFACTS"]) if os.environ.get("AE_RECEIVER_ARTIFACTS") else None
        if artifacts:
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / "receiver.zh.png"))
        page.select_option("#localePick", "en")
        ok(
            "Receiver: Claude Code" in page.inner_text("#receiver") and "Waiting" in page.inner_text("#receiver"),
            "切换英文只翻译接收状态，harness 与会话身份不变",
        )
        ok("browser-session-a" in page.get_attribute("#receiver", "title"), "完整会话标识可核对")
        if artifacts:
            page.screenshot(path=str(artifacts / "receiver.en.png"))
        page.click("#handBtn")
        page.fill("#handMsg", "Synthetic receiver batch")
        page.click("#doHand")
        out, err = waiter.communicate(timeout=15)
        CLEANUP.discard(waiter)
        ok(waiter.returncode == 0, "页面提交由绑定会话接收：" + (err if waiter.returncode else "batch 1"))
        page.clock.fast_forward(poll_interval_ms)
        ok(
            wait_dom(page, "() => document.getElementById('receiver').textContent.includes('Takeover unconfirmed')", 8),
            "仅等待进程领取而未确认接手时显示接手未确认",
        )
        confirmed = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "confirm", str(d), *identity_flags],
            capture_output=True,
            text=True,
            check=True,
        )
        ok(confirmed.returncode == 0, "绑定会话确认接手 batch 1")
        page.clock.fast_forward(poll_interval_ms)
        ok(
            wait_dom(page, "() => document.getElementById('receiver').textContent.includes('Processing')", 8),
            "确认接手后显示接收方与处理中状态",
        )
        shown = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "show", str(d), "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        nid = json.loads(shown.stdout)["notes"][0]["id"]
        subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "resolve", str(d), nid, *identity_flags],
            capture_output=True,
            check=True,
        )
        subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "done", str(d), "--seq", "1", *identity_flags],
            capture_output=True,
            check=True,
        )
        page.clock.fast_forward(poll_interval_ms)
        ok(
            wait_dom(
                page, "() => document.getElementById('receiver').textContent.includes('Receiving unavailable')", 8
            ),
            "批次收尾后保留接收方，无监听时显示接收不可用",
        )
        page.select_option("#localePick", "zh-CN")
        waiter = start_waiter()
        ok(wait_dom(page, waiting, 8), "下次等待仍归原会话")
        page.click("#handBtn")
        ok("等待中" in page.inner_text("#handReceiver"), "提交窗口显示当前等待状态")
        stop(waiter)
        waiter = None
        page.clock.fast_forward(poll_interval_ms)
        ok(
            wait_dom(page, "() => document.getElementById('receiver').textContent.includes('接收不可用')", 8)
            and "Claude Code" in page.inner_text("#receiver"),
            "停止等待不解除绑定、不自动改接收方",
        )
        ok(
            wait_dom(page, "() => document.getElementById('handReceiver').textContent.includes('接收不可用')", 4),
            "同一绑定停止等待后，已打开的提交窗口也更新接收状态",
        )
        page.keyboard.press("Escape")
        stop(srv)
        page.clock.fast_forward(poll_interval_ms)
        ok(wait_mode(page, "offline", 12) and "待确认" in page.inner_text("#receiver"), "服务断开后不沿用在线状态")
        srv = start_server(d, port)
        page.reload()
        wait_mode(page, "server")

        def old_service(route):
            response = route.fetch()
            data = response.json()
            data.pop("receiver", None)
            data["features"] = [f for f in data["features"] if f != "receiver-binding"]
            route.fulfill(response=response, json=data)

        page.route("**/api/notes", old_service)
        page.clock.fast_forward(poll_interval_ms)
        ok(
            wait_dom(page, "() => document.getElementById('receiver').textContent.includes('请升级')", 8),
            "旧版服务明确提示接收方未知",
        )
        page.unroute("**/api/notes", old_service)
        subprocess.run([sys.executable, str(SCRIPTS / "wakeup.py"), "unbind", str(d)], check=True, capture_output=True)
        stop(srv)
        srv = start_server(d, port)
        page.reload()
        wait_mode(page, "server")
        ok("未绑定接收方" in page.inner_text("#receiver"), "旧审阅未绑定时不猜测 harness")
        local = ctx.new_page()
        local.goto((d / "index.html").as_uri())
        ok("本地文件" in local.inner_text("#receiver"), "文件模式不冒充连接到任何 harness")
    finally:
        if waiter is not None and waiter.poll() is None:
            stop(waiter)
        ctx.close()
        stop(srv)


def review_overview_stop_checks(browser, tmp: Path):
    workspace, external = tmp / "stop-workspace", tmp / "stop-external"
    workspace.mkdir()
    external.mkdir()
    for directory in (workspace, external):
        subprocess.run(["git", "init", "-q", str(directory)], check=True, capture_output=True)
    host, peer, other = workspace / "host", workspace / "peer", external / "other"
    reviews = (
        (host, "Synthetic overview host"),
        (peer, "Synthetic archived peer"),
        (other, "Synthetic external review"),
    )
    for directory, name in reviews:
        build(directory, name=name)
    ids = {directory: json.loads((directory / "review.json").read_text())["reviewId"] for directory, _ in reviews}
    services = {directory: start_server(directory, free_port()) for directory, _ in reviews}
    bases = {
        directory: "http://127.0.0.1:" + str(json.loads((directory / ".annotation-server.json").read_text())["port"])
        for directory, _ in reviews
    }
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        ctx.add_init_script("Object.defineProperty(crypto, 'randomUUID', {value: undefined})")
        target = ctx.new_page()

        def registration(response):
            return (
                response.url.endswith("/api/server/save-protection")
                and response.ok
                and set(response.request.post_data_json or {}) == {"pageId", "clientId"}
            )

        with target.expect_response(registration) as opened:
            target.goto(bases[peer])
        wait_mode(target, "server")
        with target.expect_response(registration) as reloaded:
            target.reload()
        wait_mode(target, "server")
        previous = opened.value.request.post_data_json
        current = reloaded.value.request.post_data_json
        delayed_close = target.evaluate(
            """async ({reviewId, page}) => {
            const reply = await fetch('/api/server/save-protection', {method: 'POST',
              headers: {'Content-Type': 'application/json', 'X-AE-Review': reviewId},
              body: JSON.stringify({...page, closing: true})});
            return reply.status;
        }""",
            {"reviewId": ids[peer], "page": previous},
        )
        registrations = json.loads((peer / ".annotation-save-pages.json").read_text())["pages"]
        ok(
            previous["pageId"] != current["pageId"]
            and previous["clientId"] == current["clientId"]
            and delayed_close == 200
            and current["pageId"] in registrations,
            "无 randomUUID 时可登记，刷新后旧文档延迟关闭不注销新文档",
        )
        page = ctx.new_page()
        page.goto(bases[host] + "/#overview")
        wait_mode(page, "server")

        def row(directory):
            return page.locator('[data-review-id="%s"]' % ids[directory])

        def stop_state(state, seconds=8):
            return wait_dom(
                page,
                "state => document.getElementById('overviewStopStatus')?.dataset.state === state",
                seconds,
                arg=state,
                condition="总览停止状态 " + state,
            )

        def accept_stop():
            messages = []

            def accept(dialog):
                messages.append(dialog.message)
                dialog.accept()

            page.once("dialog", accept)
            page.locator("#overviewStop").click()
            return messages[0]

        row(peer).click()
        page.locator("#overviewArchive").click()
        page.locator("#overviewShowArchived").check()
        row(peer).click()
        ok(
            row(peer).locator("xpath=ancestor::section[@data-overview-group='archived']").count() == 1
            and page.locator("#overviewStop").is_enabled(),
            "归档但运行中的审阅可停止",
        )
        ok(row(other).count() == 0 and services[other].poll() is None, "本工作区不列出范围外的运行中审阅")

        held = []

        def delay_save(route):
            if route.request.method != "POST":
                route.continue_()
            elif route.request.headers.get("x-ae-save-token"):
                held.append(route)
            else:
                route.abort("connectionfailed")

        target.route("**/api/notes", delay_save)
        annotation = "合成批注：停止前需补传"
        add_note(target, annotation)
        ok(wait_mode(target, "offline"), "目标断线时将改动暂存到浏览器")
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("#overviewStop").click()
        ok(
            services[peer].poll() is None and page.locator("#overviewStopStatus").count() == 0,
            "取消确认时不停止目标审阅",
        )
        message = accept_stop()
        ok(
            "Synthetic archived peer" in message
            and ids[peer][:8] in message
            and "后台活动" in message
            and "专属端口" in message,
            "停止前明确目标、后台活动和保留范围",
        )
        if not wait_until(lambda: bool(held), page, 8, condition="异源目标页收到挑战并补传"):
            ok(False, "目标页补传请求未到达")
            return
        ok(
            stop_state("stopping")
            and page.locator("#overviewStop").is_disabled()
            and services[host].poll() is None
            and services[peer].poll() is None,
            "等待保存回执期间显示停止中并保留两份服务",
        )
        held.pop(0).fulfill(
            status=400, json={"app": "annotation-everything", "code": "bad-note", "error": "Synthetic save rejection"}
        )
        ok(
            stop_state("incomplete")
            and "未能补传" in page.inner_text("#overviewStopStatus")
            and services[peer].poll() is None
            and annotation not in [n["text"] for n in disk_notes(peer)],
            "目标补传被拒后报告未完全停止，保留目标服务",
        )
        target.unroute("**/api/notes", delay_save)

        page.locator("#overviewBack").click()
        add_note(page, "合成批注：托管总览的审阅仍可写入")
        ok(wait_until(lambda: len(disk_notes(host)) == 1, page, 5), "其他审阅部分失败后托管审阅仍可保存")
        page.select_option("#localePick", "en")
        page.locator("#overviewBtn").click()
        row(peer).click()
        ok(
            "Stop incomplete" in page.inner_text("#overviewStopStatus")
            and page.locator("#overviewStop").inner_text() == "Retry stop",
            "切换语言后对应审阅仍显示失败和重试",
        )
        accept_stop()
        ok(
            stop_state("stopped")
            and wait_until(lambda: services[peer].poll() is not None, page, 5)
            and [n["text"] for n in disk_notes(peer)] == [annotation]
            and not target.is_closed(),
            "重试补传同一改动后确认目标停止，原标签页仍在",
        )
        ok(
            page.locator("#overviewStop").count() == 0 and page.locator("#overviewStart").is_enabled(),
            "已停止审阅提供显式启动，不再显示停止操作",
        )

        page.select_option("#overviewScope", "all")
        row(other).click()
        accept_stop()
        ok(
            stop_state("stopped")
            and wait_until(lambda: services[other].poll() is not None, page, 5)
            and services[host].poll() is None,
            "本机全部可以停止范围内另一工作区的审阅，无需打开其对照页",
        )
        row(host).click()
        message = accept_stop()
        ok(
            "hosts the overview" in message
            and stop_state("stopped")
            and wait_until(lambda: services[host].poll() is not None, page, 5),
            "明确选择托管总览的审阅后，页面收到真实停止结果",
        )
    finally:
        ctx.close()
        for process in services.values():
            stop(process)


def review_overview_stop_scope_checks(browser, tmp: Path):
    workspace, outside = tmp / "batch-workspace", tmp / "batch-outside"
    for root in (workspace, outside):
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    host, archived, peer, late, stopped, invalid = [
        workspace / name for name in ("host", "archived", "peer", "late", "stopped", "invalid")
    ]
    other = outside / "other"
    directories = (host, archived, peer, late, stopped, invalid, other)
    for directory in directories:
        build(directory, name="Synthetic " + directory.name, locale="zh-CN")
    ids = {directory: json.loads((directory / "review.json").read_text())["reviewId"] for directory in directories}
    shutil.rmtree(invalid)
    services, ports = {}, {}

    def start(directory):
        if directory in services:
            stop(services[directory])
        if directory not in ports:
            ports[directory] = free_port()
        services[directory] = start_server(directory, ports[directory])
        return f"http://127.0.0.1:{ports[directory]}"

    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        host_url = start(host)
        archived_url = start(archived)
        start(peer)
        start(other)
        before_manifest = (archived / "review.json").read_bytes()
        ledger_path = Path(os.environ["AE_HOME"]) / "reviews.json"
        owned_port = json.loads(ledger_path.read_text())["reviews"][ids[archived]]["port"]
        protected = ctx.new_page()
        with protected.expect_response(lambda r: r.url.endswith("/api/server/save-protection") and r.ok):
            protected.goto(archived_url)
        wait_mode(protected, "server")
        page = ctx.new_page()
        page.goto(host_url + "/#overview")
        wait_mode(page, "server")
        scope, button = page.locator("#overviewScope"), page.locator("#overviewStopAll")
        status, retry = page.locator("#overviewBatchStatus"), page.locator("#overviewBatchRetry")
        requests = []

        def observe_request(request):
            if request.method == "POST" and request.url.endswith("/api/overview/stop"):
                body = request.post_data_json
                requests.append((body["reviewId"], body["scope"]))

        page.on("request", observe_request)

        def unconfirmed_reply(route):
            rid = route.request.post_data_json["reviewId"]
            if rid == ids[peer]:
                route.fetch()
                route.abort("connectionfailed")
            elif rid == ids[other]:
                before = json.loads((other / ".annotation-stop.json").read_text())["revision"]
                route.fetch()
                route.fulfill(
                    status=200,
                    json={
                        "app": "annotation-everything",
                        "reviewId": rid,
                        "state": "incomplete",
                        "stop": {
                            "reviewId": rid,
                            "state": "incomplete",
                            "stopId": None,
                            "revision": before,
                            "components": {"http": {"state": "incomplete", "error": "stop-status-unconfirmed"}},
                            "incompleteReasons": {"http": "stop-status-unconfirmed"},
                        },
                    },
                )
            else:
                route.continue_()

        page.route("**/api/overview/stop", unconfirmed_reply)

        def result(directory):
            return page.locator('[data-batch-review="%s"]' % ids[directory])

        def batch_state(state, seconds=8):
            return wait_dom(
                page,
                "s => document.getElementById('overviewBatchStatus').dataset.state === s",
                seconds,
                arg=state,
                condition="批量停止结果 " + state,
            )

        def count(number):
            return wait_dom(
                page,
                "n => document.getElementById('overviewStopAll').textContent.includes(n)",
                5,
                arg=str(number),
                condition="停止入口目标数 " + str(number),
            )

        def confirm_batch(accept=True):
            messages = []

            def confirm(dialog):
                messages.append(dialog.message)
                dialog.accept() if accept else dialog.dismiss()

            page.once("dialog", confirm)
            button.click()
            return messages[0]

        page.locator('[data-review-id="%s"]' % ids[archived]).click()
        page.locator("#overviewArchive").click()
        page.locator("#overviewHiddenArchived").wait_for()
        ok(
            count(3)
            and "本工作区" in button.inner_text()
            and page.locator('[data-review-id="%s"]' % ids[archived]).count() == 0,
            "本工作区入口计入隐藏的归档运行中审阅，排除已停、失效和范围外审阅",
        )
        message = confirm_batch(False)
        ok(
            "本工作区" in message
            and "3 份" in message
            and "已归档" in message
            and not requests
            and page.locator("#overviewBatch").is_hidden(),
            "确认说明目标范围、数量和归档规则，取消后保持服务运行",
        )

        held = []

        def delay_save(route):
            if route.request.method != "POST":
                route.continue_()
            elif route.request.headers.get("x-ae-save-token"):
                held.append(route)
            else:
                route.abort("connectionfailed")

        protected.route("**/api/notes", delay_save)
        annotation = "合成批注：批量停止前补传"
        add_note(protected, annotation)
        wait_mode(protected, "offline")
        confirm_batch()
        if not wait_until(lambda: bool(held), page, 8, condition="归档审阅收到批量保存挑战"):
            ok(False, "归档审阅收到批量保存挑战")
            return
        ok(
            batch_state("stopping")
            and button.is_disabled()
            and result(archived).get_attribute("data-state") == "stopping",
            "目标等保存回执时显示停止中并阻止重复批量停止",
        )
        button.evaluate("button => button.click()")
        ok(
            wait_until(
                lambda: services[peer].poll() is not None and result(peer).get_attribute("data-state") == "stopped",
                page,
                5,
                condition="响应断开后从总览核对另一份审阅已停止",
            )
            and services[host].poll() is None
            and (ids[host], "workspace") not in requests,
            "停止响应断开后凭目标终态确认成功，托管总览的审阅最后请求",
        )
        start(late)
        page.locator("#overviewRefresh").click()
        page.locator('[data-review-id="%s"]' % ids[late]).wait_for()
        scope.select_option("all")
        page.locator('[data-review-id="%s"]' % ids[other]).wait_for()
        ok(
            "本工作区" in status.inner_text() and result(late).count() == 0 and result(other).count() == 0,
            "刷新与切换范围后保留原批量的目标和范围",
        )
        page.locator("#overviewBack").click()
        page.select_option("#localePick", "en")
        page.locator("#overviewBtn").click()
        # 返回总览会异步刷新；等本次语言重绘完成，不能读取隐藏期间留下的旧文本。
        ok(
            wait_dom(
                page,
                """() => {
            const text = document.getElementById('overviewBatchStatus').textContent;
            return text.includes('Batch stop in progress') && text.includes('This workspace');
        }""",
                5,
                condition="批量停止结果按英文重绘并保留原工作区范围",
            ),
            "进行中的结果随界面切换英文",
        )
        held.pop(0).fulfill(
            status=400, json={"app": "annotation-everything", "code": "bad-note", "error": "Synthetic save rejection"}
        )
        protected.unroute("**/api/notes", delay_save)
        if not batch_state("incomplete", 13):
            ok(False, "批量停止部分完成")
            return
        ok(
            "partially complete" in status.inner_text()
            and "2/3 stopped" in status.inner_text()
            and "could not save all queued changes" in result(archived).inner_text()
            and wait_until(lambda: services[host].poll() is not None, page, 5)
            and services[archived].poll() is None
            and services[late].poll() is None
            and services[other].poll() is None,
            "部分失败保留逐项原因，已确认结果保留在原总览，新增和范围外审阅不受影响",
        )
        ok(
            sorted(requests) == sorted((ids[d], "workspace") for d in (host, archived, peer))
            and retry.is_disabled()
            and str(ids[host]) in page.inner_text("#overviewBatchRecovery"),
            "同一批每个目标只请求一次，托管服务停止后显示恢复方式",
        )
        start(host)
        page.reload()
        if not wait_until(retry.is_enabled, page, 8, condition="重启托管审阅并刷新后可重试"):
            ok(False, "重启托管审阅并刷新后可重试")
            return
        ok(
            "2/3 stopped" in status.inner_text() and result(archived).get_attribute("data-state") == "incomplete",
            "刷新原标签页后恢复同一批的失败项和已确认结果",
        )
        scope.select_option("all")
        page.locator('[data-review-id="%s"]' % ids[other]).wait_for()
        retry.click()
        if not batch_state("stopped", 13):
            ok(False, "仅重试失败项后全部确认停止")
            return
        ok(
            requests[-1:] == [(ids[archived], "workspace")]
            and len(requests) == 4
            and wait_until(lambda: services[archived].poll() is not None, page, 5)
            and services[host].poll() is None
            and not protected.is_closed()
            and [note["text"] for note in disk_notes(archived)] == [annotation],
            "失败重试仍用原范围，只停止失败项并完成保存保护",
        )
        entry = json.loads(ledger_path.read_text())["reviews"][ids[archived]]
        ok(
            entry["port"] == owned_port
            and (archived / "review.json").read_bytes() == before_manifest
            and (archived / ".annotation-archived").is_file(),
            "批量停止保留台账、专属端口、审阅和归档标记",
        )

        ok(count(3) and "on this machine" in button.inner_text(), "本机全部包含跨工作区审阅和后来启动的审阅")
        message = confirm_batch()
        ok(
            "All on this machine" in message and "3 running reviews" in message,
            "本机全部确认显示所选范围和重新核对后的数量",
        )
        ok(
            batch_state("stopped", 13)
            and "3/3 stopped" in status.inner_text()
            and all(wait_until(lambda: services[d].poll() is not None, page, 5) for d in (host, late, other))
            and sorted(requests[4:]) == sorted((ids[d], "all") for d in (host, late, other)),
            "本机全部核对 HTTP 未确认项的终态，且不重复停止前一批的目标",
        )
        ok(count(0) and button.is_disabled(), "没有运行中的审阅时禁用批量入口")

        lone_url = start(other)
        page.goto(lone_url + "/#overview")
        ok(count(1) and button.is_enabled(), "工作区只有一份运行中审阅时仍可批量停止")
        confirm_batch()
        ok(
            batch_state("stopped", 13)
            and "1/1" in status.inner_text()
            and wait_until(lambda: services[other].poll() is not None, page, 5),
            "单份批量也在确认实际退出后才报告全部停止",
        )
    finally:
        ctx.close()
        for process in services.values():
            stop(process)


def review_stop_after_restart_checks(browser, tmp: Path):
    review = tmp / "restart-review"
    build(review, name="Synthetic restart review")
    port = free_port()
    base = f"http://127.0.0.1:{port}/"

    def registration(response, pending=False):
        expected = {"pageId", "clientId", "changed"} if pending else {"pageId", "clientId"}
        return (
            response.url.endswith("/api/server/save-protection")
            and response.ok
            and set(response.request.post_data_json or {}) == expected
            and (not pending or response.request.post_data_json["changed"] is True)
        )

    def open_in(context, *, pending=False):
        page = context.new_page()
        with page.expect_response(lambda response: registration(response, pending)):
            page.goto(base)
        wait_mode(page, "server")
        return page

    def stop_state(page, text):
        return wait_dom(
            page,
            "text => document.getElementById('stopState').textContent===text",
            20,
            arg=text,
            condition="停止状态为 %r" % text,
        )

    def stop_from_page(page, process):
        """Stop from the review page and wait until the page shows a final state and the service exits."""
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("header #stopReviewBtn").click()
        return wait_dom(
            page,
            "() => ['stopped', 'incomplete'].includes(document.getElementById('stopPanel').dataset.state)",
            20,
            condition="页面停止显示终态",
        ) and wait_until(lambda: process.poll() is not None, page, 10, condition="停止后服务自行退出")

    # Round 1: browser A recovers failed saves and stops. It closes after the
    # service exited, so its closing notice cannot be delivered.
    first = start_server(review, port)
    storage_a = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        page_a = open_in(storage_a)
        registry = review / ".annotation-save-pages.json"
        # A failed append must survive a resync and stay bound to this page until it can save.
        page_a.evaluate("""() => {
            const write = Storage.prototype.setItem;
            Storage.prototype.setItem = function(key, value) {
                if (key === K.pending) throw new DOMException("full", "QuotaExceededError");
                return write.call(this, key, value);
            };
            window.restoreStorage = () => { Storage.prototype.setItem = write };
        }""")
        queued = "合成批注：等待存储空间"
        add_note(page_a, queued)
        ok(
            wait_until(lambda: bool(json.loads(registry.read_text()).get("pageOnly")), page_a, 5)
            and page_a.get_attribute("#saveStatus", "data-state") == "failed"
            and not disk_notes(review),
            "无法写入共享队列的改动单独登记在原页，底栏提示失败",
        )
        page_a.evaluate("restoreStorage()")
        page_a.locator("#saveNow").click()
        ok(
            wait_until(
                lambda: (
                    [n["text"] for n in disk_notes(review)] == [queued]
                    and not json.loads(registry.read_text()).get("dirty")
                ),
                page_a,
                8,
            ),
            "存储恢复后原页立即保存，保留原操作并核销待保存登记",
        )

        pending = []
        page_a.route(
            "**/api/notes", lambda route: pending.append(route) if route.request.method == "POST" else route.continue_()
        )
        rejected = "合成批注：服务拒绝保存"
        add_note(page_a, rejected)
        if not wait_until(lambda: bool(pending), page_a, 5):
            ok(False, "等待服务拒绝普通批注")
            return
        page_a.fill("#ntext", "下一条草稿")
        pending[0].fulfill(status=400, json={"app": "annotation-everything", "code": "bad-note", "error": "synthetic"})
        page_a.unroute("**/api/notes")
        ok(
            wait_dom(page_a, "() => !flushing && document.getElementById('saveStatus').dataset.state==='failed'", 5)
            and page_a.input_value("#ntext") == "下一条草稿"
            and page_a.evaluate("failed.get().map(x=>x.op.note.text)") == [rejected],
            "普通批注被拒时不覆盖新草稿，原文进入失败列表，底栏不误报已保存",
        )
        page_a.fill("#ntext", "")
        page_a.click("#notesBtn")
        page_a.once("dialog", lambda dialog: dialog.accept())
        with page_a.expect_download() as download:
            page_a.click("#dlFailed")
        ok(json.loads(download.value.path().read_text())["notes"][0]["text"] == rejected, "可导出被拒绝的批注")
        page_a.keyboard.press("Escape")
        page_a.locator("#saveNow").click()
        ok(
            wait_dom(page_a, "() => document.getElementById('saveStatus').dataset.state==='saved'", 8),
            "立即保存后显示本浏览器已保存",
        )
        ok(stop_from_page(page_a, first) and stop_state(page_a, "已停止"), "浏览器 A 停止后页面显示已停止，服务退出")
    finally:
        storage_a.close()
        stop(first)

    # Round 2: the same review restarts at the same address. Another browser storage opens it
    # without editing and stops.
    second = start_server(review, port)
    storage_b = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        page_b = open_in(storage_b)
        finished = stop_from_page(page_b, second)
        ok(
            finished
            and stop_state(page_b, "已停止")
            and "未完全停止" not in page_b.inner_text("#stopPanel")
            and "没有确认保存" not in page_b.inner_text("#stopPanel"),
            "换一个浏览器存储后停止同样显示已停止，不再等待上一轮的浏览器",
        )
    finally:
        storage_b.close()
        stop(second)

    # Round 3: restart again and stop from the command line before any page is opened.
    third = start_server(review, port)
    try:
        stopped = subprocess.run(
            [sys.executable, str(SCRIPTS / "serve.py"), "stop", str(review), "--timeout", "3"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        ok(
            stopped.returncode == 0 and json.loads(stopped.stdout)["state"] == "stopped",
            "重启后未打开任何页面时命令行可停止",
        )
    finally:
        stop(third)

    # Round 4: a change the page queues after its receipt is not covered by that receipt. The
    # review write lock keeps the stop in its save stage until the page has reported the change.
    def save_body(request):
        """The JSON body of a save protection request; empty for any other request."""
        if not request.url.endswith("/api/server/save-protection"):
            return {}
        return request.post_data_json or {}

    queued = "合成批注：回执之后又排进的改动"
    fourth = start_server(review, port)
    storage_c = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        page_c = open_in(storage_c)
        notices = []
        page_c.on("request", lambda request: notices.append(request) if save_body(request).get("changed") else None)
        with fsutil.flocked(review / ".notes.lock", exclusive=True):
            page_c.once("dialog", lambda dialog: dialog.accept())
            with page_c.expect_response(
                lambda response: "saved" in save_body(response.request) and response.ok, timeout=15000
            ):
                page_c.locator("header #stopReviewBtn").click()
            add_note(page_c, queued)
            ok(wait_until(lambda: bool(notices), page_c, 8), "页面把回执之后排进的改动通知了服务")
        ok(
            stop_state(page_c, "已停止")
            and wait_until(lambda: fourth.poll() is not None, page_c, 10, condition="服务在停止后退出"),
            "页面回执后又排进新改动，这次停止仍正常完成并退出",
        )
        ok(queued not in [n["text"] for n in disk_notes(review)], "回执之后排进的改动留在浏览器，停止前没有写进审阅")
        # The browser closes with the change still queued, so it sends no closing notice.
        state = storage_c.storage_state()
    finally:
        storage_c.close()
        stop(fourth)

    # That page still owes a receipt after the restart; retrying without it cannot confirm.
    fifth = start_server(review, port)
    storage_c = browser.new_context(storage_state=state, viewport={"width": 1280, "height": 900})
    try:
        silent = subprocess.run(
            [sys.executable, str(SCRIPTS / "serve.py"), "stop", str(review), "--timeout", "2"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        ok(
            silent.returncode == 1
            and json.loads(silent.stdout)["components"]["save"]["error"] == "save-protection-unconfirmed",
            "回执之后另有新改动的页面在重启后仍须确认，登记没有被释放",
        )

        # The original browser storage reopens at the same address. Retrying the stop asks it
        # for a receipt again, which saves the change it queued after the earlier one.
        page = open_in(storage_c, pending=True)
        ok(
            stop_from_page(page, fifth)
            and stop_state(page, "已停止")
            and queued in [n["text"] for n in disk_notes(review)],
            "原浏览器存储重新打开后重试停止：补传了排队的改动并显示已停止",
        )
    finally:
        storage_c.close()
        stop(fifth)

    # Round 6: a registration left by an earlier run is reported for what it is. Browser D
    # opens the page, the service dies without a stop, and D closes before the restart.
    sixth = start_server(review, port)
    storage_d = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        open_in(storage_d)
        sixth.kill()
        sixth.wait()
    finally:
        storage_d.close()
        stop(sixth)
    seventh = start_server(review, port)
    storage_e = browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        page_e = storage_e.new_page()
        with page_e.expect_response(registration):
            page_e.goto(base + "#overview")
        wait_mode(page_e, "server")
        rid = json.loads((review / "review.json").read_text())["reviewId"]
        page_e.locator('[data-review-id="%s"]' % rid).click()
        page_e.once("dialog", lambda dialog: dialog.accept())
        page_e.locator("#overviewStop").click()
        ok(
            wait_dom(
                page_e,
                "() => document.getElementById('overviewStopStatus')?.dataset.state === 'incomplete'",
                25,
                condition="总览停止结果显示未完全停止",
            )
            and seventh.poll() is None,
            "有失联登记时停止报告未完全停止，服务保留",
        )
        shown = page_e.inner_text("#overviewStopStatus")
        ok(
            "1 个浏览器存储尚未确认保存" in shown
            and "其中 1 个登记于之前的运行，此后没有重新连接，不是当前打开的标签页" in shown
            and "已连接的标签页" not in shown
            and "{count}" not in shown,
            "总览说明尚未确认的浏览器存储数量，并把失联登记与当前连接的标签页区分开",
        )

        # The review page's own stop panel gives the same count and the way to recover.
        page_e.locator("#overviewBack").click()
        wait_dom(page_e, "() => document.getElementById('stopPanel').dataset.state === 'incomplete'", 8)
        shown = page_e.inner_text("#stopComponents")
        ok(
            "1 个浏览器存储尚未确认保存" in shown
            and "在原来使用的浏览器里打开本地址" in shown
            and "已连接的标签页" not in shown,
            "对照页的停止组件给出同样的数量与恢复步骤",
        )
        page_e.select_option("#localePick", "en")
        shown = page_e.inner_text("#stopComponents")
        ok(
            "1 browser storage context has not confirmed saving" in shown and "It is not an open tab" in shown,
            "英文界面按数量使用单数说法",
        )
        page_e.select_option("#localePick", "zh-CN")
        page_e.goto(base + "#overview")
        page_e.locator('[data-review-id="%s"]' % rid).click()
        dialogs = []

        def decline(dialog):
            dialogs.append(dialog.message)
            dialog.dismiss()

        page_e.once("dialog", decline)
        page_e.locator("#overviewStopAccept").click()
        ok(dialogs and "找不回" in dialogs[0] and seventh.poll() is None, "取消历史登记风险确认时服务保留")

        # Simulate the clock advancing in the target service, without freezing the host browser.
        # Real time and service-side revalidation are covered by the stop protocol tests.
        decisions = []
        public = page_e.request.get(base + "api/server/stop", headers={"X-AE-Review": rid}).json()
        snapshot = public["stop"]

        def scoped_stop(route):
            decisions.append(route.request.post_data_json.get("saveDecision"))
            snapshot["revision"] += 1
            mixed = len(decisions) == 1
            snapshot["components"]["save"] = {
                "state": "incomplete",
                "error": "save-protection-unconfirmed",
                "unconfirmed": 2 if mixed else 1,
                "unseen": int(mixed),
                "clearable": int(mixed),
                "active": 0,
                "silent": 1,
                "changed": 0,
            }
            route.fulfill(json={"app": public["app"], "reviewId": rid, "state": "incomplete", "stop": snapshot})

        page_e.route("**/api/overview/stop", scoped_stop)
        for button, warning in [("重试", None), ("仅清理", "历史登记"), ("放弃", "永久丢失")]:

            def approve(dialog):
                dialogs.append(dialog.message)
                dialog.accept()

            page_e.once("dialog", approve)
            selector = "#overviewStopAccept" if warning else "#overviewStop"
            with page_e.expect_response("**/api/overview/stop"):
                page_e.locator(selector).filter(has_text=button).click()
            if warning:
                ok(warning in dialogs[-1], "提交前提示风险：" + warning)
        ok(
            [decision and decision["kind"] for decision in decisions] == [None, "history", "silent"]
            and all(decision["count"] == 1 for decision in decisions[1:]),
            "混合清理与静默放弃分别提交确认数量",
        )
    finally:
        storage_e.close()
        stop(seventh)


class DesktopStub:
    """合成 Codex 桌面 IPC 套接字：只回答 initialize 与 owner 探测，让 wakeup.py bind 走真实绑定路径。

    与单元测试里的 Desktop 夹具同一套帧协议（4 字节小端长度 + JSON）；绑定落盘后即关闭，
    展示验证只读绑定文件，不再依赖这个进程。
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(self.path))
        self.path.chmod(0o600)
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.stopped = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def run(self):
        while not self.stopped.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            with client:

                def exact(n):
                    data = b""
                    while len(data) < n:
                        part = client.recv(n - len(data))
                        if not part:
                            return None
                        data += part
                    return data

                while True:
                    head = exact(4)
                    if not head:
                        break
                    request = json.loads(exact(struct.unpack("<I", head)[0]))
                    result = {"clientId": "synthetic-desktop"} if request["method"] == "initialize" else {}
                    reply = {
                        "type": "response",
                        "requestId": request["requestId"],
                        "resultType": "success",
                        "result": result,
                        "handledByClientId": "synthetic-owner",
                    }
                    raw = json.dumps(reply).encode()
                    client.sendall(struct.pack("<I", len(raw)) + raw)

    def close(self):
        self.stopped.set()
        self.worker.join(2)
        self.listener.close()


def overview_home_checks(browser, tmp: Path):
    """总览首页（issue #160）：临时台账 + 合成审阅，零运行打开、默认与 --under 范围、
    分组与排序、无返回按钮与顶栏停止、视图内双语、失效清理命令与批量清理确认、
    接收提示与等待命令、事件绑定展示、过滤后的批量停止与全部服务回收。"""
    workspace, outside_root = tmp / "overview-home-ws", tmp / "overview-home-out"
    outside_root.mkdir()
    running, stopped_a, stopped_b, archived_dir, invalid_dir, event_dir, outside = [
        workspace / name for name in ("running", "stopped-a", "stopped-b", "archived", "invalid", "event")
    ] + [outside_root / "outside"]
    directories = (running, stopped_a, stopped_b, archived_dir, invalid_dir, event_dir, outside)
    for directory in directories:
        build(directory, name="首页样例 " + directory.name, locale="zh-CN")
    ids = {directory: json.loads((directory / "review.json").read_text())["reviewId"] for directory in directories}
    shutil.rmtree(invalid_dir)  # 台账登记仍在、目录已消失：进入失效分组
    ledger_path = Path(os.environ["AE_HOME"]) / "reviews.json"
    status_file = Path(os.environ["AE_HOME"]) / ".overview-home-status.json"
    thread = "16016016-0160-4160-8160-160160160160"
    has_desktop_ipc = os.name != "nt" and hasattr(socket, "AF_UNIX")
    if has_desktop_ipc:
        desktop = DesktopStub(tmp / "overview-home-desktop.sock")
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "wakeup.py"),
                "bind",
                str(event_dir),
                "--adapter",
                "codex-desktop",
                "--thread",
                thread,
                "--socket",
                str(desktop.path),
            ],
            check=True,
            capture_output=True,
        )
        desktop.close()  # 绑定已落盘：接收展示只读绑定文件，桌面进程不再参与
    else:
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "wakeup.py"),
                "bind",
                str(event_dir),
                "--adapter",
                "wait",
                "--harness",
                "Codex",
                "--session",
                thread,
            ],
            check=True,
            capture_output=True,
        )

    homes: list[subprocess.Popen] = []

    def start_home(*extra) -> int:
        """真实 serve.py overview 子进程：运行状态文件出现且端口一致才算就绪。"""
        port = free_port()
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), "overview", "--no-open", "--port", str(port), *extra],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        CLEANUP.add(proc)
        end = time.monotonic() + 15
        while time.monotonic() < end and proc.poll() is None:
            if status_file.exists():
                try:
                    if json.loads(status_file.read_text()).get("port") == port:
                        homes.append(proc)
                        return port
                except (OSError, ValueError):
                    pass
            time.sleep(0.05)
        _, err = stop(proc)
        raise RuntimeError("总览首页没有就绪：" + (err or ""))

    def stop_home(page):
        while homes:
            stop(homes.pop(0))
        return wait_until(lambda: not status_file.exists(), page, 8, condition="总览首页退出并清理运行状态")

    def stop_service(ctx, page, directory):
        """按运行状态文件核对身份后停止审阅服务；HTTP 通道不可用时按 pid 兜底。"""
        info_path = Path(directory) / ".annotation-server.json"
        if not info_path.exists():
            return
        info = json.loads(info_path.read_text())
        url = f"http://127.0.0.1:{info['port']}"
        try:
            response = ctx.request.post(
                url + "/api/server/stop",
                data={},
                headers={"Origin": url, "X-AE-Review": info["reviewId"], "Content-Type": "application/json"},
            )
        except Exception:
            response = None
        if (
            response is not None
            and response.ok
            and wait_until(lambda: not info_path.exists(), page, 6, condition="回收审阅服务 " + Path(directory).name)
        ):
            return
        pid = info.get("pid")
        if type(pid) is int:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            end = time.monotonic() + 6
            while time.monotonic() < end and info_path.exists():
                time.sleep(0.05)

    def capture_home(page, output):
        output.mkdir(parents=True, exist_ok=True)
        capture_screenshot(page, output / "overview-home.zh.png")
        names = {
            running: "Sample Coffee · Q3 review",
            stopped_a: "Sample Coffee · Cost review",
            stopped_b: "Sample Coffee · Operating plan",
            archived_dir: "Sample Coffee · Previous review",
            event_dir: "Sample Coffee · Delivery review",
        }
        for directory, name in names.items():
            build(directory, report=FIXTURE / "report.en.html", script=FIXTURE / "script.en.md", name=name, locale="en")
        page.select_option("#localePick", "en")
        page.click("#overviewRefresh")
        page.get_by_role("heading", name=names[running], exact=True).wait_for()
        capture_screenshot(page, output / "overview-home.en.png")

    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    services: dict[Path, subprocess.Popen] = {}
    page = None
    try:
        # 已停审阅要有一份带真实批注（最近活动有据可依）：经对照页 UI 写入，再停服务
        services[stopped_a] = start_server(stopped_a, free_port())
        note_page = ctx.new_page()
        note_page.goto(f"http://127.0.0.1:{json.loads((stopped_a / '.annotation-server.json').read_text())['port']}/")
        wait_mode(note_page, "server")
        add_note(note_page, "合成批注：总览首页排序样例")
        ok(
            wait_until(
                lambda: "合成批注：总览首页排序样例" in [n["text"] for n in disk_notes(stopped_a)],
                note_page,
                8,
                condition="批注写入审阅目录的 notes.json",
            ),
            "已停样例的批注经对照页真实落盘",
        )
        stop_service(ctx, note_page, stopped_a)
        note_page.close()
        ok(not (stopped_a / ".annotation-server.json").exists(), "已停样例的服务已停")

        # 阶段一：零运行审阅打开默认范围首页
        port = start_home()
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        ready = wait_dom(
            page,
            "() => document.getElementById('overviewList')?.querySelector('[data-review-id]') != null",
            10,
            condition="零运行审阅时总览首页显示台账列表",
        )
        ok(ready, "没有审阅服务运行时总览首页也能直接打开")
        if not ready:
            return
        shape = page.evaluate("""() => ({
            overviewMode: document.body.classList.contains('overview-mode'),
            backHidden: document.getElementById('overviewBack').hidden,
            headerGone: !document.querySelector('header') || getComputedStyle(document.querySelector('header')).display === 'none',
            stopBtnGone: (() => { const b = document.getElementById('stopReviewBtn');
                return !b || getComputedStyle(b).display === 'none' || b.offsetParent === null; })(),
            scopeValue: document.getElementById('overviewScope').value,
            title: document.getElementById('overviewTitle').textContent,
            pickInTop: !!document.querySelector('.overview-top #localePick'),
            pickVisible: (() => { const p = document.getElementById('localePick'); return !!p && p.offsetParent !== null; })(),
        })""")
        ok(
            shape["overviewMode"] and shape["backHidden"] and shape["headerGone"] and shape["stopBtnGone"],
            "首页只有总览视图：没有「返回当前审阅」也没有顶栏停止按钮",
        )
        ok(
            shape["scopeValue"] == "all" and shape["title"] == "审阅总览" and not page.is_visible("#overviewScope"),
            "默认范围首页显示本机全部（无工作区后缀）：" + shape["title"],
        )
        ok(shape["pickInTop"] and shape["pickVisible"], "语言选择器留在总览视图内（总览顶栏）")
        ok(page.locator('[data-overview-group="running"]').count() == 0, "打开首页时没有任何运行中分组")
        ok(page.locator(f'[data-review-id="{ids[outside]}"]').count() == 1, "默认范围覆盖台账里工作区之外的审阅")
        stopped_rows = page.locator('[data-overview-group="stopped"] [data-review-id]').evaluate_all(
            "els => els.map(el => el.dataset.reviewId)"
        )
        # 带批注的样例有最近活动，必须排在该组最前；从未活动的样例并列时按名称序（stopped-b 在 event/outside 之后）
        ok(
            stopped_rows[0] == ids[stopped_a] and stopped_rows.index(ids[stopped_b]) == len(stopped_rows) - 1,
            "已停分组最近活动在前：带批注的样例排在从未活动的样例之前",
        )
        page.click(f'[data-review-id="{ids[invalid_dir]}"]')
        detail = page.inner_text("#overviewDetail")
        ok(
            f"serve.py forget {ids[invalid_dir][:8]}" in detail and page.locator("#overviewForgetCopy").count() == 1,
            "失效登记给出可复制的清理命令文案",
        )
        ok(
            page.locator('[data-overview-prune="temp"]').count() == 1
            and page.locator('[data-overview-prune="all"]').count() == 1
            and page.locator("#overviewCopyPath").count() == 1,
            "失效分组提供批量清理与完整路径备份入口",
        )
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.click('[data-overview-prune="temp"]')
        ok(ids[invalid_dir] in json.loads(ledger_path.read_text())["reviews"], "取消批量清理确认后台账保持不变")
        page.click(f'[data-review-id="{ids[event_dir]}"]')
        detail = page.inner_text("#overviewDetail")
        if has_desktop_ipc:
            ok(
                f"Codex 会话 {thread} 经桌面事件接收提交" in detail and page.locator("#overviewWaitCopy").count() == 0,
                "桌面事件绑定显示接收方式、harness 与会话，省略认领型等待命令",
            )
        else:
            ok(
                f"Codex 会话 {thread}" in detail and page.locator("#overviewWaitCopy").count() == 1,
                "Windows 无桌面事件 IPC 时回退等待型绑定，展示会话并保留等待命令",
            )
        page.click(f'[data-review-id="{ids[archived_dir]}"]')
        page.click("#overviewArchive")
        hidden_hint = wait_dom(
            page,
            "() => { const el = document.getElementById('overviewHiddenArchived'); return el != null && !el.hidden; }",
            8,
            condition="归档后已归档分组默认隐藏",
        )
        ok(hidden_hint, "总览页内归档后进入已归档分组且默认隐藏")
        page.click("#overviewExpandArchived")
        expanded = wait_dom(
            page,
            'rid => document.querySelector(`[data-overview-group="archived"] [data-review-id="${rid}"]`) != null',
            8,
            arg=ids[archived_dir],
            condition="展开后显示已归档分组",
        )
        ok(expanded, "展开提示打开开关并显示已归档分组")
        services[running] = start_server(running, free_port())
        page.click("#overviewRefresh")
        running_row = wait_dom(
            page,
            'rid => document.querySelector(`[data-overview-group="running"] [data-review-id="${rid}"]`) != null',
            8,
            arg=ids[running],
            condition="运行中审阅进入运行中分组",
        )
        ok(running_row, "启动运行中样例后列表出现运行中分组")
        page.select_option("#localePick", "en")
        english = wait_dom(
            page,
            """() => document.querySelector('[data-overview-group="running"] h2')?.textContent.includes('Running')
                   && document.querySelector('[data-overview-group="stopped"] h2')?.textContent.includes('Stopped')
                   && Array.from(document.querySelectorAll('#overviewDetail dt')).some(el => el.textContent === 'Status')""",
            8,
            condition="英文界面的分组与系统标签重绘",
        )
        ok(
            english
            and "首页样例 " in page.inner_text("#overviewList")
            and "示例咖啡" in page.inner_text("#overviewDetail"),
            "中英切换只改系统标签，审阅名称与内容语言不变",
        )
        page.select_option("#localePick", "zh-CN")
        ok(
            wait_dom(
                page,
                "() => document.querySelector('[data-overview-group=\"running\"] h2')?.textContent.includes('运行中')",
                8,
                condition="切回中文后分组标题恢复",
            ),
            "切回中文后系统标签恢复",
        )
        ok(stop_home(page), "退出默认范围首页并清理运行状态")
        page.close()

        # 阶段二：同一临时台账以 --under 启动
        services[archived_dir] = start_server(archived_dir, free_port())  # 范围内仍在运行的归档审阅
        services[outside] = start_server(outside, free_port())  # 范围外：批量停止不得触及
        port = start_home("--under", str(workspace))
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        ready = wait_dom(
            page,
            "() => document.getElementById('overviewList')?.querySelector('[data-review-id]') != null",
            10,
            condition="--under 首页显示过滤后的列表",
        )
        ok(ready, "--under 重新启动同一台账的总览首页")
        if not ready:
            return
        ok(
            page.inner_text("#overviewTitle") == "审阅总览 · overview-home-ws",
            "首页显示启动时确定的 --under 范围：" + page.inner_text("#overviewTitle"),
        )
        ok(
            page.locator(f'[data-review-id="{ids[outside]}"]').count() == 0
            and "首页样例 outside" not in page.inner_text("#overviewList"),
            "只显示过滤目录内的审阅，范围外审阅不出现",
        )
        ok(
            page.locator(f'[data-overview-group="running"] [data-review-id="{ids[running]}"]').count() == 1,
            "范围内的运行中审阅出现在运行中分组",
        )

        running_url = f"http://127.0.0.1:{json.loads((running / '.annotation-server.json').read_text())['port']}/"
        page.click(f'[data-review-id="{ids[running]}"]')
        link = page.locator("#overviewDetail a.overview-open")
        ok(link.count() == 1, "运行中审阅详情提供打开对照页的入口")
        with page.expect_popup() as running_popup:
            link.click()
        opened = running_popup.value
        ok(
            wait_until(lambda: opened.url == running_url, page, 10) and opened.evaluate("window.opener === null"),
            "点运行中的审阅在新标签页打开其对照页",
        )
        ok(wait_mode(opened, "server"), "新标签页是运行中审阅的服务模式对照页")
        opened.close()

        page.click(f'[data-review-id="{ids[stopped_b]}"]')
        with (
            page.expect_response(
                lambda r: r.url.endswith("/api/overview/start") and r.request.method == "POST"
            ) as start_response,
            page.expect_popup() as start_popup,
        ):
            page.click("#overviewStart")
        start_body = start_response.value.json()
        started = start_popup.value
        ok(
            wait_until(
                lambda: started.url == start_body.get("url"),
                page,
                20,
                condition="启动并打开后新标签页落在启动结果给的地址",
            )
            and wait_mode(started, "server"),
            "点已停的审阅「启动并打开」在新标签页打开启动结果地址的对照页",
        )
        owned_after = json.loads(ledger_path.read_text())["reviews"][ids[stopped_b]]["port"]
        ok(start_body.get("url") == f"http://127.0.0.1:{owned_after}/", "启动地址就是台账登记的专属端口")
        started.close()
        note_visible = wait_dom(
            page,
            "() => document.getElementById('overviewStartNote')?.textContent.includes('暂无接收方式')",
            8,
            condition="启动结果显示需要接收方的提示",
        )
        wait_text = (
            page.locator("#overviewDetail .overview-wait .overview-command").first.inner_text()
            if page.locator("#overviewDetail .overview-wait").count()
            else ""
        )
        ok(
            note_visible
            and f"notes.py wait {ids[stopped_b][:8]}" in wait_text
            and page.locator("#overviewWaitCopy").count() == 1,
            "无接收方的审阅启动后立即提示，并提供可复制的 notes.py wait 命令",
        )
        stop_service(ctx, page, stopped_b)  # 演示用的服务收掉，让批量停止的目标回到 2 份
        page.click("#overviewRefresh")
        ok(
            wait_dom(
                page,
                'rid => document.querySelector(`[data-overview-group="running"] [data-review-id="${rid}"]`) === null',
                8,
                arg=ids[stopped_b],
                condition="演示服务停止后回到已停分组",
            ),
            "「启动并打开」的样例服务回收后列表回到已停分组",
        )

        requests: list[tuple[str, str]] = []

        def observe_stop(request):
            if request.method == "POST" and request.url.endswith("/api/overview/stop"):
                body = request.post_data_json
                requests.append((body["reviewId"], body["scope"]))

        page.on("request", observe_stop)
        button = page.locator("#overviewStopAll")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewStopAll').textContent.includes('（2 份）')",
                8,
                condition="批量停止入口计入运行中与隐藏的归档运行中审阅",
            ),
            "批量停止入口只计范围内的 2 份运行目标（含归档运行中）",
        )
        ok(
            workspace.name in button.inner_text() and "本机全部" not in button.inner_text(),
            "批量停止入口标出实际目录范围：" + button.inner_text(),
        )
        artifacts = os.environ.get("AE_OVERVIEW_HOME_ARTIFACTS")
        if artifacts:
            page.click(f'[data-review-id="{ids[running]}"]')
            capture_home(page, Path(artifacts))
            page.select_option("#localePick", "zh-CN")
        page.once("dialog", lambda dialog: dialog.accept())
        page.click('[data-overview-prune="temp"]')
        pruned = wait_dom(
            page,
            'rid => document.querySelector(`[data-review-id="${rid}"]`) == null',
            8,
            arg=ids[invalid_dir],
            condition="确认批量清理后失效条目即时消失",
        )
        ok(
            pruned and ids[invalid_dir] not in json.loads(ledger_path.read_text())["reviews"],
            "确认后批量清理失效条目并立即刷新总览",
        )
        messages = []

        def confirm(dialog):
            messages.append(dialog.message)
            dialog.accept()

        page.once("dialog", confirm)
        button.click()
        ok(
            workspace.name in messages[0]
            and "本机全部" not in messages[0]
            and "2 份" in messages[0]
            and "已归档" in messages[0],
            "确认说明实际目录、目标数量和归档规则",
        )
        stopped_batch = wait_dom(
            page,
            "s => document.getElementById('overviewBatchStatus').dataset.state === 'stopped'",
            20,
            condition="批量停止全部完成",
        )
        summary = page.inner_text("#overviewBatchStatus")
        ok(
            stopped_batch and workspace.name in summary and "本机全部" not in summary and "2/2 份已停止" in summary,
            "批量停止结果标明实际目录和目标数量：" + summary,
        )
        targets = page.locator("#overviewBatchTargets [data-batch-review]").evaluate_all(
            "els => els.map(el => el.dataset.batchReview)"
        )
        ok(
            sorted(targets) == sorted([ids[running], ids[archived_dir]])
            and sorted(requests) == sorted([(ids[running], "all"), (ids[archived_dir], "all")]),
            "停止请求与结果逐项只含范围内的运行中与归档运行中审阅",
        )
        ok(
            wait_until(
                lambda: services[running].poll() is not None and services[archived_dir].poll() is not None,
                page,
                8,
                condition="批量停止后目标服务进程实际退出",
            )
            and services[outside].poll() is None
            and page.is_visible("#overviewBatch"),
            "范围外审阅服务继续运行，首页仍可查看停止结果",
        )
        page.reload()
        ok(workspace.name in page.inner_text("#overviewBatchStatus"), "刷新后仍显示批量停止原来的目录范围")
        page.select_option("#localePick", "en")
        summary = page.inner_text("#overviewBatchStatus")
        ok(
            workspace.name in summary and "All on this machine" not in summary and "2/2 stopped" in summary,
            "切换界面语言后，结果仍标出原来的目录范围",
        )
        page.select_option("#localePick", "zh-CN")
        ok(stop_home(page), "--under 首页退出并清理运行状态")

        services[running] = start_server(running, port)
        page.click("#overviewRefresh")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewError').textContent.includes('宿主标识不一致')"
                " && !document.querySelector('#overviewDetail button')",
                8,
                condition="端口改由审阅服务使用后，旧首页清除写入控件",
            ),
            "旧首页提示宿主变化并清除操作控件",
        )
        page.close()
    finally:
        for directory in directories:
            stop_service(ctx, page, directory)
        while homes:
            stop(homes.pop(0))
        ctx.close()
        desktop.close()


class VaultSandbox:
    """保险箱场景共用：独立 AE_HOME + fake 加密卷，负责建审阅、起服务和收尾上锁。"""

    PASSWORD = "synthetic-e2e-vault-passphrase"

    def __init__(self, tmp: Path, name: str):
        self.home = tmp / (name + "-home")
        self.home.mkdir()
        self.mount = self.home / "mount.noindex"
        self.procs: list[subprocess.Popen] = []
        self.env = {
            **os.environ,
            "AE_HOME": str(self.home),
            "AE_VAULT_BACKEND": "fake",
            "AE_VAULT_FAKE_BUSY": "0",
            "AE_VAULT_UNLOCK_BACKOFF_BASE": "0.1",
        }
        self.op(f"import vault; box = vault.Vault(); box.create({self.PASSWORD!r})")
        self.unlock()

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        done = subprocess.run([sys.executable, *args], env=self.env, capture_output=True, text=True, timeout=30)
        if done.returncode:
            raise RuntimeError(f"保险箱场景命令失败（{args[0]}）：{done.stdout}{done.stderr}")
        return done

    def script(self, name: str, *args: str) -> subprocess.CompletedProcess:
        return self._run(str(SCRIPTS / name), *args)

    def op(self, code: str) -> None:
        self._run("-c", f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); {code}")

    def unlock(self) -> None:
        self.op(f"import vault; vault.Vault().unlock({self.PASSWORD!r})")

    def lock(self) -> None:
        self.op("import vault, vault_reviews; vault_reviews.lock(vault.Vault())")

    def build(self, directory: Path, name: str, locale: str = "zh-CN") -> str:
        """用 fixtures/sample 建一份审阅（默认中文），返回审阅标识。"""
        infix = "" if locale == "zh-CN" else ".en"
        sample = ("--report", str(FIXTURE / f"report{infix}.html"), "--script", str(FIXTURE / f"script{infix}.md"))
        self.script(
            "build_viewer.py", *sample, "--out", str(directory), "--name", name, "--locale", locale, "--no-scan-skills"
        )
        return json.loads((directory / "review.json").read_text(encoding="utf-8"))["reviewId"]

    def _serve(self, status_file: Path, *args: str) -> int:
        """起真实 serve.py，按它自己写下的运行状态取端口（隐私审阅的端口由保险箱端口段分配）。"""
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), *args, "--no-open"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        CLEANUP.add(proc)
        self.procs.append(proc)
        end = time.monotonic() + 15
        while time.monotonic() < end and proc.poll() is None:
            try:
                info = json.loads(status_file.read_text(encoding="utf-8"))
                if info.get("pid") == proc.pid:
                    return info["port"]
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        _, err = stop(proc)
        raise RuntimeError("保险箱场景的服务没有就绪：" + (err or ""))

    def serve_home(self) -> int:
        return self._serve(self.home / ".overview-home-status.json", "overview", "--port", str(free_port()))

    def serve_review(self, directory: Path) -> int:
        return self._serve(directory / ".annotation-server.json", str(directory))

    def close(self) -> None:
        while self.procs:
            stop(self.procs.pop())
        try:
            self.lock()
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            print(f"保险箱场景收尾上锁失败：{error}", flush=True)


def capture_vault(browser, tmp: Path, output: Path) -> None:
    """README 配图：已解锁的保险箱与带「隐私」标记的合成审阅，中英各一张。"""
    output.mkdir(parents=True, exist_ok=True)
    box = VaultSandbox(tmp, "vault-capture")
    ordinary, private = tmp / "vault-capture-ws" / "weekly", box.mount / "q3-review"
    ordinary.parent.mkdir()
    ctx = browser.new_context(viewport={"width": 1440, "height": 940})
    try:
        page = ctx.new_page()
        for suffix, locale, ordinary_name, private_name in (
            ("zh", "zh-CN", "示例咖啡 · 门店周报", "示例咖啡 · 三季度经营回顾"),
            ("en", "en", "Sample Coffee · Store weekly", "Sample Coffee · Q3 review"),
        ):
            box.build(ordinary, ordinary_name, locale)
            rid = box.build(private, private_name, locale)
            if suffix == "zh":
                page.goto(f"http://127.0.0.1:{box.serve_home()}/")
            page.select_option("#localePick", locale)
            page.click("#overviewRefresh")
            page.locator(f'[data-review-id="{rid}"]', has_text=private_name).click()
            page.get_by_role("heading", name=private_name).wait_for()
            capture_screenshot(page, output / f"vault.{suffix}.png")
    finally:
        try:
            ctx.close()
        finally:
            box.close()


def vault_overview_checks(browser, tmp: Path):
    """总览保险箱（issue #236）：独立临时 AE_HOME + fake 加密卷，验证总览首页上锁/解锁、
    常驻告知与完整说明弹窗、隐私徽章与保险箱工作区筛选、归档、未能上锁逐份原因与对照页边界。"""
    if os.name != "posix":
        ok(True, "非 POSIX 平台跳过 fake 保险箱浏览器场景")
        return

    artifacts = os.environ.get("AE_VAULT_ARTIFACTS")
    if artifacts:
        capture_vault(browser, tmp, Path(artifacts))

    workspace = tmp / "vault-overview-ws"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True, capture_output=True)
    ordinary_name = "普通样例审阅"
    private_name = "隐私样例审阅"
    box = VaultSandbox(tmp, "vault-overview")
    password = box.PASSWORD
    ordinary_dir = workspace / "ordinary-review"
    private_dir = box.mount / "private-review"
    ordinary_rid = box.build(ordinary_dir, ordinary_name)
    private_rid = box.build(private_dir, private_name)
    identity = ("--harness", "synthetic", "--session", "e2e-vault-s1")
    box.script("wakeup.py", "bind", private_rid, "--adapter", "wait", *identity)
    box.lock()

    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    try:
        home_port = box.serve_home()
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{home_port}/")
        ready = wait_dom(
            page,
            "() => document.getElementById('overviewVaultStatus')?.dataset.state === 'locked'",
            10,
            condition="总览首页显示保险箱已上锁状态",
        )
        ok(ready, "上锁时总览首页显示「保险箱 · 已上锁」面板")
        if not ready:
            return
        locked_text = page.inner_text("#overviewVault")
        list_text = page.inner_text("#overviewList")
        ok(
            "保险箱 · 已上锁" in locked_text
            and private_name not in locked_text
            and private_name not in list_text
            and private_rid not in list_text
            and ordinary_name in list_text,
            "上锁时仅显示状态项且不含隐私审阅名称、标识或数量",
        )
        # 常驻告知与完整说明弹窗
        ok(page.is_visible("#overviewVaultNotice"), "保险箱面板常驻简短告知提示")
        page.click("#overviewVaultNoticeBtn")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewVaultNoticeDialog')?.classList.contains('on')",
                5,
                condition="完整说明弹窗打开",
            ),
            "点击入口可打开保险箱完整说明弹窗",
        )
        notice_text = page.inner_text("#overviewVaultNoticeDialog")
        ok(
            all(
                k in notice_text
                for k in ("模型服务商", "会话记录", "外部程序", "忘记口令", "macOS", "保险箱与隐私审阅说明")
            ),
            "完整说明弹窗覆盖保护范围、不保护范围、忘记口令与平台支持",
        )
        doc = page.evaluate(
            "() => { const a = document.getElementById('overviewVaultNoticeDoc'); return [a.href, a.target, a.rel] }"
        )
        ok(
            doc[0].endswith("/docs/vault-privacy.zh-CN.md")
            and (ROOT / "docs" / doc[0].rsplit("/", 1)[1]).is_file()
            and doc[1:] == ["_blank", "noopener noreferrer"],
            "完整说明链接指向仓库里存在的中文文档，并在新标签页打开",
        )
        page.keyboard.press("Escape")
        ok(
            wait_dom(
                page,
                "() => !document.getElementById('overviewVaultNoticeDialog')?.classList.contains('on')",
                5,
                condition="Esc 关闭完整说明弹窗",
            ),
            "按 Escape 可关闭完整说明弹窗",
        )

        # 错误口令提示「口令不正确」并清空输入框
        page.fill("#overviewVaultPassword", "wrong-e2e-pass")
        page.click("#overviewVaultUnlock")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewVaultError')?.textContent.includes('口令不正确')",
                8,
                condition="错误口令提示口令不正确",
            )
            and page.input_value("#overviewVaultPassword") == "",
            "输入错误口令后提示「口令不正确」并清空口令框",
        )
        ok(
            wait_dom(
                page,
                "() => !document.getElementById('overviewVaultUnlock')?.disabled",
                8,
                condition="退避冷却结束恢复解锁按钮",
            ),
            "退避冷却结束后解锁按钮恢复可用",
        )

        # 正确口令解锁：隐私审阅混排显示，带「隐私」徽章，工作区为「保险箱」，支持工作区筛选
        page.fill("#overviewVaultPassword", password)
        page.press("#overviewVaultPassword", "Enter")
        unlocked = wait_dom(
            page,
            'rid => document.getElementById("overviewVaultStatus")?.dataset.state === "unlocked"'
            ' && document.querySelector(`[data-review-id="${rid}"]`) != null',
            10,
            arg=private_rid,
            condition="解锁后隐私审阅混排进入总览列表",
        )
        ok(unlocked, "输入正确口令解锁后，隐私审阅混排进入总览列表")
        priv_row = page.locator(f'[data-review-id="{private_rid}"]')
        ok("隐私" in priv_row.inner_text(), "隐私审阅列表行带「隐私」徽章")
        priv_row.click()
        detail_text = page.inner_text("#overviewDetail")
        ok(
            "隐私" in detail_text and "保险箱" in detail_text and workspace.name not in detail_text,
            "隐私审阅详情显示隐私标记与「保险箱」工作区，不关联外部 git 仓库",
        )
        ok(page.is_visible("#overviewWorkspaceFilter"), "解锁后可按工作区筛选")
        page.select_option("#overviewWorkspaceFilter", "vault")
        ok(
            page.locator(f'[data-review-id="{private_rid}"]').count() == 1
            and page.locator(f'[data-review-id="{ordinary_rid}"]').count() == 0,
            "按「保险箱」工作区筛选只保留隐私审阅",
        )
        page.select_option("#overviewWorkspaceFilter", "")
        ok(
            page.locator(f'[data-review-id="{private_rid}"]').count() == 1
            and page.locator(f'[data-review-id="{ordinary_rid}"]').count() == 1,
            "切回「全部工作区」恢复显示普通与隐私审阅",
        )

        # 归档与取消归档隐私审阅
        page.click("#overviewArchive")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewHiddenArchived') != null",
                8,
                condition="归档隐私审阅后折叠进入已归档分组",
            ),
            "总览首页可归档隐私审阅",
        )
        page.click("#overviewExpandArchived")
        page.click(f'[data-review-id="{private_rid}"]')
        page.click("#overviewArchive")
        ok(
            wait_dom(
                page,
                'rid => document.querySelector(`[data-overview-group="stopped"] [data-review-id="${rid}"]`) != null',
                8,
                arg=private_rid,
                condition="取消归档后隐私审阅回到已停分组",
            ),
            "总览首页可取消归档隐私审阅",
        )

        # 切换英文核对保险箱与隐私审阅系统文案
        page.select_option("#localePick", "en")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewVaultStatus')?.textContent === 'Vault · Unlocked'"
                " && document.getElementById('overviewVaultLock')?.textContent === 'Lock'"
                " && document.getElementById('overviewDetail')?.textContent.includes('Private')"
                " && document.getElementById('overviewDetail')?.textContent.includes('Vault')",
                8,
                condition="英文界面下保险箱与隐私审阅标签同步切换",
            ),
            "中英切换同步翻译保险箱面板、隐私徽章与工作区标签",
        )
        page.select_option("#localePick", "zh-CN")

        # 混合批量停止时只有普通审阅能留在标签页的重试记录里。
        box.serve_review(ordinary_dir)
        box.serve_review(private_dir)
        page.click("#overviewRefresh")
        ok(
            wait_dom(
                page,
                "() => document.querySelectorAll('[data-overview-group=running] [data-review-id]').length === 2",
                10,
                condition="普通和隐私审阅均运行中",
            ),
            "首页可同时停止两种审阅",
        )
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("#overviewStopAll")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewBatchStatus').dataset.state === 'stopped'",
                20,
                condition="混合批量停止完成",
            )
            and private_name in page.inner_text("#overviewBatchTargets")
            and wait_until(
                lambda: all(p.poll() is not None for p in box.procs[-2:]), page, 8, condition="两份服务退出"
            ),
            "解锁时可查看混合批次内的隐私审阅停止结果",
        )
        stored_batch = page.evaluate("() => JSON.stringify([localStorage, sessionStorage])")
        ok(
            ordinary_name in stored_batch and private_name not in stored_batch and private_rid not in stored_batch,
            "混合批次的浏览器存储里只有普通审阅",
        )

        # 制造未完成批次，验证总览首页上锁失败时逐份展示原因，交回后正常上锁
        priv_port = box.serve_review(private_dir)
        health = ctx.request.get(f"http://127.0.0.1:{priv_port}/api/health").json()
        binding_id = health["receiver"]["bindingId"]
        priv_headers = {
            "Origin": f"http://127.0.0.1:{priv_port}",
            "Content-Type": "application/json",
            "X-AE-Review": private_rid,
        }
        ctx.request.post(
            f"http://127.0.0.1:{priv_port}/api/notes",
            data={"page": 1, "text": "合成隐私批注"},
            headers=priv_headers,
        )
        ctx.request.post(
            f"http://127.0.0.1:{priv_port}/api/handoff",
            data={"message": "提交占位", "receiverBindingId": binding_id},
            headers=priv_headers,
        )
        box.script("notes.py", "claim", private_rid, "--harness", "synthetic", "--session", "e2e-vault-s1")

        page.click("#overviewVaultLock")
        lock_failed = wait_dom(
            page,
            "() => document.getElementById('overviewVaultError')?.textContent.includes('未能上锁')"
            " && document.querySelectorAll('#overviewVaultLockFailures li').length === 1",
            20,
            condition="未能上锁时逐份显示失败隐私审阅与原因",
        )
        fail_text = page.inner_text("#overviewVaultLockFailures")
        ok(
            lock_failed
            and private_name in fail_text
            and page.get_attribute("#overviewVaultStatus", "data-state") == "unlocked",
            "未能上锁时页面逐份展示审阅名与失败原因且保持解锁",
        )

        # 交回批次后再次从总览首页上锁，隐私审阅消失且恢复已上锁状态
        box.script(
            "notes.py",
            "done",
            private_rid,
            "--seq",
            "1",
            "--summary",
            "已处理",
            "--harness",
            "synthetic",
            "--session",
            "e2e-vault-s1",
        )
        page.click("#overviewVaultLock")
        relocked = wait_dom(
            page,
            'rid => document.getElementById("overviewVaultStatus")?.dataset.state === "locked"'
            ' && document.querySelector(`[data-review-id="${rid}"]`) == null',
            20,
            arg=private_rid,
            condition="交回后首页上锁成功并隐藏隐私审阅",
        )
        ok(relocked and not page.is_visible("#overviewVaultLockFailures"), "首页上锁成功后恢复已上锁状态且隐藏隐私审阅")
        ok(
            private_name not in page.inner_text("body")
            and not page.locator(f'[data-batch-review="{private_rid}"]').count()
            and ordinary_name in page.inner_text("#overviewBatchTargets"),
            "上锁后批量停止结果只保留普通审阅",
        )
        page.reload()
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewVaultStatus')?.dataset.state === 'locked'",
                10,
                condition="重载后仍显示已上锁",
            )
            and private_name not in page.inner_text("body")
            and ordinary_name in page.inner_text("#overviewBatchTargets"),
            "重载页面不会从批量停止记录恢复隐私审阅",
        )
        page.close()

        # 对照页总览视图边界：展示上锁状态和引导提示，但不提供越权的解锁或上锁控件
        ord_port = box.serve_review(ordinary_dir)
        review_page = ctx.new_page()
        review_page.goto(f"http://127.0.0.1:{ord_port}/#overview")
        ok(
            wait_dom(
                review_page,
                "() => document.getElementById('overviewVaultStatus')?.dataset.state === 'locked'",
                10,
                condition="对照页总览视图显示保险箱已上锁状态",
            )
            and not review_page.is_visible("#overviewVaultUnlockForm")
            and not review_page.is_visible("#overviewVaultLock")
            and review_page.is_visible("#overviewVaultHint"),
            "对照页总览视图只展示状态与引导提示，不提供越权解锁/上锁控件",
        )
        review_page.close()
    finally:
        box.close()
        ctx.close()


def vault_move_checks(browser, tmp: Path):
    """总览首页移进、移出保险箱（issue #238）：移进后的提示，移出的目标核对、两次确认与取消。"""
    if os.name != "posix":
        ok(True, "非 POSIX 平台跳过 fake 保险箱浏览器场景")
        return

    box = VaultSandbox(tmp, "vault-move")
    name = "搬家样例审阅"
    outside = tmp / "vault-move-ws" / "moving-review"
    outside.parent.mkdir()
    rid = box.build(outside, name)
    target = outside.parent / "handed-over"
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    row = f'[data-review-id="{rid}"]'
    dialog_on = "() => document.getElementById('overviewMoveDialog').classList.contains('on')"
    private_is = (
        '([rid, wanted]) => Boolean(document.querySelector(`[data-review-id="${rid}"] .overview-private`)) === wanted'
    )
    try:
        # 先经服务打开过一次，才有旧地址可提醒
        box.serve_review(outside)
        box.script("serve.py", "stop", rid)
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{box.serve_home()}/")
        page.wait_for_selector(row)
        page.click(row)
        ok(page.inner_text("#overviewMove") == "移进保险箱", "普通审阅的详情提供「移进保险箱」")
        page.click("#overviewMove")
        ok(page.is_hidden("#overviewMoveTargetRow"), "移进只需确认，不要求目标目录")
        page.keyboard.press("Escape")
        ok(not page.evaluate(dialog_on) and outside.is_dir(), "按 Escape 取消移进，审阅原样保留")
        page.click("#overviewMove")
        page.click("#overviewMoveGo")
        ok(
            wait_dom(page, private_is, 15, arg=[rid, True], condition="移进后列表行带「隐私」徽章"),
            "移进后审阅显示为隐私审阅",
        )
        result = page.inner_text("#overviewMoveResult")
        ok(
            str(FIXTURE / "report.html") in result and "http://127.0.0.1:" in result and "站点数据" in result,
            "移进后列出可删除的卷外原件，并提醒清除旧地址的站点数据",
        )
        ok(not outside.exists() and (FIXTURE / "report.html").is_file(), "卷外审阅目录已删除，材料原件保留")
        page.click("#overviewMoveClose")

        page.click(row)
        ok(page.inner_text("#overviewMove") == "移出保险箱", "隐私审阅的详情提供「移出保险箱」")
        page.click("#overviewMove")
        page.fill("#overviewMoveTarget", "relative/path")
        page.press("#overviewMoveTarget", "Enter")
        ok(
            wait_dom(
                page,
                "() => document.getElementById('overviewMoveError').textContent.includes('目标目录')",
                8,
                condition="相对路径被拒绝并说明目标目录要求",
            ),
            "目标目录不合要求时就地说明原因",
        )
        second = "() => document.getElementById('overviewMoveGo').dataset.danger === 'true'"
        page.fill("#overviewMoveTarget", str(target))
        page.click("#overviewMoveGo")
        ok(
            wait_dom(page, second, 8, condition="第一次确认后进入第二次确认")
            and str(target) in page.inner_text("#overviewMoveText")
            and "明文" in page.inner_text("#overviewMoveText")
            and not target.exists(),
            "第一次确认只核对目标，第二次确认前不写出任何内容",
        )
        page.click("#overviewMoveClose")
        ok(not page.evaluate(dialog_on) and not target.exists(), "第二次确认时可以取消")
        page.click("#overviewMove")
        page.fill("#overviewMoveTarget", str(target))
        page.click("#overviewMoveGo")
        wait_dom(page, second, 8, condition="上锁前停在第二次确认")
        box.lock()
        hidden = """name => !document.getElementById('overviewMoveDialog').classList.contains('on')
            && !document.getElementById('overview').textContent.includes(name)
            && !document.getElementById('overviewMoveDialog').textContent.includes(name)"""
        ok(
            wait_dom(page, hidden, 12, arg=name, condition="保险箱上锁后对话框关闭并清空"),
            "保险箱从别处上锁后，移动对话框关闭，页面不再显示隐私审阅名",
        )
        box.unlock()
        page.wait_for_selector(row)
        page.click(row)
        page.click("#overviewMove")
        page.fill("#overviewMoveTarget", str(target))
        page.click("#overviewMoveGo")
        wait_dom(page, second, 8, condition="重新进入第二次确认")
        page.click("#overviewMoveGo")
        ok(
            wait_dom(page, private_is, 15, arg=[rid, False], condition="移出后列表行不再带「隐私」徽章")
            and (target / "review.json").is_file(),
            "两次确认后审阅移到目标目录，恢复为普通审阅",
        )
        page.click("#overviewMoveClose")
        page.select_option("#localePick", "en")
        page.click(row)
        ok(page.inner_text("#overviewMove") == "Move into vault", "英文界面下移动入口同步切换")
    finally:
        try:
            ctx.close()
        finally:
            box.close()


def vault_private_review_checks(browser, tmp: Path):
    """隐私审阅对照页（issue #235）：不留浏览器存储、固定标题、关页提醒、断线只在内存暂存、file:// 只给提示。"""
    if os.name != "posix":
        ok(True, "非 POSIX 平台跳过 fake 保险箱浏览器场景")
        return

    private_name = "隐私样例审阅"
    stored = "() => [...Object.keys(localStorage), ...Object.keys(sessionStorage)]"
    box = VaultSandbox(tmp, "vault-private")
    private_dir = box.mount / "private-review"
    ordinary_dir = tmp / "vault-private-ordinary"
    box.build(private_dir, private_name)
    ordinary_rid = box.build(ordinary_dir, "普通样例审阅")
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    try:
        port = box.serve_review(private_dir)
        url = f"http://127.0.0.1:{port}/"
        page = ctx.new_page()
        dialogs: list[str] = []
        page.on("dialog", lambda dialog: (dialogs.append(dialog.type), dialog.dismiss()))
        response = page.goto(url)
        ok(wait_mode(page, "server", condition="隐私审阅连上本机服务"), "隐私审阅经本机服务正常打开")
        api = ctx.request.get(url + "api/notes")
        ok(
            response.headers.get("cache-control") == api.headers.get("cache-control") == "no-store",
            "隐私审阅的页面与接口响应都带 no-store",
        )
        ok(
            page.title() == "隐私审阅" and private_name in page.inner_text("#reviewTitle"),
            "标签页标题固定为「隐私审阅」，审阅名只显示在页面内",
        )
        page.select_option("#localePick", "en")
        ok(page.title() == "Private review", "切到英文后标签页标题仍不含审阅名")
        page.select_option("#localePick", "zh-CN")

        page.select_option("#jump", "2")  # 隐私模式不用 go_page 的 localStorage 断言，在实际保存结果里核对页码。
        with page.expect_response(
            lambda r: r.url.endswith("/api/server/save-protection") and "drained" in r.request.post_data_json and r.ok
        ):
            add_note(page, "隐私审阅的合成批注")
        registry = json.loads((private_dir / ".annotation-save-pages.json").read_text())
        ok(registry["pages"] and not registry.get("dirty"), "隐私页自动上传后无需关闭页面就能清除待保存风险")
        ok(
            wait_until(
                lambda: [n["page"] for n in disk_notes(private_dir)] == [3], page, 8, condition="第 3 页批注落盘"
            ),
            "批注照常写入保险箱内的审阅目录",
        )
        ok(page.evaluate(stored) == [], "翻页、切换语言和写批注后，浏览器存储里没有任何内容")

        # 没写完的草稿：关页提醒；清空后不再拦
        page.click("#ntext")
        page.fill("#ntext", "没写完的隐私草稿")
        page.close(run_before_unload=True)
        ok(
            wait_until(lambda: dialogs == ["beforeunload"], page, 5, condition="草稿未提交时关页出现提醒")
            and not page.is_closed()
            and page.evaluate(stored) == [],
            "有未写完的草稿时关页前提醒，草稿不进浏览器存储",
        )
        page.fill("#ntext", "")

        ok(
            wait_dom(page, "() => !hasPrivateUnsaved()", 5, condition="清空批注草稿后不再提醒"),
            "清空当前草稿后不再拦截关页",
        )
        page.click("#pageAnalysisStart")
        page.fill("#analysisStartText", "合成分析草稿")
        page.close(run_before_unload=True)
        ok(
            wait_until(lambda: len(dialogs) == 2, page, 5, condition="分析草稿未提交时关页出现提醒")
            and not page.is_closed()
            and page.evaluate(stored) == [],
            "新建分析时的草稿只放在内存，关页前提醒",
        )
        page.click("#analysisStartDialog [data-close]")
        ok(page.evaluate("() => !hasPrivateUnsaved()"), "取消分析后不再提示未提交的分析草稿")

        # 服务断线：批注只在内存排队，关页提醒；服务恢复后自动补传
        stop(box.procs.pop())
        add_note(page, "断线时写的合成批注")
        ok(
            wait_dom(page, "() => pend.get().length === 1", 10, condition="断线批注进入内存队列")
            and page.evaluate(stored) == [],
            "断线批注只在内存排队，不进浏览器存储",
        )
        page.close(run_before_unload=True)
        ok(
            wait_until(lambda: len(dialogs) == 3, page, 5, condition="有未送达批注时关页出现提醒"),
            "有未送达的批注时关页前提醒",
        )
        ok(box.serve_review(private_dir) == port, "重新启动后沿用原来的专属端口")
        ok(
            wait_until(lambda: len(disk_notes(private_dir)) == 2, page, 20, condition="服务恢复后补传断线批注")
            and wait_dom(page, "() => pend.get().length === 0", 10, condition="补传后内存队列清空"),
            "服务恢复后自动补传断线时的批注",
        )
        page.close(run_before_unload=True)
        closed = time.monotonic() + 5
        while not page.is_closed() and time.monotonic() < closed:
            ctx.request.get(url + "api/health")  # 让 playwright 处理关页事件
        ok(page.is_closed() and len(dialogs) == 3, "没有草稿和未送达批注时直接关页，不提醒")

        # file:// 直接打开：只有提示，不展示内容
        blocked = ctx.new_page()
        blocked.goto((private_dir / "index.html").as_uri())
        text = blocked.inner_text("body")
        ok(
            "请通过本机服务打开" in text
            and private_name not in text
            and blocked.locator("#slide, #nlist").count() == 0
            and blocked.title() == "隐私审阅"
            and blocked.evaluate(stored) == [],
            "file:// 打开隐私审阅只显示提示，不展示内容，也不写存储",
        )
        blocked.close()

        # 普通审阅不受影响：标题照旧，仍按审阅保存阅读位置
        ordinary = ctx.new_page()
        ordinary.goto(f"http://127.0.0.1:{box.serve_review(ordinary_dir)}/")
        wait_mode(ordinary, "server", condition="普通审阅连上本机服务")
        go_page(ordinary, 3)
        ok(
            ordinary.title() != "隐私审阅" and f"ae.{ordinary_rid}.page" in ordinary.evaluate(stored),
            "普通审阅的标题和浏览器存储行为不变",
        )
        ordinary.close()
    finally:
        ctx.close()
        box.close()


def skill_search_checks(browser, tmp: Path):
    """通过真实浏览器验证技能输入；目录内容均为合成数据。"""
    d = tmp / "skill_search"
    d.mkdir()
    (d / "skills.json").write_text(
        json.dumps(
            {
                "version": 1,
                "skills": [
                    {"name": "unsafe-name", "desc": '恶意 <img src=x onerror="window.__skill_xss=1">'},
                    {"name": "writer", "desc": "文字和字体校对"},
                    {"name": "chart", "desc": "图表设计"},
                ],
                "always": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    build(d)

    def exercise(page, mode):
        def check(value, label):
            ok(value, f"{mode}：{label}")

        page.fill("#nskills", "")
        options = page.locator('[role="listbox"] [role="option"]')
        check(options.locator(".skill-rec").count() == 0, "没有相关信号时不标记建议")
        page.keyboard.press("ArrowUp")
        page.keyboard.press("Enter")
        check(page.input_value("#nskills") == "chart", "向上键从最后一个候选开始")
        page.fill("#nskills", "字体")
        check(options.filter(has_text="writer").count() == 1, "按技能说明中的部分文字显示候选")
        page.keyboard.press("ArrowDown")
        poll_applied = True
        if mode == "服务模式":
            # 用本次修改独有的目录说明证明 applyServer 已应用新轮询并重绘候选；
            # 仅收到响应头还不能证明页面处理完成，超时也不能让不变量空转通过。
            description = "文字和字体校对（本次轮询已应用）"
            subprocess.run(
                [sys.executable, str(SCRIPTS / "notes.py"), "skills", str(d), "--add", "writer=" + description],
                check=True,
                capture_output=True,
            )
            poll_applied = wait_dom(
                page,
                "text => skillCatalog.some(s => s.name === 'writer' && s.desc === text)",
                10,
                arg=description,
                condition="轮询应用本次技能目录修改并重绘候选",
            )
        page.keyboard.press("Enter")
        check(poll_applied and page.input_value("#nskills") == "writer", "方向键和回车选择候选")
        page.fill("#nskills", "chart, 字体, custom")
        page.locator("#nskills").evaluate(
            "el => { el.setSelectionRange(9, 9); el.dispatchEvent(new MouseEvent('click', {bubbles:true})); }"
        )
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        check(page.input_value("#nskills") == "chart, writer, custom", "替换光标所在技能并保留前后项")
        page.fill("#nskills", "CHa")
        check(options.filter(has_text="chart").count() == 1, "技能名称搜索不区分大小写")
        page.fill("#nskills", "恶意")
        check(
            options.filter(has_text="unsafe-name").count() == 1 and options.locator("img").count() == 0,
            "技能说明按文本展示，不注入 HTML",
        )
        page.fill("#nskills", "字体")
        page.keyboard.press("ArrowDown")
        page.dispatch_event("#nskills", "keydown", {"key": "Enter", "isComposing": True, "keyCode": 229})
        check(page.input_value("#nskills") == "字体", "输入法组合时回车不选择候选")
        page.fill("#ntext", "合成搜索批注")
        page.fill("#nskills", "custom-skill")
        check(options.count() == 0, "无匹配时不强制选择")
        page.click('[data-act="add"]')  # 空结果浮层不能拦住添加按钮
        check("custom-skill" in page.inner_text("#nlist"), "无匹配的手工技能可随批注保存")
        page.locator('#nlist [data-act="edit"]').first.click()
        page.fill("#eskills", "字体")
        check(options.filter(has_text="writer").count() == 1, "编辑批注时也可按说明搜索")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        page.locator('#nlist [data-act="save"]').first.click()
        check("⚙ writer" in page.inner_text("#nlist"), "编辑批注可保存选择的技能")
        page.click("#alwaysBtn")
        page.fill("#alwaysRows .aname", "图表")
        check(options.filter(has_text="chart").count() == 1, "常驻技能按说明搜索")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        rows = page.locator("#alwaysRows .arow")
        check(rows.count() == 1 and rows.first.locator(".aname").input_value() == "chart", "选择高亮候选时回车不新增行")
        rows.first.locator(".ascope").select_option("讲稿")
        rows.first.locator(".aname").focus()
        page.keyboard.press("Enter")
        check(
            rows.count() == 2 and rows.first.locator(".ascope").input_value() == "讲稿",
            "未选择候选时回车新增行并保留原范围",
        )
        last = rows.last.locator(".aname")
        check(last.evaluate("el => document.activeElement === el"), "新行自动获得焦点")
        last.fill("writer")
        last.dispatch_event("keydown", {"key": "Enter", "isComposing": True, "keyCode": 229})
        check(rows.count() == 2, "输入法组合时回车不新增行")
        page.keyboard.press("Control+Enter")
        check(wait_until(lambda: page.inner_text("#alwaysN") == "2", page, 5), "Ctrl+Enter 保存常驻技能")

    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto((d / "index.html").as_uri())
    exercise(page, "文件模式")
    ctx.close()
    port = free_port()
    server = start_server(d, port)
    try:
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
        exercise(page, "服务模式")
        ctx.close()
    finally:
        stop(server)


def skill_recommendation_checks(browser, tmp: Path):
    d = tmp / "skill_recommendations"
    d.mkdir()
    report = tmp / "合成PPT报告.html"
    report.write_text((FIXTURE / "report.html").read_text(encoding="utf-8"), encoding="utf-8")
    skills = [
        {"name": "plain", "desc": "一般帮助"},
        {"name": "typography", "desc": "字体字号与专业排版"},
        {"name": "humanizer-zh", "desc": "中文写作与措辞润色"},
        {"name": "slides-format-check", "desc": "PPT 幻灯片格式检查"},
    ]
    skills += [{"name": f"extra-{n:02d}", "desc": "其他技能"} for n in range(12)]
    (d / "skills.json").write_text(
        json.dumps({"version": 1, "skills": skills, "always": []}, ensure_ascii=False), encoding="utf-8"
    )
    build(d, report=report, script=None)
    ok(str(tmp) not in (d / "index.html").read_text(encoding="utf-8"), "推荐上下文不暴露本机路径")

    def exercise(page, mode):
        def check(value, label):
            ok(value, f"{mode}：{label}")

        options = page.locator('[role="listbox"] [role="option"]')
        page.fill("#ntext", "请调整字体和对齐")
        page.click("#nskills")
        check(
            options.count() > 0 and "typography" in options.first.inner_text() and "建议" in options.first.inner_text(),
            "根据字体批注优先推荐相关技能",
        )
        page.fill("#ntext", "请修正错别字并润色措辞")
        page.click("#nskills")
        check(options.count() > 0 and "humanizer-zh" in options.first.inner_text(), "批注变化后更新推荐")
        page.fill("#ntext", "")
        page.click("#nskills")
        check(options.count() > 0 and "slides-format-check" in options.first.inner_text(), "材料文件名可影响推荐")
        check(options.count() <= 8, "空输入只显示少量候选")
        more = page.get_by_role("button", name="查看全部技能")
        if more.count():
            more.click()
        check(options.count() == len(skills), "可浏览完整技能目录")
        page.fill("#nskills", "extra-11")
        check(options.filter(has_text="extra-11").count() == 1, "可搜索首屏之外的技能")
        page.fill("#nskills", "")
        page.fill("#ntext", "合成批注")
        page.click('[data-act="add"]')
        page.locator('#nlist [data-act="edit"]').first.click()
        page.fill("#etext", "修改错别字和措辞")
        page.click("#eskills")
        check(options.count() > 0 and "humanizer-zh" in options.first.inner_text(), "编辑批注时按当前内容推荐")
        page.fill("#ntext", "调整字体层级")
        page.click("#nskills")
        check(options.count() > 0 and "typography" in options.first.inner_text(), "新批注推荐不受另一个编辑草稿干扰")

    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto((d / "index.html").as_uri())
    exercise(page, "文件模式")
    ctx.close()
    port = free_port()
    server = start_server(d, port)
    try:
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
        exercise(page, "服务模式")
        ctx.close()
    finally:
        stop(server)
    title_report = tmp / "neutral.html"
    title_report.write_text(
        '<!doctype html><title>合成材料</title><section class="page" data-page="1" data-key="one"><h1>字体层级</h1></section>',
        encoding="utf-8",
    )
    title_review = tmp / "title_recommendations"
    title_review.mkdir()
    (title_review / "skills.json").write_text(
        json.dumps({"version": 1, "skills": skills, "always": []}, ensure_ascii=False), encoding="utf-8"
    )
    build(title_review, report=title_report, script=None)
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto((title_review / "index.html").as_uri())
    page.click("#nskills")
    options = page.locator('[role="listbox"] [role="option"]')
    ok(options.count() > 0 and "typography" in options.first.inner_text(), "当前页面标题可影响技能推荐")
    ctx.close()


def skill_i18n_checks(browser, tmp: Path):
    """技能选择与常驻技能的中英界面：范围存储值不变、搜索覆盖原文、页面与 CLI 一致。

    目录全部合成：大目录、插件命名空间技能、中英混合说明和特殊字符候选。
    """
    d = tmp / "skill_i18n"
    d.mkdir()
    catalog = [{"name": f"skill-{n:03d}", "desc": f"合成说明 {n}"} for n in range(205)]
    catalog += [
        {"name": "sample:sample", "desc": "插件技能 plugin skill"},
        {"name": "润色（中文）", "desc": "中英混合说明 mixed-language"},
        {"name": 'odd"<>&', "desc": "特殊字符 <b>&</b>"},
    ]
    always = [
        {"name": "humanizer-zh", "scope": "讲稿"},
        {"name": "checker", "scope": "报告"},
        {"name": "stylish", "scope": "style"},
        {"name": "every", "scope": "all"},
    ]
    (d / "skills.json").write_text(
        json.dumps({"version": 1, "skills": catalog, "always": always}, ensure_ascii=False), encoding="utf-8"
    )
    build(d, locale="en")

    def exercise(page, mode):
        def check(value, label):
            ok(value, f"{mode}：{label}")

        options = page.locator('[role="listbox"] [role="option"]')
        check(page.get_attribute("#nskills", "placeholder") == "Optional, e.g. humanizer-zh", "英文技能输入提示")
        check(page.inner_text("#alwaysBtn").strip().startswith("Standing skills"), "英文常驻技能按钮")
        check(page.get_attribute("#skillList", "aria-label") == "Skill suggestions", "英文候选列表无障碍名称")
        page.fill("#ntext", "请改标题")
        before = page.locator("#nlist [data-note]").count()
        page.click('[data-act="add"]')
        wait_card(page, before, condition="英文批注卡片出现在列表里")
        check("Standing checker" in page.inner_text("#nlist"), "英文卡片上的常驻技能标记")
        check("Standing every" in page.inner_text("#nlist"), "全部批注范围的常驻技能也标出")
        page.fill("#nskills", "plugin")
        check(options.filter(has_text="sample:sample").count() == 1, "按原始说明搜索命中插件技能")
        page.fill("#nskills", "mixed-language")
        check(options.filter(has_text="润色（中文）").count() == 1, "按英文说明片段搜索命中混合语言技能")
        page.fill("#nskills", "SKILL-204")
        check(options.filter(has_text="skill-204").count() == 1, "首屏之外的大目录候选可搜索")
        page.fill("#nskills", "zzz-no-such")
        check(options.count() == 0 and "No matching skills" in page.inner_text("#skillList"), "英文空结果提示")
        page.click('[data-act="add"]')
        check(page.locator("#nlist [data-note]").count() >= 1, "空结果浮层不拦住下面的添加按钮")
        page.fill("#nskills", "")
        more = page.get_by_role("button", name="See all skills")
        if more.count():
            more.click()
        check(options.count() == len(catalog), "英文可浏览完整技能目录")
        page.locator("#nskills").press("Escape")

        page.click("#alwaysBtn")
        rows = page.locator("#alwaysRows .arow")
        check(rows.count() == 4, "英文常驻技能弹窗列出全部范围")
        check(rows.nth(0).locator(".ascope").input_value() == "讲稿", "范围存储值仍是讲稿")
        check(rows.nth(0).locator(".ascope option").first.inner_text() == "All annotations", "范围下拉显示英文标签")
        check(rows.nth(3).locator(".ascope").input_value() == "all", "全部批注的存储值仍是 all")
        check(page.inner_text("#always .hint").startswith("In this review"), "英文弹窗说明")
        rows.nth(0).locator(".aname").fill("sample:sample")
        rows.nth(0).locator(".ascope").select_option("style")
        # Let the note added above finish its own save before measuring the locale switch.
        page.wait_for_function("() => FILE || (!flushing && savePageQueueEmpty())")
        identity = page.evaluate("savePage")
        draft_before = page.evaluate("""() => ({
          rows: [...document.querySelectorAll('#alwaysRows .arow')].map(r =>
            [r.querySelector('.aname').value, r.querySelector('.ascope').value]),
          saved: JSON.stringify(alwaysSkills), opened: alwaysOpenSig
        })""")
        writes = []

        def record_write(request):
            # Periodic registration is a POST even on an idle page. A change notice or
            # receipt has extra fields and must still fail the no-write assertion.
            if (
                identity
                and request.method == "POST"
                and request.url.endswith("/api/server/save-protection")
                and request.post_data_json == identity
            ):
                return
            if request.method in ("POST", "PATCH", "DELETE"):
                writes.append(request.url)

        page.on("request", record_write)
        page.select_option("#localePick", "zh-CN")
        if identity:
            # Exercise an overlapping heartbeat deterministically, independent of poll timing.
            with page.expect_request("**/api/server/save-protection") as heartbeat:
                page.evaluate("() => registerSavePage()")
            check(heartbeat.value.post_data_json == identity, "切语言期间空队列心跳仅含本页登记信息")
        check(
            rows.nth(0).locator(".ascope option").nth(3).inner_text() == "风格优化"
            and rows.nth(0).locator(".aname").get_attribute("placeholder") == "技能名，如 humanizer-zh"
            and rows.nth(0).locator(".adel").get_attribute("aria-label") == "去掉",
            "弹窗开着切中文刷新范围、输入提示和删除名称",
        )
        page.select_option("#localePick", "en")
        check(
            rows.nth(0).locator(".ascope option").nth(3).inner_text() == "Style"
            and rows.nth(0).locator(".aname").get_attribute("placeholder") == "Skill name, e.g. humanizer-zh"
            and rows.nth(0).locator(".adel").get_attribute("title") == "Remove this one",
            "弹窗开着切英文刷新行文案",
        )
        draft_after = page.evaluate("""() => ({
          rows: [...document.querySelectorAll('#alwaysRows .arow')].map(r =>
            [r.querySelector('.aname').value, r.querySelector('.ascope').value]),
          saved: JSON.stringify(alwaysSkills), opened: alwaysOpenSig
        })""")
        page.remove_listener("request", record_write)
        check(draft_after == draft_before, "弹窗切语言保留临时值和冲突快照")
        check(not writes, f"弹窗切语言不保存或发送写请求（实际 {writes}）")
        rows.nth(0).locator(".aname").focus()
        page.keyboard.press("Control+Enter")
        check(wait_until(lambda: page.inner_text("#alwaysN") == "4", page, 5), "Ctrl+Enter 保存常驻技能")

        page.select_option("#localePick", "zh-CN")
        check(page.get_attribute("#nskills", "placeholder") == "可选，如 humanizer-zh", "中文技能输入提示")
        check(page.inner_text("#alwaysBtn").strip().startswith("常驻技能"), "中文常驻技能按钮")
        page.fill("#nskills", "mixed-language")
        check(options.filter(has_text="润色（中文）").count() == 1, "中文界面仍按原始说明搜索")
        page.click("#alwaysBtn")
        rows = page.locator("#alwaysRows .arow")
        check(rows.nth(0).locator(".ascope").input_value() == "style", "切换语言不改范围存储值")
        check(rows.nth(0).locator(".ascope option").nth(3).inner_text() == "风格优化", "中文范围标签")
        check(rows.nth(0).locator(".aname").input_value() == "sample:sample", "切换语言不改技能调用名")
        page.locator("#always").get_by_role("button", name="取消").click()
        check(
            "sample:sample（风格优化）" in (page.get_attribute("#alwaysBtn", "title") or ""), "中文按钮提示列出范围标签"
        )

    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto((d / "index.html").as_uri())
    exercise(page, "文件模式")
    ctx.close()
    port = free_port()
    server = start_server(d, port)
    try:
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
        exercise(page, "服务模式")
        disk = json.loads((d / "skills.json").read_text(encoding="utf-8"))
        ok(
            [x for x in disk["always"] if x["name"] == "sample:sample"]
            == [{"name": "sample:sample", "scope": "style"}],
            "服务模式保存后 skills.json 里的范围存储值不变",
        )
        ok(len(disk["skills"]) == len(catalog), "保存常驻技能不截断技能目录")
        ctx.close()
    finally:
        stop(server)

    cli = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "skills", str(d), "--locale", "en"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    ok(
        cli.returncode == 0
        and "sample:sample (Style)" in cli.stdout
        and "skill-204" in cli.stdout
        and "Standing skills" in cli.stdout,
        "命令行英文输出与页面保存的结果一致",
    )
    zh = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "skills", str(d), "--locale", "zh-CN"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    ok(zh.returncode == 0 and "sample:sample（风格优化）" in zh.stdout, "命令行中文输出保持原来的范围说法")
    from_review = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "skills", str(d)], capture_output=True, text=True, timeout=60
    )
    ok("Standing skills" in from_review.stdout, "不指定语言时命令行跟随审阅保存的选择")
    notes = disk_notes(d)
    ok(any(n.get("text") == "请改标题" for n in notes), "批注本身不随语言改写")


def full_check_checks(browser, tmp: Path):
    """真实页面提交全量勾稽，并检查 Agent 接收和处理记录。"""
    d = tmp / "full_check"
    build(d)
    port = free_port()
    server = start_server(d, port)
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
        page.click("#handBtn")
        checkbox = page.locator("#hFullCheck")
        if not checkbox.count():
            ok(False, "交给 Agent 时可选择全量勾稽")
            return
        ok(not checkbox.is_checked(), "全量勾稽默认不勾选")
        checkbox.check()
        page.fill("#handMsg", "请核对整份材料")
        page.click("#doHand")
        saved = wait_until(lambda: (d / "handoff.json").exists(), page, 5)
        item = json.loads((d / "handoff.json").read_text())["items"][-1] if saved else {}
        ok(
            item.get("fullCheck") is True
            and item.get("userMessage") == "请核对整份材料"
            and item.get("message", "").count("全量勾稽") == 1,
            "勾选全量勾稽后保存要求和原始附言",
        )
        received = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "wait", str(d), "--timeout", "5"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        ok(received.returncode == 0 and "全量勾稽" in received.stdout, "等待中的 Agent 收到全量勾稽要求")
        page.keyboard.press("j")
        wait_batches(page, "第 1 批")
        page.check("#currentTaskToggle")
        ok(wait_batches(page, "全量勾稽"), "处理记录显示全量勾稽要求")
        page.keyboard.press("Escape")
        page.click("#handBtn")
        ok(page.is_checked("#hFullCheck"), "再次提交时记住这份审阅的勾选状态")

        ctx.set_offline(True)
        page.click("#doHand")
        rid = json.loads((d / "review.json").read_text())["reviewId"]
        key = f"ae.{rid}.queue"
        queued = wait_until(
            lambda: page.evaluate("key => JSON.parse(localStorage.getItem(key) || '[]').length", key) > 0, page, 5
        )
        ok(queued, "断线提交时全量勾稽要求留在待补传队列")
        page.close()
        ctx.set_offline(False)
        old = ctx.new_page()

        def no_full_check(route):
            response = route.fetch()
            body = response.json()
            body["features"] = [feature for feature in body.get("features", []) if feature != "full-check"]
            route.fulfill(response=response, json=body)

        old.route("**/api/notes", no_full_check)
        old.goto(f"http://127.0.0.1:{port}/")
        # 该路由只剥掉 full-check 功能（marks 保留），徽标不会变「旧版服务」；
        # 就绪信号是首次轮询应用后徽标从「未连接」变为「已连接」，此后功能集判定完成
        ready = wait_dom(
            old,
            "() => document.getElementById('mode').textContent.includes('已连接')",
            10,
            condition="首次轮询应用（徽标从「未连接」变为「已连接」）",
        )
        items = json.loads((d / "handoff.json").read_text())["items"]
        remaining = old.evaluate("key => JSON.parse(localStorage.getItem(key) || '[]')", key)
        ok(
            ready and len(items) == 1 and remaining and remaining[0].get("fullCheck") is True,
            "旧服务不能静默丢弃暂存的全量勾稽要求",
        )
        old.click("#handBtn")
        old.click("#doHand")
        ok(old.is_visible("#hFullOld") and old.is_visible("#hand"), "旧服务拒绝新提交的全量勾稽并提示升级")
        old.keyboard.press("Escape")
        old.unroute("**/api/notes", no_full_check)
        flushed = wait_until(lambda: len(json.loads((d / "handoff.json").read_text())["items"]) == 2, old, 7)
        items = json.loads((d / "handoff.json").read_text())["items"]
        ok(flushed and items[-1].get("fullCheck") is True, "新版服务恢复后，暂存的全量勾稽提交自动补传")
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "done",
                str(d),
                "--seq",
                "1",
                "--summary",
                "首批合成全量勾稽已核对",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "claim", str(d)], capture_output=True, text=True, check=True
        )
        items = json.loads((d / "handoff.json").read_text())["items"]
        ok(
            [(item["seq"], item["status"]) for item in items] == [(1, "done"), (2, "claimed")],
            "先收尾第一批再领取第二批，一次只处理一项",
        )
        old.click("#handBtn")
        old.uncheck("#hFullCheck")
        old.click("#doHand")
        saved = wait_until(lambda: len(json.loads((d / "handoff.json").read_text())["items"]) == 3, old, 5)
        items = json.loads((d / "handoff.json").read_text())["items"]
        ok(saved and items[-1].get("fullCheck") is False, "取消勾选后下一批不要求全量勾稽")

        old.click("#handBtn")
        old.check("#hFullCheck")
        old.route("**/api/notes", no_full_check)
        old.click("#doHand")
        # 负面观察：提交经旧服务裁决后必须仍在页面暂存；以旧服务明确拒绝的提示为事件证据
        rejected = wait_toast(
            old, "本地服务不支持修改全量勾稽", condition="旧服务拒绝全量勾稽的提示出现（提交留在页面暂存）"
        )
        items = json.loads((d / "handoff.json").read_text())["items"]
        remaining = old.evaluate("key => JSON.parse(localStorage.getItem(key) || '[]')", key)
        ok(
            rejected and items[-1].get("fullCheck") is False and remaining and remaining[0].get("fullCheck") is True,
            "服务换成旧版后立即提交，也不会丢掉全量勾稽要求",
        )
        old.unroute("**/api/notes", no_full_check)
        flushed = wait_until(
            lambda: json.loads((d / "handoff.json").read_text())["items"][-1].get("fullCheck") is True, old, 7
        )
        ok(flushed, "重新连接新版服务后合并更新暂存的全量勾稽要求")

        old.evaluate(
            """key => localStorage.setItem(key, JSON.stringify([
            {kind:'handoff', message:'旧队列补充', target:'final', allowSubagents:false}
        ]))""",
            key,
        )
        old.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        merged = wait_until(
            lambda: json.loads((d / "handoff.json").read_text())["items"][-1].get("userMessage") == "旧队列补充", old, 7
        )
        item = json.loads((d / "handoff.json").read_text())["items"][-1]
        ok(merged and item.get("fullCheck") is True, "旧版暂存队列没有该字段时保留原有勾选")

        old.click("#handBtn")
        old.uncheck("#hFullCheck")
        old.click("#doHand")
        wait_until(lambda: json.loads((d / "handoff.json").read_text())["items"][-1].get("fullCheck") is False, old, 5)
        old.click("#handBtn")
        old.check("#hFullCheck")
        long_message = "补" * 4000
        old.fill("#handMsg", long_message)

        def legacy_post(route):
            if route.request.method != "POST":
                route.continue_()
                return
            payload = route.request.post_data_json
            payload.pop("fullCheck", None)
            payload.pop("userMessage", None)
            payload["message"] = payload.get("message", "")[:4000]  # 旧服务的附言长度上限
            response = route.fetch(post_data=json.dumps(payload, ensure_ascii=False))
            body = response.json()
            body.pop("acceptedFullCheck", None)
            route.fulfill(response=response, json=body)

        old.route("**/api/handoff", legacy_post)
        old.click("#doHand")
        # 旧服务截短附言且未确认勾选：以「未确认」提示为裁决完成的事件证据
        rejected = wait_toast(old, "服务未确认全量勾稽", condition="旧服务未确认全量勾稽的提示出现（提交留在页面暂存）")
        item = json.loads((d / "handoff.json").read_text())["items"][-1]
        remaining = old.evaluate("key => JSON.parse(localStorage.getItem(key) || '[]')", key)
        ok(
            rejected
            and item.get("fullCheck") is False
            and all(word in item.get("message", "") for word in ("全量勾稽", "报告和讲稿", "有依据", "不确定"))
            and remaining
            and remaining[0].get("fullCheck") is True
            and "截短附言" in old.inner_text("#toast"),
            "提交时旧服务未确认勾选：保留待补传要求",
        )
        old.unroute("**/api/handoff", legacy_post)
        flushed = wait_until(
            lambda: json.loads((d / "handoff.json").read_text())["items"][-1].get("fullCheck") is True, old, 7
        )
        item = json.loads((d / "handoff.json").read_text())["items"][-1]
        ok(flushed and item.get("userMessage") == long_message, "新版服务确认后才清除待补传要求，完整保留长附言")

        old.click("#handBtn")
        old.uncheck("#hFullCheck")
        old.route("**/api/handoff", legacy_post)
        # 先证明旧服务确实收到并改写了这次提交，再等这次补传处理结束；
        # 监听先于 click 注册（action 在注册后执行），毫秒级完成的本地应答不会漏事件
        responded = wait_response(
            old,
            lambda r: r.request.method == "POST" and r.url.endswith("/api/handoff"),
            10,
            condition="本次提交的 POST /api/handoff 响应到达（旧服务被咨询）",
            action=lambda: old.click("#doHand"),
        )
        settled = wait_dom(
            old, "() => flushing === null", 5, condition="本次提交的补传处理已结束（不接受上一次的旧提示）"
        )
        item = json.loads((d / "handoff.json").read_text())["items"][-1]
        remaining = old.evaluate("key => JSON.parse(localStorage.getItem(key) || '[]')", key)
        ok(
            responded
            and settled
            and item.get("fullCheck") is True
            and remaining
            and remaining[0].get("fullCheck") is False,
            "旧服务未确认取消勾选：保留待补传要求",
        )
        old.unroute("**/api/handoff", legacy_post)
        flushed = wait_until(
            lambda: json.loads((d / "handoff.json").read_text())["items"][-1].get("fullCheck") is False, old, 7
        )
        ok(flushed, "新版服务确认后才清除待补传的取消勾选要求")
    finally:
        ctx.close()
        stop(server)


def locale_edit_checks(page, mode, read_notes):
    """语言切换保留已有批注的编辑草稿，保存和取消都以用户的选择为准。"""
    original = read_notes()[0]
    nid = original["id"]
    source = original["page"]
    target = page.evaluate("source => P.find(p => p.n !== source).n", source)
    card = page.locator(f'#nlist [data-note="{nid}"]')
    edited_text = "切换语言后保存的合成批注"

    card.locator('[data-act="edit"]').click()
    page.fill("#etext", edited_text)
    page.fill("#eskills", "locale-test-skill")
    page.select_option("#epage", str(target))
    for locale in ("en", "zh-CN"):
        page.select_option("#localePick", locale)
        ok(
            page.input_value("#epage") == str(target)
            and page.input_value("#etext") == edited_text
            and page.input_value("#eskills") == "locale-test-skill",
            f"{mode}：切换到 {locale} 保留编辑中的正文、技能和目标页",
        )
    ok(read_notes() == [original], f"{mode}：切换语言不会提前保存编辑草稿")
    card.locator('[data-act="save"]').click()

    def saved():
        note = next((n for n in read_notes() if n["id"] == nid), {})
        return (
            note.get("page") == target
            and note.get("text") == edited_text
            and note.get("skills") == ["locale-test-skill"]
        )

    ok(wait_until(saved, page, 5), f"{mode}：保存后批注移动到所选页并保留正文和技能")
    go_page(page, target)
    # 保存后的编辑缓存必须清除；取消也不能被重绘时重新缓存的旧卡片覆盖。
    card.locator('[data-act="edit"]').click()
    ok(page.input_value("#epage") == str(target), f"{mode}：再次编辑使用已保存的页码")
    page.fill("#etext", "这段草稿应被取消")
    page.fill("#eskills", "cancelled-test-skill")
    page.select_option("#epage", str(source))
    page.select_option("#localePick", "en")
    card.locator('[data-act="cancel"]').click()
    card.locator('[data-act="edit"]').click()
    ok(
        page.input_value("#epage") == str(target)
        and page.input_value("#etext") == edited_text
        and page.input_value("#eskills") == "locale-test-skill",
        f"{mode}：取消后重新编辑不会恢复已取消的正文、技能或目标页",
    )
    card.locator('[data-act="cancel"]').click()


def locale_live_controls_checks(browser, tmp):
    """同一页切语言只改系统标签，原文、选区和待提交标注留在原位。"""
    d = tmp / "locale_live_controls"
    build(d, locale="zh-CN")
    # 没有讲稿前言时 auto 也必须先解析成词典支持的具体语言。
    build(tmp / "locale_auto_without_intro", script=None, locale="auto")
    ok(True, "auto 语言在仅报告模式下生成默认简介")
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.goto((d / "index.html").as_uri())
    go_page(page, 3)
    page.evaluate("window.__originalTalk = document.querySelector('#pageScript .talk')")
    body = page.inner_text("#pageScript .talk")
    page.fill("#ntext", "未提交的合成草稿 <&>")
    for lang, start, labels, qa in (
        ("en", "Page 3", ("Talking points", "Transition", "Likely questions"), "Q: "),
        ("zh-CN", "第 3", ("讲法", "过渡", "可能被问"), "问　"),
    ):
        page.select_option("#localePick", lang)
        ok(
            page.inner_text("#stat").startswith(start)
            and all(label in page.inner_text("#pageScript") for label in labels),
            f"同页切到 {lang} 后页码与讲稿标签立即更新",
        )
        ok(
            page.locator("#pageScript .q").first.get_attribute("data-label") == qa,
            f"同页切到 {lang} 后问答前缀立即更新",
        )
        ok(
            page.evaluate("window.__originalTalk === document.querySelector('#pageScript .talk')")
            and page.inner_text("#pageScript .talk") == body
            and page.input_value("#ntext") == "未提交的合成草稿 <&>",
            f"同页切到 {lang} 不替换材料节点或丢失草稿",
        )
        ok(
            page.get_attribute("#host", "lang") == "zh-CN" and page.get_attribute("#pageScript .talk", "lang") == "",
            f"切到 {lang} 后保留报告语言，未知讲稿语言不冒用界面语言",
        )
    special = '<img src=x onerror="window.__quoteInjected=1"> & "原文"'
    page.evaluate(
        """text => {
      quote = text; quoteFrom = '报告';
      sel = {text, from:'报告', pair:{side:'讲稿', text, match:'exact'}};
      quotePair = sel.pair; document.getElementById('pairOn').checked = false;
      showQuote(); updatePairText();
      pendingRegion = {x:10,y:10,w:20,h:20}; drawPins();
      openPinPop('', stage.querySelector('.ae-region.pending'));
    }""",
        special,
    )
    for lang, tip in (("en", "drag"), ("zh-CN", "拖动")):
        # 程序触发 select change，保留已打开的标注浮层来验证重刷。
        page.locator("#localePick").evaluate(
            "(el, lang) => {el.value=lang;el.dispatchEvent(new Event('change'))}", lang
        )
        ok(
            special in page.inner_text("#qbox")
            and page.locator("#qbox img").count() == 0
            and page.evaluate("window.__quoteInjected") is None,
            f"{lang} 引用和对应句的特殊字符只转义一次且不执行 HTML",
        )
        ok(tip in page.locator(".ae-region.pending").get_attribute("title"), f"{lang} 标注工具提示跟随当前语言")
        ok(
            ("New selected area" if lang == "en" else "新框选") in page.inner_text("#pinpop")
            and ("Speaker notes" if lang == "en" else "讲稿") in page.inner_text("#pairText"),
            f"{lang} 已打开浮层与双侧对应句提示刷新",
        )
        ok(
            not page.is_checked("#pairOn") and page.evaluate("pendingRegion.w") == 20,
            f"{lang} 切换不改双侧选择或标注坐标",
        )
    ctx.close()


def locale_editing_checks(page, mode, read_notes):
    """#30：中英文下完成编辑、标注与风格优化的常用操作，存储值与协议说法不变。"""

    def texts(sel):
        return [x.strip() for x in page.locator(sel).all_inner_texts()]

    def has(sel, want):
        return any(want in x for x in texts(sel))

    def visible(sel):
        try:
            page.wait_for_selector(sel, timeout=3000)
            return page.locator(sel).first.is_visible()
        except Exception:
            return False

    dialogs: list[str] = []
    answer = ["dismiss"]

    def on_dialog(dlg):
        dialogs.append(dlg.message)
        (dlg.accept() if answer[0] == "accept" else dlg.dismiss())

    page.on("dialog", on_dialog)

    # ---- 英文：卡片动作与删除确认 ----
    page.select_option("#localePick", "en")
    notes = read_notes()
    nid = notes[0]["id"]
    card = page.locator(f'#nlist [data-note="{nid}"]')
    ok(has(f'#nlist [data-note="{nid}"] .acts button', "Edit"), f"{mode}：英文卡片有编辑按钮")
    ok(has(f'#nlist [data-note="{nid}"] .acts button', "Delete"), f"{mode}：英文卡片有删除按钮")
    dialogs.clear()
    card.locator('[data-act="del"]').click()
    ok(wait_until(lambda: bool(dialogs), page, 5), f"{mode}：删除时弹出确认框")
    ok(
        "Delete this annotation?" in (dialogs[0] if dialogs else ""),
        f"{mode}：英文删除确认用当前语言（实际 {dialogs[:1]}）",
    )
    ok(len(read_notes()) == len(notes), f"{mode}：取消删除不改批注")

    # ---- 英文：选中文字后的操作条与双侧同步 ----
    close_overlays(page)
    go_page(page, 1)
    drag_select(page, page.locator("#pageScript .talk, #slide p, #slide li").first)
    ok(visible("#selbar.on"), f"{mode}：选中文字弹出操作条")
    ok(
        has("#selbar .sbtns button", "Delete")
        and has("#selbar .sbtns button", "Replace")
        and has("#selbar .sbtns button", "Annotate"),
        f"{mode}：英文操作条是删除/改为/批注（实际 {texts('#selbar .sbtns button')}）",
    )
    for sel, attr, want in (
        ("#selbar [data-sel='delete']", "title", "Delete the selected text (D)"),
        ("#selbar [data-sel='replace']", "title", "Replace the selected text with… (R)"),
        ("#selbar [data-sel='comment']", "title", "Annotate using the selected text as a quote (C)"),
        ("#pairRow", "title", "(B toggles)"),
        ("#pinBtn", "title", "Annotate on the report: click to drop a pin, or drag to select an area (P)"),
        ("#styleBtn", "title", "(S)"),
        ("#prev", "title", "(←)"),
        ("#next", "title", "(→)"),
        ("#helpBtn", "title", "(H)"),
        ("#addBtn", "title", "Add annotation"),
    ):
        got = page.get_attribute(sel, attr) or ""
        want = want.replace("{key_placeholder}", "")
        ok(want in got, f"{mode}：{sel} 的 {attr} 是「{want}」（实际 {got!r}）")
        ok("{" not in got, f"{mode}：{sel} 的 {attr} 里残留了未替换的占位符（实际 {got!r}）")
    ok(
        "The other side has the same or a similar sentence" in (page.get_attribute("#pairRow", "title") or ""),
        f"{mode}：英文双侧提示说明勾选后果",
    )
    page.locator("#selbar [data-sel='replace']").click()
    ok(visible("#repbox.on"), f"{mode}：改写框弹出")
    ok("Replace the selected text with:" in page.inner_text("#repbox"), f"{mode}：英文改写框标题")
    ok(
        has("#repbox button", "OK") and has("#repbox button", "Cancel"),
        f"{mode}：英文改写框按钮（实际 {texts('#repbox button')}）",
    )
    close_overlays(page)

    # ---- 英文：标注与风格优化 ----
    ok("Annotate on the report" in page.inner_text("#pinBtn"), f"{mode}：英文标注按钮")

    page.click("#styleBtn")
    ok(visible("#stylemenu.on"), f"{mode}：风格菜单弹出")
    ok(
        has("#stylemenu button", "Whole page") and has("#stylemenu button", "At the mark"),
        f"{mode}：英文风格菜单（实际 {texts('#stylemenu button')}）",
    )
    ok("Style scope:" in page.inner_text("#stylemenu .hint"), f"{mode}：英文风格菜单标题")
    page.click('#stylemenu [data-sm="page"]')
    ok(visible("#styleChip.on"), f"{mode}：英文风格条出现")
    ok(
        page.inner_text("#styleChip").startswith("Style · whole page"),
        f"{mode}：英文风格条写明范围（实际 {page.inner_text('#styleChip')}）",
    )
    ok(page.get_attribute("#ntext", "placeholder").startswith("The direction you want"), f"{mode}：英文风格输入提示")
    page.locator("#styleChip button").click()
    ok(
        page.get_attribute("#ntext", "placeholder").startswith("Write your change request"),
        f"{mode}：取消风格后输入提示回到常规",
    )

    # ---- 英文：页码与讲稿栏 ----
    ok(page.inner_text("#prev").strip().startswith("Previous"), f"{mode}：英文上一页")
    ok(page.inner_text("#next").strip().startswith("Next"), f"{mode}：英文下一页")
    ok("Jump to page" == (page.get_attribute("#jump", "aria-label") or ""), f"{mode}：英文页码下拉无障碍名称")
    stat = page.inner_text("#stat")
    ok(
        stat.startswith("Page ") and " · About " in stat and "in total" in stat,
        f"{mode}：英文统计行页码与时长都完整（实际 {stat!r}）",
    )
    ok("Talking points" in page.inner_text("#pageScript"), f"{mode}：英文讲法标签")
    ok("Page 1" in page.inner_text("#pageScript"), f"{mode}：英文页码")
    jump = texts("#jump option")
    ok(bool(jump) and all(o.startswith("Page ") for o in jump), f"{mode}：英文页码下拉（实际 {jump[:3]}）")

    # ---- 英文长标签在窄窗口下仍可读可操作 ----
    close_overlays(page)
    page.set_viewport_size({"width": 720, "height": 780})
    page.locator("#sidebar").wait_for(state="hidden")
    page.click("#sideToggle")
    for sel, want in (
        ("#addBtn", "Add annotation"),
        ("#pinBtn", "Annotate on the report"),
        ("#styleBtn", "Style"),
        ("#prev", "Previous"),
        ("#next", "Next"),
    ):
        box = page.locator(sel).bounding_box()
        ok(
            box is not None and box["width"] > 0 and box["height"] > 0 and page.locator(sel).is_visible(),
            f"{mode}：窄窗口下 {sel} 仍可见可操作（实际 {box}）",
        )
        ok(want in page.locator(sel).inner_text(), f"{mode}：窄窗口下 {sel} 文字仍是 {want}")
    page.set_viewport_size({"width": 1280, "height": 900})

    # ---- 「本页批注」按钮把列表滚进来 ----
    close_overlays(page)
    if page.locator("#panelBody").is_visible():
        page.click("#panelToggle")
    page.click("#seeList")
    ok(
        page.locator("#panelBody").is_visible() and page.locator("#nlist").is_visible(),
        f"{mode}：点「本页批注」展开底部批注列表",
    )
    ok("On this page" in page.inner_text("#seeList"), f"{mode}：英文界面的本页批注按钮")

    # ---- 说明正文按语言整段切换 ----
    close_overlays(page)
    page.click("#helpBtn")
    ok(visible("#help.on"), f"{mode}：说明弹窗打开")
    ok(
        not page.locator('#help [data-ae-lang="en"]').evaluate("e => e.hidden")
        and page.locator('#help [data-ae-lang="zh-CN"]').evaluate("e => e.hidden"),
        f"{mode}：英文界面只显示英文说明",
    )
    # 说明正文在可滚动容器里，inner_text 拿不全，直接断言对应的语言块
    en_body = page.locator('#help [data-ae-lang="en"]').inner_text()
    ok(
        "Shortcuts:" in en_body and "Annotate on the report (P)" in en_body,
        f"{mode}：英文说明正文覆盖快捷键与标注（实际 {en_body[:40]!r}）",
    )
    page.select_option("#localePick", "zh-CN")
    ok(
        "快捷键：" in page.locator('#help [data-ae-lang="zh-CN"]').inner_text()
        and page.locator('#help [data-ae-lang="en"]').evaluate("e => e.hidden"),
        f"{mode}：切回中文只显示中文说明",
    )
    page.select_option("#localePick", "en")
    close_overlays(page)

    # ---- 英文界面不允许残留未替换的占位符 ----
    leftovers = page.evaluate("""() => {
      const bad = [];
      document.querySelectorAll('[title],[aria-label],[placeholder]').forEach(el => {
        for (const v of [el.getAttribute('title'), el.getAttribute('aria-label'), el.getAttribute('placeholder')]) {
          if (v && v.includes('{')) bad.push(el.tagName + '#' + el.id + ' = ' + v);
        }
      });
      return bad;
    }""")
    ok(not leftovers, f"{mode}：英文界面没有残留占位符（实际 {leftovers}）")

    # ---- 存储值与协议说法不随界面语言改写 ----
    page.fill("#ntext", "英文界面写的批注")
    page.select_option("#ntarget", "报告")
    page.click("#addBtn")
    ok(
        wait_until(lambda: any(n["text"] == "英文界面写的批注" for n in read_notes()), page, 5),
        f"{mode}：英文界面能添加批注",
    )
    added = next((n for n in read_notes() if n["text"] == "英文界面写的批注"), {})
    ok(added.get("target") == "报告", f"{mode}：英文界面写批注，对象存储值仍是报告（实际 {added.get('target')!r}）")
    ok(added.get("text") == "英文界面写的批注", f"{mode}：正文按所写保存，不被系统文案顶替")
    ok('value="报告"' in page.inner_html("#ntarget"), f"{mode}：对象下拉的存储值不变")
    aid = added.get("id")
    ok(aid and has(f'#nlist [data-note="{aid}"] .meta', "Report"), f"{mode}：英文界面显示 Report")

    # ---- 确认后删除生效 ----
    dialogs.clear()
    answer[0] = "accept"
    page.locator(f'#nlist [data-note="{aid}"] [data-act="del"]').click()
    ok(wait_until(lambda: all(n["id"] != aid for n in read_notes()), page, 5), f"{mode}：确认后删除生效")
    answer[0] = "dismiss"


def close_overlays(page):
    """关掉挡在页头上的弹窗：先把焦点移出输入框，再用 Esc（快捷键本身保持不变）。

    Esc 处理同步关闭弹窗，随后的断言按各自条件等待，不需要垫固定等待。
    """
    page.evaluate("() => { if (document.activeElement) document.activeElement.blur() }")
    page.keyboard.press("Escape")


def locale_checks(browser, tmp: Path):
    """最小语言闭环：内嵌词典、0/1/2、切换不写批注，file:// 与服务模式都能加一条普通批注。"""
    d = tmp / "locale_loop"
    d.mkdir()
    build(d, locale="en")
    html = (d / "index.html").read_text(encoding="utf-8")
    ok("function pluralCat(locale, count)" in html and 'REVIEW_LOCALE="en";' in html, "英文审阅把词典运行时嵌进单文件")
    url = (d / "index.html").as_uri()

    ctx = browser.new_context()
    page = ctx.new_page()
    seen: list[str] = []
    page.on("request", lambda req: seen.append(req.url))
    page.goto(url)
    ok(page.evaluate("document.documentElement.lang") == "en", "file:// 按审阅默认显示英文")
    ok(page.inner_text("#addLabel") == "Add annotation", "file:// 添加按钮是英文")
    ok(page.inner_text("#targetLabel") == "Which side to change", "file:// 对象名称是英文")
    ok(page.get_attribute("#ntext", "placeholder") == "Write your change request", "file:// 输入提示是英文")
    ok("No annotations yet." in page.inner_text("#nlist"), "file:// 空列表是英文")
    ok(page.locator("#ntarget option").first.inner_text() == "Report", "英文只改对象的显示文字")
    ok(page.locator("#ntarget option").first.get_attribute("value") == "报告", "对象的存储值仍是报告")
    counts = page.evaluate("() => [0, 1, 2].map(n => tMsg('cli.show.count', {count: n}))")
    ok(counts == ["0 annotations", "1 annotation", "2 annotations"], f"file:// 英文计数 0/1/2（实际 {counts}）")
    ok(page.evaluate("tMsg('viewer.page', {page: 3})") == "Page 3", "file:// 命名占位符按译文替换")
    ok(page.evaluate("interpolate('{{count}} 与 {count}', {count: 2})") == "{count} 与 2", "成对花括号保持字面量")
    fallback = page.evaluate("""() => {
      const backup = CATALOGS.en['viewer.add'];
      delete CATALOGS.en['viewer.add'];
      const before = localeMissing().length;
      const text = tMsg('viewer.add');
      CATALOGS.en['viewer.add'] = backup;
      return {text, recorded: localeMissing().slice(before)};
    }""")
    ok(
        fallback["text"] == "添加批注" and fallback["recorded"] == ["viewer.add"],
        f"缺译回退到另一种语言并留下记录（实际 {fallback}）",
    )
    page.evaluate("setQuote('原句', '报告')")
    en_chip = page.inner_text("#qbox")
    ok("Quote" in en_chip and "Report" in en_chip and "报告" not in en_chip, f"英文引用来源用显示名（实际 {en_chip}）")
    page.fill("#ntext", "草稿还在")
    page.select_option("#localePick", "zh-CN")
    ok(page.input_value("#ntext") == "草稿还在", "file:// 切换语言保留正在写的草稿")
    ok(page.inner_text("#addLabel") == "添加批注", "file:// 切换后按钮回到中文")
    ok(page.inner_text("#targetLabel") == "对象", "file:// 切换后对象名称仍是「对象」")
    ok(
        (page.get_attribute("#ntext", "placeholder") or "").startswith("写修改意见（C）"),
        "file:// 中文输入提示保持原来的长句",
    )
    zh_chip = page.inner_text("#qbox")
    ok("引用（报告）" in zh_chip and "原句" in zh_chip, f"中文引用来源保持原文格式（实际 {zh_chip}）")
    zh_counts = page.evaluate("() => [0, 1, 2].map(n => tMsg('cli.show.count', {count: n}))")
    ok(zh_counts == ["共 0 条", "共 1 条", "共 2 条"], f"file:// 中文计数 0/1/2（实际 {zh_counts}）")
    page.fill("#ntext", "请改标题")
    page.select_option("#ntarget", "报告")
    page.click("#addBtn")
    # 文件模式：mutate 同步写 localStorage，以「批注已入存储」为添加动作的可观察结果
    stored = wait_until(
        lambda: page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes')) || []"),
        page,
        5,
        condition="批注写入本地存储",
    )
    notes = page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    ok(
        stored
        and len(notes) == 1
        and notes[0]["text"] == "请改标题"
        and notes[0]["target"] == "报告"
        and notes[0]["quote"] == "原句"
        and notes[0]["quoteFrom"] == "报告",
        "file:// 批注原文、引用和对象值不随语言改写",
    )
    nid, rid, key = notes[0]["id"], page.evaluate("RID"), page.evaluate("P[0].key")
    zh_quote = page.locator("#nlist blockquote").inner_text()
    ok(zh_quote.startswith("报告：") and "原句" in zh_quote, f"中文批注引用保持「报告：」（实际 {zh_quote}）")
    ok("请改标题" in page.inner_text("#nlist") and "报告" in page.inner_text("#nlist"), "中文列表显示原文和对象")
    page.select_option("#localePick", "en")
    en_quote = page.locator("#nlist blockquote").inner_text()
    ok(
        en_quote.startswith("Report:") and "原句" in en_quote and "报告：" not in en_quote,
        f"英文批注引用改显示名、原文不变（实际 {en_quote}）",
    )
    ok("Report" in page.inner_text("#nlist") and "请改标题" in page.inner_text("#nlist"), "切回英文只改对象显示")
    again = page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    ok(
        again[0]["id"] == nid
        and again[0]["text"] == "请改标题"
        and page.evaluate("RID") == rid
        and page.evaluate("P[0].key") == key,
        "file:// 切换语言不改批注 ID、审阅标识和页面键",
    )
    ok(page.evaluate("localStorage.getItem('ae-locale:' + RID)") == "en", "页面把语言选择存在本机")
    ok(not any(u.endswith(".json") or "/locales/" in u for u in seen), "file:// 不请求词典文件")
    page.evaluate("localStorage.setItem('ae-locale:' + RID, 'fr')")
    page.reload()
    ok(page.evaluate("document.documentElement.lang") == "en", "本机存了无法识别的语言时沿用审阅默认")
    page.evaluate("localStorage.setItem('ae-locale:' + RID, 'zh-CN')")
    page.reload()
    ok(
        page.evaluate("document.documentElement.lang") == "zh-CN" and page.inner_text("#addLabel") == "添加批注",
        "本机保存的语言优先于审阅默认英文",
    )
    locale_edit_checks(
        page, "file://", lambda: page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    )
    locale_editing_checks(
        page, "file://", lambda: page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    )
    ctx.close()

    auto = tmp / "locale_auto"
    auto.mkdir()
    build(auto, locale="auto")
    auto_url = (auto / "index.html").as_uri()
    for browser_locale, expect_lang, label in (
        ("en-US", "en", "Add annotation"),
        ("zh-CN", "zh-CN", "添加批注"),
        ("fr-FR", "en", "Add annotation"),
    ):
        actx = browser.new_context(locale=browser_locale)
        ap = actx.new_page()
        ap.goto(auto_url)
        langs = ap.evaluate("navigator.languages")
        ok(
            ap.evaluate("document.documentElement.lang") == expect_lang and ap.inner_text("#addLabel") == label,
            f"auto + {browser_locale} → {expect_lang}（languages={langs}）",
        )
        actx.close()

    port = free_port()
    server = start_server(d, port)
    try:
        sctx = browser.new_context()
        sp = sctx.new_page()
        net: list[tuple[str, str]] = []
        sp.on("request", lambda req: net.append((req.method, req.url)))
        sp.goto(f"http://127.0.0.1:{port}/")
        sp.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
        ok(sp.inner_text("#addLabel") == "Add annotation", "服务模式沿用审阅默认英文")
        sp.fill("#ntext", "服务里的批注")
        sp.select_option("#ntarget", "讲稿")
        sp.click("#addBtn")
        ok(wait_until(lambda: len(disk_notes(d)) == 1, sp, 5), "服务模式批注落盘")
        stored = disk_notes(d)[0]
        posts = sum(1 for method, _url in net if method == "POST")
        info = json.loads((d / ".annotation-server.json").read_text(encoding="utf-8"))
        rid = sp.evaluate("RID")
        key = sp.evaluate("P[0].key")
        sp.fill("#ntext", "草稿还在")
        sp.select_option("#localePick", "zh-CN")
        # 保留的固定观察窗口（0.7s，覆盖页面 400ms 的草稿防抖定时器）：证明切换语言
        # 不产生任何写请求是负面观察，窗口结束后核对请求计数（原因与预算见 docs/verify/browser-waits.md）
        sp.wait_for_timeout(700)
        kept = disk_notes(d)
        manifest = json.loads((d / "review.json").read_text(encoding="utf-8"))
        ok(sp.input_value("#ntext") == "草稿还在", "服务模式切换语言保留草稿")
        ok(
            len(kept) == 1
            and kept[0]["id"] == stored["id"]
            and kept[0]["text"] == "服务里的批注"
            and kept[0]["target"] == "讲稿",
            "切换语言不改已落盘的批注",
        )
        ok(sum(1 for method, _url in net if method == "POST") == posts, "切换语言没有新的写请求")
        ok(
            manifest["locale"] == "en"
            and manifest["reviewId"] == rid
            and sp.evaluate("P[0].key") == key
            and info.get("port") == port,
            "切换语言不改审阅标识、页面键、默认语言和端口",
        )
        ok(
            not any(
                "/locales/" in url or url.endswith("en.json") or url.endswith("zh-CN.json") for _method, url in net
            ),
            "服务模式不请求词典文件",
        )
        locale_edit_checks(sp, "服务模式", lambda: disk_notes(d))
        locale_editing_checks(sp, "服务模式", lambda: disk_notes(d))
        sctx.close()
    finally:
        stop(server)


E2E_NOTES = [
    {
        "id": "e2enote000000001",
        "page": 3,
        "title": "结论：三季度收入同比增长 12%",
        "target": "报告",
        "text": "把 +12% 改成「同比 +12%」\n第二行也要改",
        "quote": "+12%",
        "quoteFrom": "报告",
        "pin": {"x": 38.8, "y": 59.8},
        "status": "open",
        "at": "2026-10-27T10:19:14Z",
    },
    {
        "id": "e2enote000000002",
        "page": 7,
        "title": "成本",
        "target": "讲稿",
        "text": "改为：删掉整段",
        "quote": "原句甲乙",
        "quoteFrom": "讲稿",
        "status": "drafted",
        "at": "2026-10-27T11:00:00Z",
        "resolution": "已缩短",
        "region": {"x": 5, "y": 20, "w": 60, "h": 30},
        "style": {"scope": "region"},
        "anchor": "table「渠道」",
        "skills": ["humanizer-zh", "dataviz"],
        "pair": {"side": "报告", "match": "exact", "text": "对应句子"},
        "edit": {"op": "replace", "from": "原句甲乙", "to": "删掉整段"},
    },
]


def write_disk_notes(d: Path, notes: list[dict]) -> None:
    """往审阅目录的 notes.json 写批注（走 notes_store，和页面经服务落盘一致）。"""
    code = (
        "import sys,json;sys.path.insert(0,sys.argv[1]);import notes_store as s;from pathlib import Path;"
        "d=Path(sys.argv[2]);"
        "[s.add(d, n) for n in json.loads(sys.argv[3])]"
    )
    subprocess.run(
        [sys.executable, "-c", code, str(SCRIPTS), str(d), json.dumps(notes, ensure_ascii=False)],
        check=True,
        capture_output=True,
    )


def notes_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), *args], capture_output=True, text=True)


def export_import_checks(browser, tmp: Path):
    """#35：双语导出与跨语言导入。页面导出→CLI、CLI 导出→页面、两种语言各自与交叉往返、旧格式不退步。"""
    d = tmp / "export_import"
    build(d, locale="en")
    url = (d / "index.html").as_uri()
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url)
    page.evaluate("v => localStorage.setItem('ae.' + RID + '.notes', JSON.stringify(v))", E2E_NOTES)
    page.reload()  # 文件模式初始化同步渲染（无 await），goto / reload 返回时 DOM 已就绪

    def open_import():
        page.keyboard.press("Escape")  # 先收起可能开着的弹窗（焦点也可能在输入框里）
        page.keyboard.press("n")
        page.click("#openImp")

    switched = page.evaluate("""() => [
      cleanItem({page:1,text:REP_PREFIX+'新句',edit:{op:'delete',from:'原句'}}),
      cleanItem({page:1,text:DEL_TEXT,edit:{op:'replace',from:'原句',to:'旧句'}})
    ].map(n => n.edit)""")
    ok(
        switched == [{"op": "replace", "from": "原句", "to": "新句"}, {"op": "delete", "from": "原句"}],
        "JSON 可见正文能双向切换删除和改写，隐藏结构不能恢复旧操作",
    )

    # 界面是英文：默认导出英文，可显式选中文
    page.click("#notesBtn")
    ok(page.evaluate("document.getElementById('expLang').value") == "auto", "导出语言默认「跟随界面」")
    md_en = page.evaluate("exportText()")
    ok(
        md_en.splitlines()[0] == "<!-- annotation-everything export v1 lang=en -->",
        "英文界面默认导出英文，第一行是格式标记",
    )
    ok("# Annotations · " in md_en, "英文导出用英文包装文字")
    ok("[Report · Pin 1 (x 38.8%, y 59.8%)]" in md_en, "英文导出的标注标签是英文")
    ok(
        "[Script · Region 1 (x 5%, y 20%, w 60%, h 30%)] [Drafted] 改为：删掉整段" in md_en,
        "英文导出保留中文存储值与用户正文原文",
    )
    ok(
        "   > Quote (Script): 原句甲乙" in md_en
        and "   Draft note: 已缩短" in md_en
        and "   Style: Region" in md_en
        and "   Position hint: table「渠道」" in md_en
        and "   Skills: humanizer-zh, dataviz" in md_en
        and "   ↔ Other side (Report · identical): 对应句子" in md_en,
        "英文导出的引用、说明、风格、线索、技能、对应句都是英文标签配中文原文",
    )
    name = page.evaluate("expName('md')")
    ok(
        name.startswith("annotations_")
        and name.endswith(".md")
        and len(name[:-3].rsplit("_", 1)[-1]) == 12
        and page.evaluate("NS") in name,
        f"英文导出的文件名用英文前缀，保留审阅识别与 12 位机器时间（{name}）",
    )
    page.select_option("#expLang", "zh-CN")
    md_zh = page.evaluate("exportText()")
    ok(md_zh.splitlines()[0] == "<!-- annotation-everything export v1 lang=zh-CN -->", "英文界面可显式选中文导出")
    ok(
        "# 批注 · " in md_zh
        and "【已初改·待复核】改为：删掉整段" in md_zh
        and "   风格优化：框选处" in md_zh
        and "   技能：humanizer-zh、dataviz" in md_zh,
        "中文导出与改动前一致",
    )

    # 常驻技能管理和双语导出组合后，所有范围仍能从实际导出正文往返。
    standing = [{"name": f"sample-{i}", "scope": scope} for i, scope in enumerate(("all", "报告", "讲稿", "style"))]
    standing_roundtrips = page.evaluate(
        """items => {
      const saved = alwaysSkills, choice = $("expLang").value;
      try {
        alwaysSkills = items;
        return ["zh-CN", "en"].map(lang => {
          $("expLang").value = lang;
          const text = exportText();
          return {lang, text, parsed: importAlways(text)};
        });
      } finally { alwaysSkills = saved; $("expLang").value = choice; }
    }""",
        standing,
    )
    for result in standing_roundtrips:
        ok(result["parsed"] == standing, f"{result['lang']} 导出的常驻技能保留全部范围与调用名，跨语言导入可还原")
    legacy_standing = standing_roundtrips[0]["text"].split("\n", 1)[1]
    ok(page.evaluate("text => importAlways(text)", legacy_standing) == standing, "没有格式标记的旧中文常驻技能仍可导入")

    # 解析按格式标记选文法，与导入界面 locale 无关：两种导出在中文界面下都读得对
    page.select_option("#localePick", "zh-CN")  # 界面语言切换同步重绘，无需等待
    got_en = page.evaluate("t => parseImport(t)", md_en)
    got_zh = page.evaluate("t => parseImport(t)", md_zh)
    ok(got_en == got_zh, "同一批注的中英文导出，在中文界面下解析结果一致")
    ok(
        [n["target"] for n in got_en] == ["报告", "讲稿"]
        and [n["status"] for n in got_en] == ["open", "drafted"]
        and got_en[1]["style"] == {"scope": "region"}
        and got_en[1]["edit"] == {"op": "replace", "from": "原句甲乙", "to": "删掉整段"}
        and got_en[1]["pair"] == {"side": "报告", "match": "exact", "text": "对应句子"}
        and got_en[1]["skills"] == ["humanizer-zh", "dataviz"]
        and got_en[0]["text"] == "把 +12% 改成「同比 +12%」\n第二行也要改",
        "英文导出在中文界面导入后还原出中文存储值、结构化字段与多行正文",
    )

    # 中文界面导入英文导出 → 按中文协议值落库
    open_import()
    page.fill("#impText", md_en)
    page.click("#doImp")
    landed = wait_until(
        lambda: page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes')) || []"),
        page,
        5,
        condition="导入的批注写入本地存储",
    )
    landed = page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    ok(
        landed
        and len(landed) == 2
        and [n["target"] for n in landed] == ["报告", "讲稿"]
        and landed[1]["status"] == "drafted",
        "中文界面导入英文导出：批注按中文协议值落库",
    )

    # 页面导出 → CLI 导入（导出的语言与界面不同）
    md_from_page = page.evaluate("exportText()")
    f = tmp / "from_page.md"
    f.write_text(md_from_page, encoding="utf-8")
    cli_dir = tmp / "cli_review"
    build(cli_dir)
    write_disk_notes(cli_dir, E2E_NOTES[:1])
    r = notes_cli("import", str(cli_dir), str(f))
    ok(
        r.returncode == 0 and "新增 1 条" in r.stdout and "跳过重复 1 条" in r.stdout,
        f"页面导出交给 CLI 导入成功，内容相同的按既有规则跳过（{r.stdout.strip()[:46]}）",
    )
    ok(all(n["target"] in ("报告", "讲稿", "报告和讲稿") for n in disk_notes(cli_dir)), "CLI 落库的协议值仍是中文")

    # CLI 导出（另一种语言）→ 页面导入
    r = notes_cli("export", str(cli_dir), "--lang", "en")
    ok(
        r.returncode == 0 and r.stdout.splitlines()[0] == "<!-- annotation-everything export v1 lang=en -->",
        "CLI 可显式导出英文",
    )
    page.evaluate("v => localStorage.setItem('ae.' + RID + '.notes', '[]')")
    page.reload()
    open_import()
    page.fill("#impText", r.stdout)
    page.click("#doImp")
    back = wait_until(
        lambda: page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes')) || []"),
        page,
        5,
        condition="导入的批注写入本地存储",
    )
    back = page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    ok(
        back and len(back) == 2 and [n["target"] for n in back] == ["报告", "讲稿"] and back[1]["status"] == "drafted",
        "CLI 的英文导出能在中文页面里导入，状态与协议值都对",
    )

    # 旧中文格式不退步；认不出的文字有明确规则
    legacy = (
        "## 第 4 页｜收入\n1. 【报告和讲稿】删除引用的这段文字\n   > 引用（报告）：甲乙丙\n"
        "   ↔ 另一侧（讲稿·相近）：丁戊己\n"
        "2. 【讲稿】讲法太绕\n"
        "   技能：humanizer-zh（常驻·讲稿）、dataviz（这条指定）——处理这条前先调用这些技能\n"
    )
    got_legacy = page.evaluate("t => parseImport(t)", legacy)
    ok(
        got_legacy
        and got_legacy[0]["edit"] == {"op": "delete", "from": "甲乙丙"}
        and got_legacy[0]["pair"]["side"] == "讲稿",
        "没有标记的旧中文导出仍按中文文法读",
    )
    ok(got_legacy[1]["skills"] == ["dataviz"], "技能行里的来源标签与命令行一致地剥掉，常驻技能不写进单条")
    page.evaluate("v => localStorage.setItem('ae.' + RID + '.notes', '[]')")
    page.reload()
    open_import()
    page.fill("#impText", legacy)
    page.click("#doImp")
    ok(
        wait_until(
            lambda: len(page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes')) || []")) == 2,
            page,
            5,
            condition="旧格式导入的 2 条批注写入本地存储",
        ),
        "旧中文格式能导进页面",
    )
    page.fill("#impText", "完全不是批注导出的文字")
    page.click("#doImp")
    ok(
        wait_toast(page, "无法识别", condition="认不出文字的提示出现"),
        f"认不出的文字给出明确提示（{page.inner_text('#toast')[:30]}）",
    )
    page.fill("#impText", "<!-- annotation-everything export v9 lang=en -->\n")
    page.click("#doImp")
    ok(wait_toast(page, "v9", condition="不认识格式的提示出现"), "不认识的格式版本也给出明确提示")
    ctx.close()


def english_script_checks(browser, tmp: Path):
    """#34：英文讲稿在两种界面语言下都能逐页浏览；缺页时按宽容模式显示空讲稿。"""
    d = tmp / "english_script"
    d.mkdir()
    build(d, script=FIXTURE / "script.en.md", locale="en")
    url = (d / "index.html").as_uri()
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url)
    go_page(page, 3)
    script = page.inner_text("#pageScript")
    ok(
        "Talking points" in script and "Transition" in script and "Likely questions" in script,
        f"英文讲稿用英文栏目标签（实际 {script[:40]!r}）",
    )
    ok("Conclusion: Q3 revenue up 12% year on year" in script, "英文讲稿的标题按原文显示")
    ok("Revenue grew 12% year on year" in script and "Same-store growth was 4%" in script, "英文讲稿正文按原文显示")
    ok("1.5 min" in script, "英文时长按原文显示")
    ok("In the revenue mix, delivery keeps taking share" in script, "英文过渡按原文显示")
    ok("About two thirds of the increase" in script, "英文问答按原文显示")
    # 栏目条里的「开篇 结论与收入」是报告目录推出来的板块名（报告是中文的），不属于讲稿翻译
    ok(
        "三季度收入同比增长 12%" not in script and "主要来自新开的 3 家门店" not in script,
        "英文讲稿不被换成中文讲稿的内容",
    )
    page.select_option("#localePick", "zh-CN")
    go_page(page, 4)  # 栏目条在翻页时按当前语言重画
    go_page(page, 3)
    zh_script = page.inner_text("#pageScript")
    ok(
        "讲法" in zh_script and "过渡" in zh_script and "可能被问" in zh_script,
        f"切到中文界面只换栏目标签（实际 {zh_script[:60]!r}）",
    )
    ok(
        "Revenue grew 12% year on year" in zh_script and "1.5 min" in zh_script,
        "切到中文界面讲稿正文和时长仍是英文原文",
    )
    ok("Conclusion: Q3 revenue up 12% year on year" in zh_script, "切到中文界面标题仍是英文原文")
    page.select_option("#localePick", "en")

    # 缺页：--lenient 以报告页序为准，缺讲稿的那一页显示空讲稿，其余页不受影响
    missing = tmp / "script-missing.md"
    missing.write_text((FIXTURE / "script.en.md").read_text(encoding="utf-8").split("### Page 6")[0], encoding="utf-8")
    md = tmp / "english_missing"
    md.mkdir()
    build(md, script=missing, locale="en", name="en-missing", lenient=True)
    mpage = ctx.new_page()
    mpage.goto((md / "index.html").as_uri())
    go_page(mpage, 5)
    ok("Green coffee is up 9%" in mpage.inner_text("#pageScript"), "缺页不影响前面各页的讲稿")
    go_page(mpage, 6)
    ok("(No speaker notes on this page)" in mpage.inner_text("#pageScript"), "缺讲稿的那一页显示空讲稿，不报错")
    mpage.close()
    ctx.close()


def handoff_i18n_checks(browser, tmp: Path):
    """#32：提交、复核与处理记录在中英两种语言下同一含义；切语言不重新提交、不改选项。"""
    d = tmp / "handoff_i18n"
    d.mkdir()
    build(d, locale="en", name="handoff-i18n")
    port = free_port()
    server = start_server(d, port)
    ctx = browser.new_context()
    net: list[tuple[str, str]] = []
    try:
        page = ctx.new_page()
        page.on("request", lambda req: net.append((req.method, req.url)))
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
        add_note(page, "把口径改成同比")
        go_page(page, 4)
        add_note(page, "表格加上单位")
        # 服务态徽标回到「已连接」= 这两条批注的写请求都已确认（不再是 held for sending）
        ok(
            wait_until(
                lambda: page.inner_text("#mode") == "● Connected to the local service",
                page,
                8,
                condition="两条批注的写请求均已确认（徽标回到已连接）",
            ),
            f"英文服务态徽标（实际 {page.inner_text('#mode')!r}）",
        )
        ok(page.locator("#handBtn span").first.inner_text() == "Hand to the agent for revision", "英文改稿提交按钮")
        page.click("#handBtn")
        ok(page.inner_text("#handTitle") == "Hand to the agent for revision", "英文提交弹窗标题")
        ok(page.inner_text("#doHandLabel") == "Hand to the agent for revision", "英文提交按钮（弹窗内）")
        labels = [page.locator("#hTargetRow label").nth(k).inner_text() for k in range(2)]
        ok(
            labels == ["be finalized", "stop at drafted, waiting for review"],
            f"英文「这批做到」两个选项（实际 {labels}）",
        )
        ok(page.inner_text("#hSubRow") == "Allow subagents", "英文子代理选项")
        ok(page.inner_text("#hFullRow") == "Full check (consistency across the whole material)", "英文全量勾稽选项")
        ok(
            page.get_attribute(
                "#handMsg",
                "placeholder",
            )
            == "A note for the agent (optional): for example “start with pages 7–12, leave the numbers alone”",
            "英文附言提示",
        )
        ok("Once you submit" in page.inner_text("#handHelp"), "英文提交说明")
        ok(page.locator("#handHist span").first.inner_text() == "Processing history", "英文处理记录入口")

        # 结构化选项与显示语言无关：提交后落盘的字段是同一套
        page.check('input[name="htarget"][value="review"]')
        page.check("#hSub")
        page.check("#hFullCheck")
        page.fill("#handMsg", "先改第 2 页")
        open_lines = page.inner_text("#handInfo")
        ok("open annotations, on pages" in open_lines, f"英文批次范围（实际 {open_lines!r}）")
        page.click("#doHand")
        ok(wait_until(lambda: (d / "handoff.json").exists(), page, 5), "提交写进 handoff.json")
        item = json.loads((d / "handoff.json").read_text(encoding="utf-8"))["items"][-1]
        ok(
            (item["target"], item["allowSubagents"], item["fullCheck"], item["userMessage"])
            == ("review", True, True, "先改第 2 页"),
            "结构化选项和原始附言不随语言改写",
        )
        ok(item["message"].count("全量勾稽") == 1, "全量勾稽的固定兼容提示保持原文")
        ok(
            wait_until(lambda: "batch 1 waiting to be claimed" in page.inner_text("#handState"), page, 5),
            f"英文提交状态徽标（实际 {page.inner_text('#handState')!r}）",
        )
        ok("Note: 先改第 2 页" in (page.get_attribute("#handState", "title") or ""), "徽标提示里附言保持原文")

        received = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "wait", str(d), "--timeout", "5", "--locale", "en"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        out = received.stdout
        ok(received.returncode == 0 and "# Handed to the agent: batch 1" in out, "等待中的 Agent 收到英文提交")
        ok("Note from the user: 先改第 2 页" in out, "英文输出里原始附言保持原文")
        ok("Stop at “drafted, waiting for review” and wait for the user" in out, "英文说明停在待复核")
        ok("you may dispatch subagents" in out, "英文说明子代理权限")
        ok(
            "full check: go through the whole report and the speaker notes" in out
            and "evidence" in out
            and "uncertain or you did not check" in out,
            "英文全量勾稽保留全部约束",
        )
        ok("At submit time 2 annotations were open, on pages 1, 4." in out, "英文说明批次范围")
        ok(
            wait_until(lambda: "Agent claimed batch 1" in page.inner_text("#handState"), page, 8),
            f"接收后英文徽标（实际 {page.inner_text('#handState')!r}）",
        )
        ok("Chat receipt unconfirmed" in page.inner_text("#agentDelivery"), "英文区分后台认领与聊天接手回执")

        delivery_cases = page.evaluate("""async () => {
          const original = await getNotes(), result = [];
          try {
            for (const [seq, status, event] of [[1, "claimed", "handoff"],
                [2, "pending", "handoff"], [1, "review", "handoff"],
                [1, "reviewing", "review"]]) {
              applyServer({...original,
                handoff: {...original.handoff, latest: {...original.handoff.latest, seq, status}},
                agentDelivery: {adapter: "codex-desktop", seq: 1, event, state: "received"}});
              result.push({receipt: document.getElementById("agentDelivery").textContent,
                state: document.getElementById("handState").textContent});
            }
          } finally { applyServer(original); }
          return result;
        }""")
        ok(delivery_cases[0]["receipt"] == "Chat receipt confirmed", "同批同阶段的聊天回执可确认接手")
        ok("unconfirmed" in delivery_cases[1]["receipt"], "新批次不能沿用上一批的接手回执")
        ok("unconfirmed" in delivery_cases[2]["receipt"], "请求复核不能沿用初改的接手回执")
        ok(
            delivery_cases[3]["receipt"] == "Chat receipt confirmed" and "claimed review" in delivery_cases[3]["state"],
            "复核回执独立确认，认领状态只表示已认领",
        )

        page.keyboard.press("j")
        wait_batches(page, "Batch 1")
        page.check("#currentTaskToggle")
        history = page.inner_text("#batchList") + page.inner_text("#batchSum")
        posts_after_submit = sum(1 for method, _url in net if method == "POST")
        ok("Batch 1" in history and "in progress" in history, f"英文处理记录（实际 {history[:60]!r}）")
        ok(
            "Asks for: stop at drafted, waiting for review, subagents allowed, full check" in history,
            "英文处理记录里的提交选项",
        )
        ok("Note: 先改第 2 页" in history, "英文处理记录里附言保持原文")
        ok(
            ("Draft · " in history or "Handling · " in history) and "claimed" in history,
            f"英文阶段轨迹（实际 {history!r}）",
        )
        page.keyboard.press("Escape")

        # 切到中文：只改显示，不重新提交、不改选项、不请求新接口
        before = json.loads((d / "handoff.json").read_text(encoding="utf-8"))["items"]
        page.click("#handBtn")
        page.select_option("#localePick", "zh-CN")  # 界面语言切换同步重绘；后续断言按可观察状态核对
        ok(
            len(json.loads((d / "handoff.json").read_text(encoding="utf-8"))["items"]) == len(before),
            "切换语言不重新提交",
        )
        ok(sum(1 for method, _url in net if method == "POST") == posts_after_submit, "切换语言没有新的写请求")
        ok(
            page.is_checked("#hFullCheck")
            and page.is_checked("#hSub")
            and page.is_checked('input[name="htarget"][value="review"]'),
            "切换语言不改变已选选项",
        )
        ok(page.inner_text("#handTitle") == "交给 Agent 改稿", "切换后弹窗标题回到中文")
        ok(page.inner_text("#hFullRow") == "全量勾稽（检查全文前后一致性）", "切换后全量勾稽选项回到中文")
        ok(page.inner_text("#mode") == "● 已连接本地服务", "切换后服务态徽标回到中文")
        ok("第 1 批" in page.inner_text("#handState"), "切换后提交状态徽标回到中文")
        ok(
            "还没交给 Agent" not in page.inner_text("#resume") and "第 1 批" in page.inner_text("#resume"),
            f"切换后恢复提示回到中文（实际 {page.inner_text('#resume')!r}）",
        )
        # 关掉弹窗再切语言：提交按钮是常驻元素，文字也要跟上（不能留着上一种语言）
        page.keyboard.press("Escape")
        for pick, want in (("en", "Hand to the agent for revision"), ("zh-CN", "交给 Agent 改稿")):
            page.select_option("#localePick", pick)
            ok(
                wait_dom(
                    page,
                    "w => document.getElementById('doHandLabel').textContent === w",
                    5,
                    arg=want,
                    condition=f"提交按钮文字变为「{want}」",
                ),
                f"关掉弹窗后切到 {pick}，提交按钮文字是「{want}」（实际 {page.text_content('#doHandLabel')!r}）",
            )

        # 中文下把这一批走到「已初改·待复核」：状态在两种语言下都核对得上
        note_id = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "show", str(d), "--json"],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout
        first = json.loads(note_id)["notes"][0]["id"]
        subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "resolve", str(d), first, "--note", "改成同比", "--seq", "1"],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        done = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "done",
                str(d),
                "--seq",
                "1",
                "--summary",
                "初改 1 条",
                "--locale",
                "zh-CN",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        ok(
            "初改完成" in done.stdout and "按用户要求停在这里" in done.stdout,
            f"中文收尾走到待复核（rc={done.returncode} out={done.stdout[:120]!r} err={done.stderr[:200]!r}）",
        )
        ok(
            wait_until(lambda: "待复核" in page.inner_text("#handState"), page, 8),
            f"中文待复核徽标（实际 {page.inner_text('#handState')!r}）",
        )
        page.select_option("#localePick", "en")
        ok(
            wait_until(lambda: "awaiting review" in page.inner_text("#handState"), page, 8),
            f"英文待复核徽标（实际 {page.inner_text('#handState')!r}）",
        )
        page.click("#handBtn")
        ok(
            "Batch 1 is drafted · awaiting review (1)" in page.inner_text("#handDrafts")
            and "Ask the agent to review" in page.inner_text("#handDrafts"),
            f"英文待复核批次行（实际 {page.inner_text('#handDrafts')!r}）",
        )
        page.click('#handDrafts [data-hreview="1"]')
        ok(
            "Batch 1 has 1 annotation drafted and waiting for review" in page.inner_text("#handInfo"),
            f"英文复核说明（实际 {page.inner_text('#handInfo')!r}）",
        )
        ok(page.inner_text("#handTitle") == "Ask the agent to review batch 1", "英文请求复核标题")
        ok(page.inner_text("#doHandLabel") == "Ask for the review", "英文请求复核按钮")
        page.keyboard.press("Escape")

        # 复核定稿：跳过复核直接定稿，确认框与结果状态都用当前语言
        page.click("#handBtn")
        confirms: list[str] = []
        page.on("dialog", lambda dlg: (confirms.append(dlg.message), dlg.accept()))
        page.click('#handDrafts [data-hfinal="1"]')
        ok(
            confirms == ["Skip the review and mark the 1 drafts in batch 1 as resolved?"],
            f"英文直接定稿的确认框（实际 {confirms}）",
        )
        ok(
            wait_until(lambda: "Agent finished · batch 1" in page.text_content("#handState"), page, 8),
            f"复核定稿后英文徽标（实际 {page.text_content('#handState')!r}）",
        )
        page.keyboard.press("Escape")

        # 断线提交、待补传与重连重试：英文说清状态与恢复方式，不把未确认的提交说成已保存
        items = json.loads((d / "handoff.json").read_text(encoding="utf-8"))["items"]
        ctx.set_offline(True)
        page.click("#handBtn")
        page.fill("#handMsg", "断线时补一条")
        page.click("#doHand")
        ok(
            wait_until(lambda: page.text_content("#handState") == "Hand to the agent (held for sending)", page, 6),
            f"断线提交英文说清还在暂存（实际 {page.text_content('#handState')!r}）",
        )
        ok("held for sending" in page.inner_text("#mode"), f"待补传英文计数（实际 {page.inner_text('#mode')!r}）")
        ok(
            len(json.loads((d / "handoff.json").read_text(encoding="utf-8"))["items"]) == len(items),
            "未确认的提交不写进 handoff.json",
        )
        ok(
            wait_until(
                lambda: (
                    "Nothing is running on port" in page.inner_text("#srvBar")
                    and "serve.py" in page.inner_text("#srvBar")
                ),
                page,
                10,
            ),
            f"断线时英文提示条给出恢复方式（实际 {page.inner_text('#srvBar')[:80]!r}）",
        )
        page.keyboard.press("Escape")
        ctx.set_offline(False)
        ok(
            wait_until(
                lambda: len(json.loads((d / "handoff.json").read_text(encoding="utf-8"))["items"]) == len(items) + 1,
                page,
                10,
            ),
            "重连后暂存的提交自动补传",
        )
        ok(
            wait_until(lambda: "Held changes have been sent" in (page.inner_text("#toast") or ""), page, 10),
            f"重连后英文提示（实际 {page.inner_text('#toast')!r}）",
        )

        # 服务不匹配：英文说清端口上现在是谁、改动没有写进别人的审阅
        def wrong_review(route):
            response = route.fetch()
            body = response.json()
            body["reviewId"] = "0123456789abcdef"
            route.fulfill(response=response, json=body)

        page.route("**/api/notes", wrong_review)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        ok(
            wait_until(lambda: "Wrong service" in page.inner_text("#mode"), page, 8),
            f"服务不匹配英文徽标（实际 {page.inner_text('#mode')!r}）",
        )
        ok(
            "not this review's service" in (page.get_attribute("#mode", "title") or ""),
            "服务不匹配英文提示说清改动没有写进别人的审阅",
        )
        ok(
            "has some other program on it" in page.inner_text("#srvBar") and "serve.py" in page.inner_text("#srvBar"),
            f"不匹配时英文提示条说清端口上是谁、怎么恢复（实际 {page.inner_text('#srvBar')[:90]!r}）",
        )
        page.unroute("**/api/notes", wrong_review)

        ctx.close()

        # 旧服务：选项不被静默丢掉，提示用当前语言说清怎么恢复
        old = browser.new_context()
        opage = old.new_page()

        def no_full_check(route):
            response = route.fetch()
            body = response.json()
            body["features"] = [f for f in body.get("features", []) if f not in ("full-check", "marks")]
            route.fulfill(response=response, json=body)

        opage.route("**/api/notes", no_full_check)
        opage.goto(f"http://127.0.0.1:{port}/")
        wait_mode(opage, "old", condition="旧服务徽标出现（首次轮询按功能集判定）")
        ok("Old service" in opage.inner_text("#mode"), f"旧服务英文徽标（实际 {opage.inner_text('#mode')!r}）")
        ok("does not know about area marks" in (opage.get_attribute("#mode", "title") or ""), "旧服务英文提示")
        opage.click("#handBtn")
        ok(
            opage.is_visible("#hFullOld") and "does not support the full check" in opage.inner_text("#hFullOld"),
            "旧服务英文提示说清怎么恢复",
        )
        opage.keyboard.press("Escape")
        opage.unroute("**/api/notes", no_full_check)
        old.close()
        ctx.close()
    finally:
        ctx.close()
        stop(server)


def finalize_all_checks(browser, tmp: Path):
    """#132：只通过对照页确认定稿；合成状态经真实存储接口准备。"""

    def seed(directory, *, active=False):
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import notes_store as store
d = Path(sys.argv[2])
for state in (['drafted', 'review', 'claimed', 'reviewing'] if sys.argv[3] == 'active' else ['drafted', 'review']):
    nid = store.add(d, {'page': 1, 'text': 'Synthetic draft'})[1]['id']
    seq = store.handoff_submit(d, '', target='review')[1]['seq']
    store.handoff_claim(d, seq=seq)
    store.set_status(d, nid, 'resolved', by='Synthetic', resolution='Synthetic change')
    if state != 'claimed':
        store.handoff_done(d, seq=seq)
    if state in ('review', 'reviewing'):
        store.handoff_request_review(d, seq)
    if state == 'reviewing':
        store.handoff_claim(d, seq=seq, stage='review')
"""
        subprocess.run(
            [sys.executable, "-c", code, str(SCRIPTS), str(directory), "active" if active else "ready"],
            check=True,
            capture_output=True,
        )

    for locale in ("zh-CN", "en"):
        d = tmp / ("finalize_all_" + locale)
        build(d, locale=locale, name="Synthetic finalization")
        seed(d, active=locale == "zh-CN")
        port = free_port()
        server = start_server(d, port)
        ctx = browser.new_context()
        try:
            page = ctx.new_page()
            base = f"http://127.0.0.1:{port}"
            posts = []
            page.on(
                "request",
                lambda req: (
                    posts.append(req.url)
                    if req.method == "POST" and req.url.endswith("/api/handoff/finalize-all")
                    else None
                ),
            )
            page.goto(base)
            button = page.locator("#finalizeAllBtn")
            button.wait_for(state="visible")
            label = "全部定稿（2 条）" if locale == "zh-CN" else "Finalize all (2)"
            ok(
                page.get_by_role("button", name=label, exact=True).count() == 1,
                f"全部定稿按钮显示跨批条数并有无障碍名称（{locale}）",
            )
            artifacts = os.environ.get("AE_FINALIZE_ARTIFACTS")
            if artifacts:
                output = Path(artifacts)
                output.mkdir(parents=True, exist_ok=True)
                capture_screenshot(page, output / ("finalize-all." + ("zh" if locale == "zh-CN" else "en") + ".png"))
            before = page.request.get(base + "/api/notes").json()
            confirmations = []

            def cancel(dialog):
                confirmations.append(dialog.message)
                dialog.dismiss()

            page.once("dialog", cancel)
            button.focus()
            button.press("Enter")
            page.wait_for_function("() => !document.getElementById('finalizeAllBtn').disabled")
            after = page.request.get(base + "/api/notes").json()
            ok(
                len(confirmations) == 1
                and not posts
                and before["notes"] == after["notes"]
                and before["handoff"] == after["handoff"],
                f"键盘打开一次确认，取消不改变状态（{locale}）",
            )
            text = confirmations[0] if confirmations else ""
            ok(
                ("第 1 批（1 条）" in text and "第 2 批（1 条）" in text and "跳过 2 条" in text)
                if locale == "zh-CN"
                else ("Batch 1 (1)" in text and "Batch 2 (1)" in text and "Drafts to skip: 0" in text),
                f"确认列出将定稿条数、批次和跳过条数（{locale}）",
            )
            page.once("dialog", lambda dialog: (confirmations.append(dialog.message), dialog.accept()))
            button.click()
            expected = (
                "已定稿 2 条初改，完成 2 批；跳过 2 条。"
                if locale == "zh-CN"
                else "Drafts finalized: 2; batches completed: 2; skipped: 0."
            )
            ok(
                wait_dom(
                    page,
                    "expected => document.getElementById('finalizeAllInfo').textContent.includes(expected)",
                    8,
                    arg=expected,
                ),
                f"完成提示以实际定稿和跳过条数为准（{locale}）",
            )
            ok(
                len(confirmations) == 2 and len(posts) == 1 and not button.is_visible(),
                f"确认一次写入，完成后按钮和计数自动更新（{locale}）",
            )
            actual = page.request.get(base + "/api/notes").json()
            ok(
                sum(note["status"] == "resolved" for note in actual["notes"]) == 2,
                f"跨批初改通过服务落盘为已处理（{locale}）",
            )
            if locale == "zh-CN":
                info = page.inner_text("#finalizeAllInfo")
                ok("正在处理" in info and "正在复核" in info, "部分成功说明处理中与复核中的跳过原因")
                page.select_option("#localePick", "en")
                ok(
                    "Drafts finalized: 2" in page.inner_text("#finalizeAllInfo")
                    and "being reviewed" in page.inner_text("#finalizeAllInfo"),
                    "切换语言后结果与跳过原因按当前语言显示",
                )
                continue

            # 确认框已打开时接收其中一批复核：仍只发送一次写请求。
            seed(d)
            button.wait_for(state="visible")
            preview = page.request.get(base + "/api/notes").json()["handoff"]["finalizable"]
            review_seq = preview["batches"][-1]["seq"]

            def claim_then_accept(dialog):
                result = notes_cli("claim", str(d), "--stage", "review", "--seq", str(review_seq))
                if result.returncode:
                    raise AssertionError(result.stderr)
                dialog.accept()

            page.once("dialog", claim_then_accept)
            button.click()
            ok(
                wait_dom(
                    page,
                    "() => document.getElementById('finalizeAllInfo').textContent.includes('Drafts finalized: 1; batches completed: 1; skipped: 1.')",
                    8,
                ),
                "确认期间被接收复核的批次跳过，部分成功不显示全部成功",
            )
            ok("being reviewed" in page.inner_text("#finalizeAllInfo"), "竞态跳过结果说明正在复核")

            # 功能协商：旧服务即使还有初改，也不会出现可点击的全部定稿按钮。
            old = ctx.new_page()

            def legacy(route):
                response = route.fetch()
                doc = response.json()
                doc["features"] = [feature for feature in doc.get("features", []) if feature != "finalize-all"]
                doc.get("handoff", {}).pop("finalizable", None)
                route.fulfill(response=response, json=doc)

            old.route("**/api/notes", legacy)
            old.goto(base)
            ok(
                wait_dom(old, "() => document.getElementById('finalizeAllInfo').textContent.includes('restart')", 8)
                and not old.locator("#finalizeAllBtn").is_visible(),
                "旧服务隐藏按钮并说明更新、重启与刷新方式",
            )
            old.close()

            snapshot = page.request.get(base + "/api/notes").json()
            file_page = ctx.new_page()
            file_page.add_init_script(
                "localStorage.setItem("
                + json.dumps("ae." + snapshot["reviewId"] + ".notes")
                + ", "
                + json.dumps(json.dumps(snapshot["notes"]))
                + ");"
            )
            file_page.goto((d / "index.html").as_uri())
            ok(
                wait_dom(
                    file_page, "() => document.getElementById('finalizeAllInfo').textContent.includes('File mode')", 5
                )
                and not file_page.locator("#finalizeAllBtn").is_visible(),
                "文件模式说明需启动本地服务，不改变状态",
            )
            file_page.close()
            page.route("**/api/notes", lambda route: route.abort())
            ok(
                wait_dom(
                    page,
                    "() => document.getElementById('finalizeAllInfo').textContent.includes('requires the local service')",
                    8,
                )
                and not button.is_visible(),
                "断线隐藏定稿入口，说明启动服务与重连方式",
            )
            ok(
                page.request.get(base + "/api/notes").json()["notes"] == snapshot["notes"],
                "旧服务、文件模式与断线均未改变批注",
            )
        finally:
            ctx.close()
            stop(server)


def current_task_controls_checks(browser, tmp: Path):
    """当前任务详情与顶部停止入口保持双语、保存和生命周期行为。"""
    d = tmp / "current_task_controls"
    d.mkdir()
    build(d, locale="en", name="current-task-controls")
    port = free_port()
    server = start_server(d, port)
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        ok(wait_mode(page, "server"), "当前任务：连接本地服务")
        page.keyboard.press("j")
        ok(wait_dom(page, JS_BATCHES_ON, 5), "当前任务：无提交时仍可打开处理记录")
        ok(not page.is_visible("#currentTaskToggle"), "当前任务：无批次时没有无效详情开关")
        page.locator("#batches [data-close]").click()
        add_note(page, "synthetic current-task annotation")
        page.click("#handBtn")
        page.fill("#handMsg", "synthetic current-task message")
        page.click("#doHand")
        ok(wait_until(lambda: "batch 1" in page.inner_text("#handState"), page, 8), "当前任务：第一批提交成功")
        page.keyboard.press("j")
        ok(wait_batches(page, "Batch 1"), "当前任务：处理记录显示最新批次")
        toggle = page.get_by_role("switch", name="Current task details", exact=True)
        exists = toggle.count() == 1
        ok(exists, "当前任务：提供可访问的详情开关")
        if not exists:
            return
        ok(
            not toggle.is_checked() and "synthetic current-task message" not in page.inner_text("#batchList"),
            "当前任务：详情默认收起",
        )
        toggle.check()
        ok(
            "Note: synthetic current-task message" in page.inner_text("#batchList")
            and "Asks for:" in page.inner_text("#batchList"),
            "当前任务：展开显示附言与要求",
        )
        before = json.loads((d / "handoff.json").read_text())
        page.select_option("#localePick", "zh-CN")
        ok(
            page.get_by_role("switch", name="当前任务详情", exact=True).is_checked()
            and "附言：synthetic current-task message" in page.inner_text("#batchList"),
            "当前任务：切到中文保留展开与原始附言",
        )
        ok(json.loads((d / "handoff.json").read_text()) == before, "当前任务：详情浏览与切换语言不改提交数据")
        subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), "claim", str(d)], check=True, capture_output=True)
        ok(wait_batches(page, "处理中") and page.is_checked("#currentTaskToggle"), "当前任务：认领状态轮询保留展开")
        page.uncheck("#currentTaskToggle")
        page.select_option("#localePick", "en")
        ok(
            not page.is_checked("#currentTaskToggle")
            and "synthetic current-task message" not in page.inner_text("#batchList"),
            "当前任务：收起与语言切换保留选择",
        )
        page.check("#currentTaskToggle")
        page.locator("#batches [data-close]").click()
        page.keyboard.press("j")
        ok(page.is_checked("#currentTaskToggle"), "当前任务：关闭再打开处理记录保留展开")
        page.focus("#currentTaskToggle")
        page.keyboard.press("Escape")
        ok(not page.is_visible("#batches"), "当前任务：开关有焦点时 Esc 仍可关闭面板")
        page.keyboard.press("j")
        wait_batches(page, "Batch 1")
        page.locator("#batches [data-close]").click()
        add_note(page, "synthetic second-batch annotation")
        page.click("#handBtn")
        page.fill("#handMsg", "synthetic second-batch message")
        page.click("#doHand")
        ok(wait_until(lambda: "batch 2" in page.inner_text("#handState"), page, 8), "当前任务：创建新批次")
        page.keyboard.press("j")
        ok(
            wait_batches(page, "Batch 2")
            and not page.is_checked("#currentTaskToggle")
            and "synthetic second-batch message" not in page.inner_text("#batchList")
            and "synthetic current-task message" in page.inner_text("#batchList"),
            "当前任务：新的一批默认收起，旧批次详情仍可查看",
        )
        page.check("#currentTaskToggle")
        artifacts = os.environ.get("AE_BATCH_CONTROLS_ARTIFACTS")
        if artifacts:
            output = Path(artifacts)
            output.mkdir(parents=True, exist_ok=True)
            page.locator("#toast").wait_for(state="hidden")
            page.screenshot(path=str(output / "batch-controls.en.png"))
            page.select_option("#localePick", "zh-CN")
            page.screenshot(path=str(output / "batch-controls.zh.png"))
            page.select_option("#localePick", "en")

        ok(
            page.locator("#batches").get_by_role("button", name="Stop review", exact=True).count() == 0,
            "停止审阅：处理记录不再有停止入口",
        )
        page.locator("#batches [data-close]").click()
        for locale, stop_label in (("en", "Stop review"), ("zh-CN", "停止审阅")):
            page.select_option("#localePick", locale)
            ok(
                page.locator("header").get_by_role("button", name=stop_label, exact=True).is_visible(),
                f"停止审阅：{locale} 顶部直接提供入口",
            )
            for width in (420, 720, 1120, 1280):
                page.set_viewport_size({"width": width, "height": 1000})
                ok(
                    page.evaluate("""() => ['stopReviewBtn','handBtn','focusBtn','analysisMode'].every(id => {
                    const button = document.getElementById(id);
                    const r = button.getBoundingClientRect();
                    const hit = document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                    return r.left>=0 && r.right<=innerWidth && hit?.closest('button')===button;
                })"""),
                    f"停止审阅：{locale} {width}px 时停止、提交、全屏和分析入口都可点击",
                )
            page.set_viewport_size({"width": 1440, "height": 1000})
        page.select_option("#localePick", "en")

        requests = []
        page.on("request", lambda req: requests.append((req.method, req.url)))

        def stop_requests():
            return [r for r in requests if r[0] == "POST" and r[1].endswith("/api/server/stop")]

        button = page.locator("header #stopReviewBtn")

        def stop_info_contains(tab, text, seconds=5):
            return wait_dom(
                tab,
                "text => document.getElementById('stopInfo').textContent.includes(text)",
                seconds,
                arg=text,
                condition=f"停止说明包含 {text!r}",
            )

        def stop_state(tab, text, seconds=5):
            return wait_dom(
                tab,
                "text => document.getElementById('stopState').textContent===text",
                seconds,
                arg=text,
                condition=f"停止状态为 {text!r}",
            )

        page.once("dialog", lambda dialog: dialog.dismiss())
        button.click()
        ok(
            server.poll() is None and not stop_requests() and not page.is_visible("#stopPanel"),
            "停止审阅：取消确认保持原状态",
        )

        def legacy_service(route):
            response = route.fetch()
            body = response.json()
            body["features"] = [f for f in body.get("features", []) if f != "stop-review-status"]
            route.fulfill(response=response, json=body)

        page.route("**/api/notes", legacy_service)
        ok(stop_state(page, "Update the local service", 8), "停止审阅：旧服务显示升级指引")
        button.click()
        ok(
            stop_info_contains(page, "Run the new serve.py") and not stop_requests() and server.poll() is None,
            "停止审阅：旧服务不发送停止请求",
        )
        page.unroute("**/api/notes", legacy_service)
        ok(wait_dom(page, "() => document.getElementById('stopPanel').hidden", 8), "停止审阅：恢复新服务能力")

        def wrong_review(route):
            response = route.fetch()
            body = response.json()
            body["reviewId"] = "0123456789abcdef"
            route.fulfill(response=response, json=body)

        page.route("**/api/notes", wrong_review)
        ok(wait_mode(page, "mismatch"), "停止审阅：检测服务审阅不匹配")
        button.click()
        ok(
            stop_info_contains(page, "does not match this review") and not stop_requests() and server.poll() is None,
            "停止审阅：不停止不匹配的服务",
        )
        page.unroute("**/api/notes", wrong_review)
        ok(wait_mode(page, "server"), "停止审阅：恢复本审阅连接")

        pending_saves = []

        def reject_save(route):
            if route.request.method == "POST":
                pending_saves.append(route)
            else:
                route.continue_()

        page.route("**/api/notes", reject_save)
        add_note(page, "synthetic saved before stop")
        ok(
            wait_until(lambda: "held for sending" in page.inner_text("#mode"), page, 5),
            "停止审阅：等待响应的改动仍在待补传队列",
        )

        def stop_after_failed_save(status):
            page.once("dialog", lambda dialog: dialog.accept())
            button.click()
            if not wait_until(lambda: bool(pending_saves), page, 5, condition=f"等待补传响应（{status}）"):
                return False
            waiting = button.is_disabled() and not stop_requests()
            pending_saves.pop(0).fulfill(
                status=status,
                json={"app": "annotation-everything", "code": "bad-note", "error": "synthetic save failure"},
            )
            return (
                waiting
                and stop_info_contains(page, "Some changes have not been saved")
                and button.is_enabled()
                and not stop_requests()
                and server.poll() is None
            )

        ok(stop_after_failed_save(503), "停止审阅：补传 5xx 失败时保持服务运行")
        ok(stop_after_failed_save(400), "停止审阅：明确拒绝保存时也保持服务运行")
        page.unroute("**/api/notes", reject_save)
        add_note(page, "synthetic saved before stop")
        other_tab = ctx.new_page()
        other_tab.goto(f"http://127.0.0.1:{port}/")
        ok(wait_mode(other_tab, "server"), "停止审阅：同一审阅的第二个标签页已连接")
        held_saves = []

        def hold_other_save(route):
            if route.request.method == "POST":
                held_saves.append(route)
            else:
                route.continue_()

        other_tab.route("**/api/notes", hold_other_save)
        add_note(other_tab, "synthetic rejected in another tab")
        ok(wait_until(lambda: bool(held_saves), other_tab, 5), "停止审阅：另一标签页补传正在等待响应")
        page.bring_to_front()
        page.once("dialog", lambda dialog: dialog.accept())
        button.click()
        ok(
            stop_state(page, "Saving pending changes…") and button.is_disabled() and not stop_requests(),
            "停止审阅：等待另一标签页的补传完成",
        )
        held_saves[0].fulfill(
            status=400,
            json={"app": "annotation-everything", "code": "bad-note", "error": "synthetic rejection in another tab"},
        )
        cross_tab_blocked = (
            stop_info_contains(page, "Some changes have not been saved")
            and server.poll() is None
            and not stop_requests()
        )
        ok(cross_tab_blocked, "停止审阅：另一标签页保存被拒时保持服务运行")
        other_tab.unroute("**/api/notes", hold_other_save)
        if not cross_tab_blocked:
            return
        held_reads = []
        read_count = 0

        def hold_final_read(route):
            nonlocal read_count
            if route.request.method == "GET":
                read_count += 1
                if read_count == 3:  # 初次身份读取、补传后同步、最终身份读取
                    held_reads.append((route, route.fetch()))
                    return
            route.continue_()

        page.route("**/api/notes", hold_final_read)
        held_saves.clear()
        other_tab.route("**/api/notes", hold_other_save)
        page.once("dialog", lambda dialog: dialog.accept())
        button.click()
        if not wait_until(lambda: bool(held_reads), page, 5, condition="最终身份预检正在等待响应"):
            ok(False, "停止审阅：最终身份预检正在等待响应")
            return
        other_tab.bring_to_front()
        add_note(other_tab, "synthetic rejection during final service check")
        if not wait_until(lambda: bool(held_saves), other_tab, 5, condition="最终预检期间另一标签页正在补传"):
            ok(False, "停止审阅：最终预检期间另一标签页正在补传")
            return
        held_saves[0].fulfill(
            status=400,
            json={
                "app": "annotation-everything",
                "code": "bad-note",
                "error": "synthetic rejection during final service check",
            },
        )
        ok(
            wait_toast(other_tab, "synthetic rejection during final service check", seconds=5),
            "停止审阅：最终预检期间另一标签页保存被拒",
        )
        page.bring_to_front()
        held_reads[0][0].fulfill(response=held_reads[0][1])
        final_read_blocked = (
            stop_info_contains(page, "Some changes have not been saved")
            and server.poll() is None
            and not stop_requests()
        )
        ok(final_read_blocked, "停止审阅：最终预检期间保存被拒时保持服务运行")
        page.unroute("**/api/notes", hold_final_read)
        other_tab.unroute("**/api/notes", hold_other_save)
        if not final_read_blocked:
            return

        saved_before_stop = []
        page.on(
            "request",
            lambda req: (
                saved_before_stop.append(any(n["text"] == "synthetic saved before stop" for n in disk_notes(d)))
                if req.method == "POST" and req.url.endswith("/api/server/stop")
                else None
            ),
        )
        confirmations = []
        page.once("dialog", lambda dialog: (confirmations.append(dialog.message), dialog.accept()))
        with fsutil.flocked(d / ".notes.lock", exclusive=True):
            # Hold a real review write boundary so the stop remains observable during reload and disconnection.
            button.click()
            if not stop_state(page, "Stopping review"):
                ok(False, "停止审阅：页面观察到服务确认的停止中状态")
                return
            ok(
                button.is_disabled() and len(stop_requests()) == 1 and server.poll() is None,
                "停止审阅：协调期间阻止重复停止，服务仍在运行",
            )
            page.select_option("#localePick", "zh-CN")
            ok(stop_state(page, "停止中"), "停止审阅：切换中文保留停止中状态")
            page.select_option("#localePick", "en")
            other_tab.bring_to_front()
            other_tab.reload()
            ok(stop_state(other_tab, "Stopping review"), "停止审阅：第二个标签页刷新后仍显示停止中")
            other_tab.route("**/api/notes", lambda route: route.abort())
            ok(
                wait_mode(other_tab, "offline", 6)
                and stop_state(other_tab, "Stopping review")
                and stop_info_contains(other_tab, "cannot verify the latest stop result"),
                "停止审阅：断线保留最后确认的状态，并提供终端查询命令",
            )
            other_tab.unroute("**/api/notes")

        page.bring_to_front()
        if not stop_state(page, "Review not fully stopped", 12):
            ok(False, "停止审阅：有已领取批次时报告部分失败")
            return
        ok(
            button.is_enabled()
            and button.inner_text() == "Retry stop"
            and server.poll() is None
            and page.get_by_text("This host cannot confirm cancellation for one review", exact=False).is_visible(),
            "停止审阅：在线展示 Agent 组件能力缺口与重试入口",
        )
        ok(
            len(confirmations) == 1
            and "active agent work" in confirmations[0]
            and "receiver binding" in confirmations[0]
            and "Pending changes" in confirmations[0]
            and "serve.py" in confirmations[0],
            "停止审阅：英文确认说明活动工作、保存、保留和恢复范围",
        )
        stop_status = [sys.executable, str(SCRIPTS / "serve.py"), "stop", str(d), "--status"]
        partial = json.loads(subprocess.run(stop_status, check=True, capture_output=True, text=True).stdout)
        ok(
            partial["state"] == "incomplete" and partial["components"]["agent"]["state"] == "incomplete",
            "停止审阅：页面与持久状态一致",
        )
        other_tab.bring_to_front()
        ok(stop_state(other_tab, "Review not fully stopped"), "停止审阅：其他标签页同步部分失败")
        page.bring_to_front()
        subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "done", str(d), "--seq", "1"], check=True, capture_output=True
        )
        page.select_option("#localePick", "zh-CN")
        ok(
            stop_state(page, "未完全停止") and button.inner_text() == "重试停止",
            "停止审阅：切换中文保留失败结果和重试入口",
        )
        late_annotation = "合成批注：部分停止期间保留"
        add_note(page, late_annotation)
        ok(all(note["text"] != late_annotation for note in disk_notes(d)), "未完全停止时保留新的待补传批注")
        # Simulate the coordinator exiting while its persisted save stage was still in progress.
        state_path = d / ".annotation-stop.json"
        interrupted = json.loads(state_path.read_text())
        interrupted.update(state="stopping", revision=interrupted["revision"] + 1)
        interrupted.pop("incompleteReasons", None)
        interrupted["components"]["save"] = {"state": "stopping"}
        interrupted["components"]["agent"] = {"state": "pending"}
        fixture_state = d / ".fixture-stop-state.json"
        fixture_state.write_text(json.dumps(interrupted))
        fixture_state.chmod(0o600)
        fixture_state.replace(state_path)
        ok(stop_info_contains(page, "上次停止已中断", 8) and button.is_enabled(), "孤立停止状态可从顶部重试")
        page.locator("#overviewBtn").click()
        page.locator('[data-review-id="%s"]' % partial["reviewId"]).click()
        ok(
            page.locator("#overviewStop").is_enabled() and page.locator("#overviewStopAll").is_enabled(),
            "孤立停止状态可从总览单项或批量重试",
        )
        page.locator("#overviewBack").click()
        page.once("dialog", lambda dialog: (confirmations.append(dialog.message), dialog.accept()))
        status_before = json.loads(
            subprocess.run(
                [sys.executable, str(SCRIPTS / "serve.py"), "status", str(d)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
        history_before = json.loads((d / "handoff.json").read_text())
        button.click()
        ok(wait_until(lambda: server.poll() is not None, page, 12), "停止审阅：重试后真实服务进程正常退出")
        final = json.loads(subprocess.run(stop_status, check=True, capture_output=True, text=True).stdout)
        ok(
            final["state"] == "stopped" and final["stopId"] == partial["stopId"] and final["attempts"] == 2,
            "停止审阅：重试沿用操作标识，服务退出后才确认停止",
        )
        ok(
            server.returncode == 0 and not (d / ".annotation-server.json").exists(),
            "停止审阅：正常退出并清理服务运行状态",
        )
        ok(
            saved_before_stop == [True, True] and len(stop_requests()) == 2,
            "停止审阅：两次请求发出前最初的批注均已落盘",
        )
        ok(any(note["text"] == late_annotation for note in disk_notes(d)), "停止重试补传中断期间保留的批注")
        ok(
            len(confirmations) == 2 and "浏览器标签页" in confirmations[1] and "共享 Agent 会话" in confirmations[1],
            "停止审阅：中文确认说明保留标签页与共享 Agent 会话",
        )
        other_tab.bring_to_front()
        ok(
            wait_mode(other_tab, "offline") and stop_state(other_tab, "Review stopped"),
            "停止审阅：同一审阅其他标签页收到确认的终态",
        )
        page.bring_to_front()
        ok(
            wait_mode(page, "offline") and stop_state(page, "已停止") and "serve.py" in page.inner_text("#stopCommand"),
            "停止审阅：顶部显示已确认的终态并给出重新启动命令",
        )
        status_after = subprocess.run(
            [sys.executable, str(SCRIPTS / "serve.py"), "status", str(d)], capture_output=True, text=True
        )
        ok(
            status_after.returncode == 3
            and isinstance(status_before["owned_port"], int)
            and json.loads(status_after.stdout)["owned_port"] == status_before["owned_port"],
            "停止审阅：专属端口仍保留",
        )
        stop(server)
        server = start_server(d, port)
        page.reload()
        ok(
            wait_mode(page, "server")
            and button.is_enabled()
            and not page.is_visible("#stopPanel")
            and "synthetic saved before stop" in page.inner_text("#nlist")
            and json.loads((d / "handoff.json").read_text()) == history_before,
            "停止审阅：显式重新启动后恢复入口，保留批注与提交记录",
        )
    finally:
        ctx.close()
        stop(server)


def installed_delivery_checks(browser, tmp: Path):
    """#36：从唯一的临时安装副本完成三种语言组合的真实审阅流程。

    AE_DELIVERY_ARTIFACTS 可保留合成演示的命令、源文件、导出与截图。
    这是确定性的产品流程演示，不冒充实际模型的发现率或改稿质量评测。
    """
    installed = tmp / "installed-skills" / "annotation-everything"
    env = {**os.environ, "CLAUDE_SKILLS_DIR": str(installed.parent)}
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install", "--locale", "en"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    artifacts = Path(os.environ["AE_DELIVERY_ARTIFACTS"]) if os.environ.get("AE_DELIVERY_ARTIFACTS") else None
    evidence = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "browser": browser.version,
        "scenarios": [],
    }
    for label, ui, material in (("english", "en", "en"), ("chinese", "zh-CN", "zh-CN"), ("mixed", "en", "zh-CN")):
        case = tmp / ("installed-" + label)
        case.mkdir()
        source_report = FIXTURE / ("report.en.html" if material == "en" else "report.html")
        source_script = FIXTURE / ("script.en.md" if material == "en" else "script.md")
        report, script = case / "report.html", case / "script.md"
        shutil.copyfile(source_report, report)
        shutil.copyfile(source_script, script)
        review = case / "sample-review"
        transcript = []
        start_result = len(RESULTS)
        output = artifacts / label if artifacts else None
        if output:
            output.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(report, output / "report.before.html")
            shutil.copyfile(script, output / "script.before.md")

        def cli(tool, *args):
            result = subprocess.run(
                [sys.executable, str(scripts / tool), *map(str, args)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            transcript.append(
                {
                    "tool": tool,
                    "args": list(map(str, args)),
                    "exit": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            if result.returncode:
                raise RuntimeError(f"installed {tool} failed: {result.stderr or result.stdout}")
            return result.stdout

        def check(condition, text):
            ok(condition, f"安装副本 {label}：{text}")

        cli(
            "build_viewer.py",
            "--report",
            report,
            "--script",
            script,
            "--out",
            review,
            "--locale",
            ui,
            "--name",
            "Sample Coffee",
            "--no-scan-skills",
        )
        rid = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
        port = free_port()
        server = start_server(review, port, scripts=scripts)
        ctx = browser.new_context(locale=ui, viewport={"width": 1440, "height": 1000})
        try:
            page = ctx.new_page()
            page.goto(f"http://127.0.0.1:{port}/")
            page.wait_for_function("() => document.getElementById('mode').classList.contains('server')")
            check(page.get_attribute("html", "lang") == ui, "页面语言来自生成参数")
            if ui == "en":
                check(page.inner_text("#notesBtn").startswith("Annotations"), "英文批注入口没有遗漏翻译")
                page.click("#notesBtn")
                page.click("#openImp")
                check(
                    page.inner_text("#imp h2") == "Import annotations" and page.inner_text("#doImp") == "Import",
                    "导入弹窗与操作按钮使用英文",
                )
                page.fill("#impText", "Unsubmitted import draft: 原文 <tag> {count}")
                page.locator("#imp [data-close]").click()
                page.locator("#allnotes [data-close]").click()
                page.select_option("#localePick", "zh-CN")
                page.select_option("#localePick", "en")
                page.click("#notesBtn")
                page.click("#openImp")
                check(
                    page.input_value("#impText") == "Unsubmitted import draft: 原文 <tag> {count}",
                    "弹窗内切换语言保留导入草稿",
                )
                page.locator("#imp [data-close]").click()
                page.locator("#allnotes [data-close]").click()
            go_page(page, 3)
            annotation = (
                "Change +12% to YoY +12% in the report; make the same wording change in the speaker notes."
                if material == "en"
                else "报告的 +12% 改成「同比 +12%」，讲稿同步补上「同比」。"
            )
            page.select_option("#ntarget", "报告和讲稿")
            add_note(page, annotation, pin=(0.55, 0.35))
            check(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "浏览器批注自动落盘")
            received_notes = json.loads(cli("notes.py", "show", review, "--json"))["notes"]
            note_id = received_notes[0]["id"]
            check(
                received_notes[0]["text"] == annotation and received_notes[0]["target"] == "报告和讲稿",
                "原文与 v1 对象值经安装后的 CLI 保持不变",
            )
            if label == "english":
                page.locator('#nlist [data-act="edit"]').first.click()
                page.fill("#etext", "X" * 20001)
                page.locator('#nlist [data-act="save"]').first.click()
                check(
                    wait_until(lambda: "maximum 20000 characters" in page.inner_text("#toast"), page, 5)
                    and "Changes remain in the browser" not in page.inner_text("#toast")
                    and "text is too long" in page.inner_text("#toast"),
                    "字段拒绝提示具体字段与上限，不虚称改动已保留",
                )
                error_detail = '<img src=x onerror="window.__errorExecuted=true"> synthetic refusal'
                route_path = "**/api/notes/" + note_id

                def reject_with_detail(route):
                    route.fulfill(
                        status=400,
                        content_type="application/json",
                        body=json.dumps({"app": "annotation-everything", "code": "bad-note", "error": error_detail}),
                    )

                page.route(route_path, reject_with_detail)
                try:
                    page.locator('#nlist [data-act="edit"]').first.click()
                    page.fill("#etext", "synthetic rejected edit")
                    page.locator('#nlist [data-act="save"]').first.click()
                    check(
                        wait_until(lambda: error_detail in page.inner_text("#toast"), page, 5)
                        and page.locator("#toast img").count() == 0
                        and not page.evaluate("Boolean(window.__errorExecuted)"),
                        "未知业务拒绝保留具体原因，HTML 仅作文本展示",
                    )
                finally:
                    page.unroute(route_path, reject_with_detail)
            if output:
                page.locator("#toast").wait_for(state="hidden")
                page.set_viewport_size({"width": 1600, "height": 1100})
                page.locator("#nlist").scroll_into_view_if_needed()
                page.screenshot(path=str(output / "viewer.png"))
                page.keyboard.press("n")
                page.screenshot(path=str(output / "notes-export.png"))
                page.keyboard.press("Escape")
                page.set_viewport_size({"width": 1440, "height": 1000})

            # wait 必须在提交前启动，证明浏览器能唤醒安装副本中的接收命令。
            waiter = subprocess.Popen(
                [sys.executable, str(scripts / "notes.py"), "wait", str(review), "--timeout", "20", "--locale", ui],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            CLEANUP.add(waiter)
            page.click("#handBtn")
            page.check('input[name="htarget"][value="review"]')
            page.uncheck("#hSub")
            page.check("#hFullCheck")
            message = (
                "Apply my annotations. Stop after the initial edit. Do not use subagents."
                if ui == "en"
                else "按批注改稿，初改完成后停在待复核，不派发子代理。"
            )
            page.fill("#handMsg", message)
            page.click("#doHand")
            out, err = waiter.communicate(timeout=25)
            CLEANUP.discard(waiter)
            transcript.append({"tool": "notes.py wait", "exit": waiter.returncode, "stdout": out, "stderr": err})
            check(waiter.returncode == 0 and annotation in out, "实际提交唤醒等待命令并交付原始批注")
            batch = json.loads((review / "handoff.json").read_text(encoding="utf-8"))["items"][-1]
            check(
                (batch["status"], batch["target"], batch["allowSubagents"], batch["fullCheck"], batch["userMessage"])
                == ("claimed", "review", False, True, message),
                "接受的批次保留停止条件、主代理权限、全量勾稽和原始附言",
            )
            if ui == "en":
                check(
                    "Stop at “drafted, waiting for review” and wait for the user" in out
                    and "evidence" in out
                    and "uncertain or you did not check" in out,
                    "英文交接保留停止条件、证据与不确定性要求",
                )

            report_text = report.read_text(encoding="utf-8")
            script_text = script.read_text(encoding="utf-8")
            report_text = report_text.replace(
                '<p class="kpi">+12%</p>',
                '<p class="kpi">YoY +12%</p>' if material == "en" else '<p class="kpi">同比 +12%</p>',
            )
            if material == "en":
                script_text = script_text.replace("Revenue grew 12% year on year", "Revenue grew 12% YoY")
            else:
                script_text = script_text.replace("收入增长 12%", "收入同比增长 12%")
            report.write_text(report_text, encoding="utf-8")
            script.write_text(script_text, encoding="utf-8")
            cli("build_viewer.py", "--rebuild", review)
            # 改动必须能从产品的差异与状态接口读回，不能只检查测试直接写过的文件。
            diff = cli("notes.py", "diff", review, "--batch", "1", "--to", "current", "--locale", ui)
            check(("YoY +12%" if material == "en" else "同比 +12%") in diff, "源报告修改出现在按页差异中")
            check(
                ("Revenue grew 12% YoY" if material == "en" else "收入同比增长 12%") in diff,
                "配套讲稿同步修改出现在按页差异中",
            )
            resolution = (
                "Updated both sources without changing figures." if ui == "en" else "报告与讲稿同步，未改数字。"
            )
            cli("notes.py", "resolve", review, note_id, "--seq", "1", "--note", resolution, "--locale", ui)
            summary = (
                "Checked all six synthetic report pages and their notes. Changed the page 3 wording only; no figures changed."
                if ui == "en"
                else "核对合成报告和讲稿全部 6 页，仅改第 3 页表述，未改数字。"
            )
            cli("notes.py", "done", review, "--seq", "1", "--summary", summary, "--locale", ui)
            batches = json.loads(cli("notes.py", "batches", review, "--json"))["history"]
            check(batches[-1]["status"] == "drafted", "初改收尾停在待复核，没有自行定稿")
            page.reload()
            go_page(page, 3)
            check(
                ("YoY +12%" if material == "en" else "同比 +12%") in page.locator(".kpi").inner_text(),
                "重建后浏览器看到源报告修改",
            )
            check(
                ("Revenue grew 12% YoY" if material == "en" else "收入同比增长 12%") in page.inner_text("#pageScript"),
                "重建后浏览器看到讲稿修改",
            )

            # 由浏览器中的用户动作授权复核；再次接收、逐条通过、收尾。
            page.click("#handBtn")
            page.click('#handDrafts [data-hreview="1"]')
            page.click("#doHand")
            review_out = cli("notes.py", "wait", review, "--stage", "review", "--timeout", "5", "--locale", ui)
            check(annotation in review_out, "显式请求复核后 CLI 收到同一批批注")
            cli("notes.py", "review", review, note_id, "--seq", "1", "--ok", "--locale", ui)
            cli("notes.py", "done", review, "--seq", "1", "--summary", summary, "--locale", ui)
            final = json.loads(cli("notes.py", "show", review, "--all", "--json"))["notes"][0]
            final_batch = json.loads(cli("notes.py", "batches", review, "--json"))["history"][-1]
            check(
                final["status"] == "resolved"
                and final["id"] == note_id
                and final_batch["status"] == "done"
                and final_batch["resolvedCount"] == 1,
                "批注身份、复核结论和处理计数一致",
            )
            check(
                json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"] == rid,
                "生成、提交、重建、复核保留审阅身份",
            )
            if output:
                for name in ("report.html", "script.md"):
                    shutil.copyfile(case / name, output / name)
                for name in ("notes.json", "handoff.json"):
                    shutil.copyfile(review / name, output / name)
                (output / "commands.json").write_text(
                    json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        finally:
            ctx.close()
            stop(server)

        # 直接打开同一单文件：界面语言与材料原文保留；下载后通过 CLI 导回。
        ctx = browser.new_context(locale=ui, viewport={"width": 1000, "height": 800})
        try:
            page = ctx.new_page()
            page.goto((review / "index.html").as_uri())
            check(
                "file" in page.inner_text("#mode").lower()
                if ui == "en"
                else "本地文件模式" in page.inner_text("#mode"),
                "无服务时明确显示本地文件模式",
            )
            go_page(page, 4)
            offline_text = "Offline annotation: 原文 <tag> {count}" if ui == "en" else "离线批注：原文 <tag> {count}"
            add_note(page, offline_text)
            page.reload()
            go_page(page, 4)
            check(offline_text in page.inner_text("#nlist"), "文件模式刷新后保留未翻译的批注")
            page.keyboard.press("n")
            page.select_option("#expLang", ui)
            for selector, extension in (("#dlAll", "md"), ("#dlJson", "json")):
                with page.expect_download() as event:
                    page.click(selector)
                export = case / ("offline." + extension)
                event.value.save_as(export)
                if extension == "md":
                    check(
                        export.read_text(encoding="utf-8").startswith(
                            f"<!-- annotation-everything export v1 lang={ui} -->"
                        ),
                        "文件模式下载带语言标记的 Markdown",
                    )
                    cli("notes.py", "import", review, export, "--locale", "zh-CN" if ui == "en" else "en")
                else:
                    check(json.loads(export.read_text(encoding="utf-8"))["reviewId"] == rid, "JSON 下载保留审阅身份")
                if output:
                    shutil.copyfile(export, output / export.name)
            imported = json.loads(cli("notes.py", "show", review, "--all", "--json"))["notes"]
            check(any(note["text"] == offline_text for note in imported), "文件模式批注可跨语言导入原审阅")
            if ui == "en":
                page.click("#openImp")
                page.fill(
                    "#impText",
                    json.dumps(
                        {
                            "reviewId": "0123456789abcdef",
                            "name": '<img src=x onerror="window.__deliveryXss=1">',
                            "notes": [{"page": 1, "text": "Do not import this review"}],
                        }
                    ),
                )
                dialogs = []

                def reject_wrong_review(dialog):
                    dialogs.append(dialog.message)
                    dialog.dismiss()

                page.on("dialog", reject_wrong_review)
                page.click("#doImp")
                page.remove_listener("dialog", reject_wrong_review)
                check(len(dialogs) == 1 and "another review" in dialogs[0], "导入身份冲突的确认提示使用当前语言")
                check(
                    page.evaluate("window.__deliveryXss") is None
                    and "Do not import this review" not in page.inner_text("#nlist"),
                    "取消跨审阅导入保留数据隔离，名称中的恶意属性不执行",
                )
            offline_batches = json.loads(cli("notes.py", "batches", review, "--json"))["history"]
            check(len(offline_batches) == 1 and offline_batches[0]["status"] == "done", "文件模式未凭空制造服务端提交")
        finally:
            ctx.close()
        evidence["scenarios"].append({"name": label, "ui": ui, "material": material, "checks": RESULTS[start_result:]})
        if output:
            (output / "commands.json").write_text(
                json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    if artifacts:
        (artifacts / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


def server_import_export_fixture(tmp: Path) -> str:
    """server-mode 场景声明的准备步骤：用真实 CLI 从独立合成审阅导出导入用 Markdown。

    导入检查需要一份带已处理状态的中文导出；经 build_viewer 构建、notes_store 落盘、
    notes.py resolve 标已处理、notes.py export --all 导出，全程产品真实路径，
    不用测试捷径造格式。
    """
    source_notes = [
        {
            "id": "e2eimp000000001",
            "page": 3,
            "title": "结论与收入",
            "target": "报告",
            "text": "file 模式批注",
            "quote": "",
            "quoteFrom": "",
            "pin": {"x": 50, "y": 50},
            "status": "open",
            "at": "2026-10-27T10:00:00Z",
        },
        {
            "id": "e2eimp000000002",
            "page": 4,
            "title": "收入结构",
            "target": "报告",
            "text": "旧版批注甲",
            "quote": "",
            "quoteFrom": "",
            "pin": {"x": 20, "y": 30},
            "status": "open",
            "at": "2026-10-27T10:01:00Z",
        },
    ]
    source = tmp / "server_import_source"
    build(source)
    write_disk_notes(source, source_notes)
    resolved = notes_cli("resolve", str(source), source_notes[0]["id"], "--note", "已处理", "--by", "claude")
    if resolved.returncode != 0:
        raise RuntimeError("导入用 Markdown 的准备失败：" + (resolved.stderr or resolved.stdout))
    exported = notes_cli("export", str(source), "--all")
    if exported.returncode != 0:
        raise RuntimeError("导入用 Markdown 的准备失败：" + (exported.stderr or exported.stdout))
    return exported.stdout


def file_mode_checks(browser, tmp: Path):
    """场景 file-mode：file:// 退回模式（详见 e2e_scenarios 注册表）。"""
    fdir = tmp / "file_mode"
    build(fdir)
    ctx = browser.new_context()
    page = ctx.new_page()
    url = (fdir / "index.html").as_uri()
    page.goto(url)
    ok("本地文件模式" in page.inner_text("#mode"), "file:// 打开显示「本地文件模式」")
    go_page(page, 3)
    add_note(page, "file 模式批注", pin=(0.5, 0.5))
    page.reload()  # 文件模式初始化同步渲染，返回时列表与提示条已就绪
    ok("file 模式批注" in page.inner_text("#nlist"), "file:// 刷新后批注仍在（localStorage）")
    ok("上次批注到第 3 页" in page.inner_text("#resume"), "file:// 打开时提示上次批注到哪一页")
    page2 = ctx.new_page()
    page2.goto(url)
    go_page(page2, 4)
    add_note(page2, "第二个标签页的批注")
    go_page(page, 5)
    add_note(page, "第一个标签页又加一条")
    texts = [n["text"] for n in page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")]
    ok(
        {"file 模式批注", "第二个标签页的批注", "第一个标签页又加一条"} <= set(texts),
        "两个 file:// 标签页各自添加，批注都在",
    )
    page2.close()
    page.evaluate(f"() => {STAGE}.insertAdjacentHTML('beforeend', '<img src=\"x:y\" onerror=\"window.__p_file=1\">')")
    # 保留的固定观察窗口（0.5s）：给无效 src 的 img 错误事件留出发火机会，
    # 证明 CSP 拦截的是「内联处理器不执行」这一负面行为（原因与预算见 docs/verify/browser-waits.md）
    page.wait_for_timeout(500)
    ok(page.evaluate("window.__p_file") is None, "file:// 模式下 CSP 拦住注入的内联事件")
    legacy = [
        {
            "id": "old1",
            "page": 4,
            "title": "收入结构",
            "target": "报告",
            "text": "旧版批注甲",
            "quote": "",
            "quoteFrom": "",
            "pin": {"x": 20, "y": 30},
            "at": "2026-10-27T01:00:00Z",
        },
        {
            "id": "old2",
            "page": 5,
            "title": "成本",
            "target": "讲稿",
            "text": "旧版批注乙",
            "quote": "",
            "quoteFrom": "",
            "pin": None,
            "at": "2026-10-27T01:01:00Z",
        },
    ]
    page.evaluate("v => localStorage.setItem('v7viewer.notes.viewer_r2', JSON.stringify(v))", legacy)
    page.reload()
    ok(
        page.is_visible("#legacyBtn") and "2" in page.inner_text("#legacyBtn"),
        "发现旧版对照页的 2 条批注，显示导入按钮",
    )
    page.click("#legacyBtn")
    page.click("[data-found='0']")
    imported = wait_until(
        lambda: page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes')).length") == 5,
        page,
        5,
        condition="旧批注导入本地存储",
    )
    n = page.evaluate("JSON.parse(localStorage.getItem('ae.' + RID + '.notes')).length")
    ok(imported and n == 5, f"旧批注导入后共 5 条（实际 {n}）")
    ok(not page.is_visible("#legacyBtn"), "导入后不再提示旧批注")
    page.keyboard.press("Escape")
    go_page(page, 3)
    page.evaluate("document.querySelector('[data-note] [data-act=\"resolve\"]')?.click()")  # 同步改写列表
    page.click("#handBtn")
    ok(
        wait_toast(page, "本地文件模式连不到 Agent", condition="文件模式提交的退回提示出现"),
        "file:// 模式点「交给 Agent」退回为复制全部并提示",
    )
    md = page.evaluate("exportText()")
    ok("【已处理】file 模式批注" in md and "## 第 4 页" in md, "导出 Markdown 含页码与已处理标记")
    ctx.close()


def css_fidelity_checks(browser, tmp: Path):
    """场景 css-fidelity：报告样式保真（详见 e2e_scenarios 注册表）。"""
    css_dir = tmp / "css_src"
    css_dir.mkdir()
    (css_dir / "r.html").write_text(
        "<!doctype html><title>样式</title><style>html{font-size:62.5%} :root{--brand:rgb(255, 0, 0)}"
        " body{font-size:30px;display:flex;flex-direction:column;align-items:center;gap:40px;padding:40px;min-height:100vh}"
        " h2{color:var(--brand)} .acc{color:var(--accent, rgb(0, 128, 0))} .rem{font-size:2.4rem}"
        " .page{width:1280px;height:720px;box-sizing:border-box}</style>"
        '<section class="page" data-page="1" data-key="a"><h2>标题</h2><p class="acc">正文</p><p class="rem">rem</p></section>',
        encoding="utf-8",
    )
    build(tmp / "css_review", css_dir / "r.html", None)
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto((tmp / "css_review" / "index.html").as_uri())
    got = page.evaluate(f"""() => {{ const st = {STAGE}, r = st.getRootNode();
            const sec = r.querySelector('section.page'), a = sec.getBoundingClientRect(), b = st.getBoundingClientRect();
            return [getComputedStyle(r.querySelector('h2')).color, getComputedStyle(r.querySelector('.acc')).color,
                    getComputedStyle(r.querySelector('.acc')).fontSize, getComputedStyle(r.querySelector('.rem')).fontSize,
                    Math.round(a.left - b.left), Math.round(a.top - b.top)]; }}""")
    ok(got[0] == "rgb(255, 0, 0)", f"报告 :root 变量在 Shadow DOM 里生效（{got[0]}）")
    ok(got[1] == "rgb(0, 128, 0)", f"外壳的同名 CSS 变量不渗入报告（{got[1]}）")
    ok(got[2] == "30px", f"报告 body 样式（字号）生效（{got[2]}）")
    ok(got[3] == "24px", f"rem 按报告的根字号计算（{got[3]}）")
    ok(got[4] == 0 and got[5] == 0, f"body 的 flex / padding 写法不把幻灯片挤偏（偏移 {got[4]},{got[5]}）")
    ctx.close()


def pptx_review_checks(browser, tmp: Path):
    """场景 pptx-review：PPTX 直接审阅（详见 e2e_scenarios 注册表）。

    只用现场合成的 deck（仓库不放真实材料）；渲染走伪造 soffice/pdftoppm 脚本产出的
    受控合成 PDF/PNG——真实 LibreOffice/Poppler 的集成验证按父规格 Testing Decision 6
    留待 PR review 与 #153。
    """
    import xml.etree.ElementTree as ET

    sys.path.insert(0, str(ROOT / "fixtures" / "pptx"))
    import make_pptx as mp
    from fake_tools import blank_pdf, solid_png

    # 受控渲染工具：合成 PDF 与 16:9 PNG 由场景现场生成，工具脚本按参数约定产出
    tools = tmp / "pptx_tools"
    tools.mkdir()
    page_count = 30
    pdf = tmp / "synthetic.pptx-render.pdf"
    pdf_bytes = blank_pdf([(960, 540)] * page_count)
    pdf.write_bytes(pdf_bytes)
    png = tmp / "synthetic.png"
    png.write_bytes(solid_png(2000, 1125))
    soffice_body = """\
import os, sys
from pathlib import Path
args = sys.argv[1:]
out, src = Path(args[5]), Path(args[6])
(out / (src.stem + ".pdf")).write_bytes(Path(os.environ["AE_FAKE_PDF"]).read_bytes())
"""
    raster_body = """\
import os, sys
from pathlib import Path
prefix = Path(sys.argv[-1])
image = Path(os.environ["AE_FAKE_PNG"]).read_bytes()
for n in range(1, int(os.environ["AE_FAKE_PAGES"]) + 1):
    Path(f"{prefix}-{n}.png").write_bytes(image)
"""
    if os.name == "nt":
        for tool_name, body in (("soffice", soffice_body), ("pdftoppm", raster_body)):
            (tools / f"{tool_name}.py").write_text(body, encoding="utf-8")
            (tools / f"{tool_name}.cmd").write_text(
                f'@echo off\r\n"{sys.executable}" "%~dp0{tool_name}.py" %*\r\n', encoding="utf-8"
            )
    else:
        soffice = tools / "soffice"
        soffice.write_text("#!%s\n" % sys.executable + soffice_body, encoding="utf-8")
        soffice.chmod(0o755)
        raster = tools / "pdftoppm"
        raster.write_text("#!%s\n" % sys.executable + raster_body, encoding="utf-8")
        raster.chmod(0o755)
    env = {**os.environ, "PATH": str(tools) + os.pathsep + os.defpath, "AE_FAKE_PDF": str(pdf), "AE_FAKE_PNG": str(png)}
    env["AE_FAKE_PAGES"] = str(page_count)

    def pptx_build(out: Path, name: str, *args):
        out.mkdir(parents=True, exist_ok=True)
        parts = mp.sample_parts(extra_slides=page_count - 2)
        # 第三页让第二个文本框落在滚动区下方，第四页没有可选文字。
        long_slide = ET.fromstring(mp.slide_xml(paragraphs=f"<a:p>{mp.text_run('合成正文')}</a:p>" * 32))
        ns = {"p": mp.P, "a": mp.A}
        paragraphs = f"<a:p>{mp.text_run(' ')}</a:p>" * 10 + f"<a:p>{mp.text_run('末尾文字')}</a:p>"
        target = ET.fromstring(mp.slide_xml(paragraphs=paragraphs)).find(".//p:sp", ns)
        target.find(".//p:cNvPr", ns).set("name", "很长的元素名称" * 25)
        target.find(".//p:cNvPr", ns).set("id", "3")
        target.find(".//a:off", ns).set("y", "4000000")
        long_slide.find(".//p:spTree", ns).append(target)
        parts["ppt/slides/slide13.xml"] = ET.tostring(long_slide, encoding="unicode")
        parts["ppt/slides/slide14.xml"] = mp.slide_xml()
        parts["ppt/slides/slide15.xml"] = mp.slide_xml("   ")
        parts["ppt/slides/slide16.xml"] = mp.table_slide_xml()
        parts["ppt/slides/slide10.xml"] = (
            parts["ppt/slides/slide10.xml"]
            .replace("合成标题", "Title 1")
            .replace("<p:nvPr/></p:nvSpPr>", '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>')
        )
        cmd = [
            sys.executable,
            str(SCRIPTS / "build_viewer.py"),
            "--report",
            str(mp.write_package(tmp / name, parts)),
            "--out",
            str(out),
            "--no-scan-skills",
            *args,
        ]
        subprocess.run(cmd, check=True, capture_output=True, env=env)

    def check_last_slide(page, mode):
        ok(page.locator("#jump option").count() == page_count, f"{mode}列出 {page_count} 页")
        go_page(page, page_count)
        image = page.locator("#host .pptx-render")
        size = image.evaluate("async img => {await img.decode();return [img.naturalWidth,img.naturalHeight]}")
        ok(
            size == [2000, 1125] and image.get_attribute("alt") == f"合成第 {page_count} 页",
            f"{mode}能跳到末页并解码高清图片",
        )
        go_page(page, 1)

    d = tmp / "pptx_review"
    pptx_build(d, "deck.pptx")
    meta = json.loads((d / "review.json").read_text(encoding="utf-8"))
    ok(meta["format"] == {"report": "pptx", "version": 1}, "review.json 标记 PPTX 格式版本 1")
    ok([p["key"] for p in meta["pages"][:2]] == ["s260", "s257"], "页面键按持久幻灯片标识登记，页序正确")
    ok(
        meta["pptx"]["renderer"]["status"] == "ok" and meta["pptx"]["renderer"]["pages"] == page_count,
        "渲染器信息进入审阅清单",
    )
    ok("visual" in meta["pptx"]["unverified"], "未核验项保留逐页视觉核验")

    ctx = browser.new_context(
        viewport={"width": 1680, "height": 1050}
    )  # 讲稿侧随备注占宽：加宽视口保证幻灯片与文本层可拖选
    page = ctx.new_page()
    page.goto((d / "index.html").as_uri())
    banner = page.inner_text("#pptxBanner")
    ok("折行和字距" in banner and "PowerPoint" in banner and "未核验" in banner, "本机渲染横幅提示排版差异")
    title = "相同😀&< 相同"
    ok(
        page.locator(".page-node .page-title").first.text_content() == title
        and page.text_content("#pageScript h2") == title
        and page.locator("#host .pptx-render").get_attribute("alt") == title,
        "侧栏、页面标题和图片替代文字显示完整的幻灯片标题",
    )
    check_last_slide(page, "本地文件模式")
    first = page.locator("#host section.page").first.bounding_box()
    ok(
        first and first["width"] > first["height"] and abs(first["width"] / first["height"] - 16 / 9) < 0.05,
        "横版幻灯片按原始 16:9 比例显示（%.0f×%.0f）" % (first["width"], first["height"]),
    )
    ok(page.locator("#host section.page img.pptx-render").count() == 1, "每页以内联渲染图负责视觉")

    # PPT 页的标注与点选都按幻灯片画布取坐标：section 就是画布（原始尺寸按视口缩放显示），
    # #slide 容器带页间留白，比例和画布不一致
    def slide_point(p, fx, fy):
        return p.evaluate(
            f"() => {{const s={STAGE}.getBoundingClientRect();return {{x:s.left+s.width*{fx},y:s.top+s.height*{fy}}}}}"
        )

    def local_notes(p):
        return p.evaluate("() => JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")

    def canvas_box(p):
        return p.evaluate(
            f"() => {{const s={STAGE}.querySelector('section.page').getBoundingClientRect();"
            f"return {{x:s.left,y:s.top,width:s.width,height:s.height}}}}"
        )

    # #299：在独立页面注入单个段落的合成码点 boxes，验证画布直接文字选择且不触碰原场景状态
    canvas_page = browser.new_page(viewport={"width": 1512, "height": 860})
    canvas_page.goto((d / "index.html").as_uri())
    boxes = [[0.1 + i * 0.05, 0.175, 0.14 + i * 0.05, 0.215] for i in range(5)]

    def hl_matches(indices):
        cb = canvas_box(canvas_page)
        rects = canvas_page.locator(".pptx-sel-hl:visible").evaluate_all(
            "els => els.map(el => {const r = el.getBoundingClientRect(); return [r.left,r.top,r.right,r.bottom]})"
        )
        if len(rects) != len(indices):
            return False
        for rect, index in zip(rects, indices):
            x0, y0, x1, y1 = boxes[index]
            want = [
                cb["x"] + x0 * cb["width"],
                cb["y"] + y0 * cb["height"],
                cb["x"] + x1 * cb["width"],
                cb["y"] + y1 * cb["height"],
            ]
            if any(abs(actual - expected) > 1.5 for actual, expected in zip(rect, want)):
                return False
        return True

    def drag_char_centers(start_idx, end_idx, *, highlight, cancel=False):
        b0, b1 = boxes[start_idx], boxes[end_idx]
        p0 = slide_point(canvas_page, (b0[0] + b0[2]) / 2, (b0[1] + b0[3]) / 2)
        p1 = slide_point(canvas_page, (b1[0] + b1[2]) / 2, (b1[1] + b1[3]) / 2)
        canvas_page.mouse.move(p0["x"], p0["y"])
        canvas_page.mouse.down()
        canvas_page.mouse.move(p1["x"], p1["y"], steps=20)
        if highlight:
            ok(hl_matches(range(min(start_idx, end_idx), max(start_idx, end_idx) + 1)), "松开前高亮跟随拖选范围")
        else:
            ok(canvas_page.locator(".pptx-sel-hl").count() == 0, "无可靠定位时松开前没有高亮")
        if cancel:
            canvas_page.keyboard.press("Escape")
        canvas_page.mouse.up()

    def native_sel_empty():
        return canvas_page.evaluate("""() => {
            const sr = document.getElementById('host').shadowRoot;
            const ss = sr && sr.getSelection ? sr.getSelection() : null;
            return [window.getSelection(), ss].filter(Boolean)
                .every(s => (s.rangeCount === 0 || s.isCollapsed) && s.toString() === '');
        }""")

    def save_comment(label):
        canvas_page.fill("#ntext", label)
        canvas_page.click("#addBtn")
        return (
            wait_until(
                lambda: next((n for n in (local_notes(canvas_page) or []) if n["text"] == label), None),
                canvas_page,
                5,
                condition=f"{label}保存到本地",
            )
            or {}
        )

    def save_sel_comment(label, *, shortcut=False):
        ok(canvas_page.is_visible("#selbar"), f"{label}显示选区工具栏")
        if shortcut:
            canvas_page.keyboard.press("c")
        else:
            canvas_page.click("#selbar [data-sel='comment']")
        return save_comment(label)

    def report_only(note):
        return note.get("target") == "报告" and not any(note.get(k) for k in ("quote", "quoteFrom", "pair"))

    try:
        para = canvas_page.evaluate(
            """bs => {
            const p=PPTX.slides[0].elements[0].paragraphs[0];
            if(p.boxes)throw new Error("合成空白页意外带有文字坐标");
            p.boxes=bs; return p;
        }""",
            boxes,
        )
        # PDF 仍可能含有图片下的文字。把较高层级的图片盖在第三个字上，分别拖到它和拖过它。
        canvas_page.evaluate(
            """([x0,y0,x1,y1]) => {
                const picture=PPTX.slides[1].elements.find(el => el.kind==="picture");
                PPTX.slides[0].elements.push({...picture,z:999,geo:{x:x0,y:y0,width:x1-x0,height:y1-y0}});
            }""",
            boxes[2],
        )
        go_page(canvas_page, 2)
        go_page(canvas_page, 1)
        ok(canvas_page.is_visible('#host .pptx-el[data-key="e11"]'), "重进页面后遮挡图片具有独立命中框")
        for end, label in ((2, "终点被遮挡"), (4, "中间文字被遮挡")):
            drag_char_centers(0, end, highlight=False)
            ok(
                canvas_page.is_hidden("#selbar")
                and canvas_page.is_hidden("#qbox")
                and canvas_page.is_visible("#pptxTextList"),
                f"{label}回退到元素文本，不能改写被挡住的原文",
            )
            note = save_comment(label)
            anchor = note.get("pptx") or {}
            ok(
                report_only(note)
                and anchor.get("kind") == "elements"
                and [el["key"] for el in anchor.get("elements", [])] == ["e2"],
                f"{label}只保留起始文本框定位",
            )
        canvas_page.evaluate("() => {PPTX.slides[0].elements.pop()}")
        go_page(canvas_page, 2)
        go_page(canvas_page, 1)
        for key, label in (("Escape", "取消选区"), ("r", "取消改写"), ("p", "切换点标注")):
            if key == "r":
                canvas_page.focus("#jump")
            drag_char_centers(0, 3, highlight=True)
            ok(canvas_page.is_visible("#selbar"), f"{label}前已选中文字")
            canvas_page.keyboard.press(key)
            if key == "r":
                ok(
                    canvas_page.is_visible("#repbox") and canvas_page.input_value("#repText") == "相同😀&",
                    "页码下拉框原先有焦点，拖选后 R 仍能改写所选文字",
                )
                canvas_page.click("#repCancel")
            ok(
                canvas_page.is_hidden("#selbar")
                and canvas_page.is_hidden("#qbox")
                and canvas_page.locator(".pptx-sel-hl").count() == 0,
                f"{label}清除未接纳的选区",
            )
            if key == "p":
                point = slide_point(canvas_page, 0.7, 0.6)
                canvas_page.mouse.click(point["x"], point["y"])
            note = save_comment(label)
            anchor = note.get("pptx") or {}
            ok(
                report_only(note) and (anchor.get("kind") == "point" if key == "p" else not anchor),
                f"{label}后保存不带旧引用或文字定位",
            )
        for start, end, label in ((1, 2, "普通模式正向"), (4, 0, "全屏反向")):
            if start > end:
                canvas_page.click("#focusBtn")
                ok(
                    wait_dom(
                        canvas_page,
                        "() => document.body.classList.contains('focus-mode')",
                        5,
                        condition="进入全屏专注模式",
                    ),
                    "全屏后按新画布测量",
                )
            width = canvas_box(canvas_page)["width"]
            drag_char_centers(start, end, highlight=True)
            lo, hi = min(start, end), max(start, end) + 1
            ok(hl_matches(range(lo, hi)) and native_sel_empty(), f"{label}拖选高亮与字框逐一对齐")
            ok(
                canvas_page.is_hidden("#pptxTextList") and abs(canvas_box(canvas_page)["width"] - width) < 1,
                f"{label}选字不展开文本区或挤压画面",
            )
            note = save_sel_comment(label, shortcut=start < end)
            a = note.get("pptx") or {}
            text = a.get("text") or {}
            expected = "相同😀&<"[lo:hi]
            ok(
                note.get("quote") == text.get("quote") == expected
                and a.get("v") == 1
                and a.get("kind") == "text"
                and a.get("via") == "selection"
                and a.get("slide") == "s260"
                and [e["key"] for e in a.get("elements", [])] == ["e2"]
                and text.get("para") == 0
                and text.get("paraDigest") == para["digest"]
                and (text.get("start"), text.get("end")) == (lo, hi)
                and text.get("runs") == [{"start": 0, "end": 2}, {"start": 2, "end": 5}],
                f"{label}保存原文、元素身份、段落、码点偏移与两个 run",
            )
        dbl = slide_point(canvas_page, 0.22, 0.195)
        canvas_page.mouse.dblclick(dbl["x"], dbl["y"])
        ok(native_sel_empty(), "双击后窗口与 Shadow DOM 都没有原生选区")
        # 保留一份草稿，在全屏内先选中再触发无位置回退，不能错用上次引用。
        canvas_page.fill("#ntext", "未提交的草稿")
        drag_char_centers(0, 3, highlight=True, cancel=True)
        ok(
            canvas_page.is_visible("body.focus-mode #ntext")
            and canvas_page.input_value("#ntext") == "未提交的草稿"
            and canvas_page.is_hidden("#selbar")
            and canvas_page.locator(".pptx-sel-hl").count() == 0,
            "全屏输入草稿时按 Esc 取消拖选，松手后仍保留草稿且不形成选区",
        )
        drag_char_centers(0, 3, highlight=True)
        ok(canvas_page.is_visible("#selbar #pairOn:checked"), "回退之前存在与讲稿配对的文字")
        canvas_page.keyboard.press("c")
        canvas_page.evaluate("() => {delete PPTX.slides[0].elements[0].paragraphs[0].boxes}")
        drag_char_centers(0, 4, highlight=False)
        ok(
            wait_toast(canvas_page, "元素文本")
            and canvas_page.is_visible("#pptxTextList")
            and not canvas_page.evaluate("() => document.body.classList.contains('focus-mode')")
            and canvas_page.is_hidden("#selbar")
            and canvas_page.is_hidden("#qbox")
            and canvas_page.locator(".pptx-sel-hl").count() == 0
            and canvas_page.input_value("#ntext") == "未提交的草稿",
            "全屏回退自动退出并临时展开，保留草稿、清除旧选区与引用",
        )
        canvas_page.click("#addBtn")
        fallback = next(n for n in local_notes(canvas_page) if n["text"] == "未提交的草稿")
        ok(report_only(fallback) and fallback["pptx"]["kind"] == "elements", "回退后只定位报告元素，无旧引用或配对")
        # 占位符继承版式时可能没有自己的几何信息，重新进页使覆盖层与数据一致。
        canvas_page.evaluate("() => {const el=PPTX.slides[0].elements[0]; el.geo=null; el.cap.select=false}")
        go_page(canvas_page, 2)
        go_page(canvas_page, 1)
        canvas_page.click("#focusBtn")
        drag_char_centers(0, 4, highlight=False)
        ok(
            canvas_page.is_visible("body:not(.focus-mode) #pptxTextList .pptx-text p")
            and canvas_page.locator("#pptxTextList .on, #pptxChip.on").count() == 0
            and canvas_page.is_hidden("#selbar"),
            "无坐标占位符拖选退出全屏并展开元素文本，不猜测元素目标",
        )
        go_page(canvas_page, 6)
        ok(canvas_page.is_hidden("#pptxTextList"), "临时回退没有改变手动折叠偏好")
        # 第六页为无遮挡表格。第二列与首格同文，第二列的段落编号为 2。
        boxes = [[0.43, 0.15, 0.45, 0.18], [0.45, 0.15, 0.47, 0.18]]
        second_column = {"row": 0, "column": 1, "paragraph": 0}
        position = canvas_page.evaluate(
            "bs => {const p=PPTX.slides[5].elements[0].paragraphs[2]; p.boxes=bs; return p.cell}", boxes
        )
        ok(position == second_column, "同文段落带有第二列首段的单元格坐标")
        drag_char_centers(0, 1, highlight=True)
        ok(wait_toast(canvas_page, "只读"), "画面选中单元格后提示只读")
        cell = save_sel_comment("表格画面")
        # 直交按钮在 file 模式只保存到本地，不连接接收方。
        if not canvas_page.url.startswith("file:") or not canvas_page.evaluate("() => FILE"):
            raise AssertionError("画面选区直交回归仅在本地文件模式执行")
        canvas_page.fill("#ntext", "先写意见再选单元格")
        drag_char_centers(0, 1, highlight=True)
        canvas_page.click("#addHandBtn")
        direct = next((n for n in local_notes(canvas_page) if n["text"] == "先写意见再选单元格"), {})
        ok(
            direct.get("quote") == "相同"
            and direct.get("pptx") == cell.get("pptx")
            and canvas_page.evaluate('() => addHand?.problem === "file"'),
            "画面拖选后直接点击添加并交接，文件模式仅在本地保存引用、单元格与只读限制",
        )
        canvas_page.evaluate("() => {delete PPTX.slides[5].elements[0].paragraphs[2].boxes}")
        drag_char_centers(0, 1, highlight=False)
        ok(canvas_page.is_visible("#pptxTextList"), "普通模式无字框时也自动定位到元素文本")
        label = canvas_page.locator("#pptxTextList .pptx-cell-label", has_text="第 1 行，第 2 列")
        ok(label.is_visible(), "元素文本显示第二列的位置标签")
        line = label.locator("xpath=following-sibling::*[1][self::p]/span").first
        line.scroll_into_view_if_needed()
        drag_select(canvas_page, line)
        text_cell = save_sel_comment("表格元素文本")
        for saved in (cell, text_cell):
            anchor = saved.get("pptx") or {}
            ok(
                saved.get("quote") == "相同"
                and anchor.get("text", {}).get("para") == 2
                and anchor["text"].get("cell") == second_column
                and "text" in anchor["elements"][0]["ro"],
                "同文单元格从两个入口均引用第二列且带只读限制",
            )
    finally:
        canvas_page.close()

    def check_text_panel(page):
        toggle = page.locator("#pptxTextToggle")
        text_list = page.locator("#pptxTextList")
        hint = toggle.locator("#pptxTextHint")
        ok(
            toggle.is_visible() and hint.is_visible() and "在此拖选文字" in hint.inner_text() and text_list.is_hidden(),
            "首次打开仅显示元素文本标题和拖选提示",
        )
        go_page(page, 3)
        toggle.press("Enter")
        expanded = canvas_box(page)["width"]
        ok(
            toggle.get_attribute("aria-controls") == "pptxTextList"
            and toggle.get_attribute("aria-expanded") == "true"
            and text_list.is_visible(),
            "回车展开可访问的文本区",
        )
        toggle.press("Space")
        folded = canvas_box(page)["width"]
        ok(
            toggle.get_attribute("aria-expanded") == "false" and text_list.is_hidden() and folded >= 1.4 * expanded,
            f"空格折叠后幻灯片宽度至少增加 40%（{expanded:.1f} → {folded:.1f}）",
        )
        target = page.locator('#host .pptx-el[data-key="e3"]')

        def target_visible():
            text = page.locator("#pptxTextList .on p span", has_text="末尾文字")
            return text.is_visible() and text.evaluate("""span => {
                const box = span.getBoundingClientRect(), list = span.closest('#pptxTextList').getBoundingClientRect();
                return box.top >= list.top && box.bottom <= list.bottom;
            }""")

        target.click()
        ok(target_visible(), "点选末尾元素自动展开并滚动到高亮文字")
        page.fill("#ntext", "待提交的元素意见")
        toggle.click()
        ok(
            page.input_value("#ntext") == "待提交的元素意见" and page.is_visible("#pptxChip.on"),
            "折叠保留未提交的草稿与目标",
        )
        target.click()
        page.reload()
        ok(text_list.is_hidden(), "自动展开不覆盖手动折叠偏好")
        go_page(page, 3)
        page.click("#focusBtn")
        target.click()
        ok(
            page.is_hidden("#pptxTextPanel") and toggle.get_attribute("aria-expanded") == "false",
            "全屏点选文字不展开文本区",
        )
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        toggle.wait_for(state="visible", timeout=3000)
        ok(text_list.is_hidden(), "退出全屏保持折叠")
        toggle.click()
        page.click("#focusBtn")
        ok(page.is_hidden("#pptxTextPanel") and canvas_box(page)["width"] > folded, "全屏隐藏已展开的文本区并重新适配")
        page.keyboard.press("Escape")
        text_list.wait_for(state="visible", timeout=3000)
        go_page(page, 4)
        ok(page.is_hidden("#pptxTextPanel"), "无文字页隐藏整个文本区")
        go_page(page, 5)
        ok(page.is_hidden("#pptxTextPanel"), "仅有空白字符时隐藏整个文本区")
        go_page(page, 3)
        ok(text_list.is_visible(), "退出全屏并翻页沿用手动展开状态")
        page.set_viewport_size({"width": 390, "height": 844})
        toggle.click()
        ok(text_list.is_hidden() and toggle.evaluate("b => b.scrollWidth <= b.clientWidth"), "窄屏标题可折叠且不溢出")
        target.click()
        ok(target_visible(), "窄屏点选长名称元素后可见首段有效文字")

    panel_page = browser.new_page(viewport={"width": 1512, "height": 860})
    panel_page.goto((d / "index.html").as_uri())
    check_text_panel(panel_page)
    panel_page.close()

    toggle = page.locator("#pptxTextToggle")
    text_list = page.locator("#pptxTextList")
    add_note(page, "PPT 整页批注")
    page.click('[data-act="pin"]')  # 点标注：进入标注模式后在画布 (0.5, 0.1) 落点
    pin_at = canvas_box(page)
    page.mouse.click(pin_at["x"] + pin_at["width"] * 0.5, pin_at["y"] + pin_at["height"] * 0.1)
    page.fill("#ntext", "PPT 页点标注")
    page.click("[data-act='add']")
    ok(
        wait_until(
            lambda: any(n["text"] == "PPT 页点标注" for n in local_notes(page)), page, 5, condition="点标注进入本地存储"
        ),
        "点标注可创建",
    )
    page.click('[data-act="pin"]')  # 框选区域：进入标注模式后在画布上按住拖出一块（拖出 6px 以上才算框）
    box = canvas_box(page)
    page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.18)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.55, box["y"] + box["height"] * 0.28, steps=4)
    page.mouse.up()
    page.fill("#ntext", "PPT 页框选区域")
    page.click("[data-act='add']")
    ok(
        wait_until(lambda: "PPT 页框选区域" in page.inner_text("#nlist"), page, 5, condition="区域标注卡片出现在列表里")
        and page.locator("#host .ae-region").count() >= 1,
        "框选区域标注落在 PPT 页上并记成批注",
    )

    # #149：元素覆盖层 —— 点选单元素、⌘/Ctrl 加选多元素（有序目标）、点空白清除

    go_page(page, 2)
    picture = slide_point(page, 0.12, 0.07)  # 合成图片（只读元素）
    page.mouse.click(picture["x"], picture["y"])
    ok(
        wait_until(lambda: page.locator("#pptxChip.on").count() == 1, page, 5, condition="元素目标 chip 出现")
        and "合成图片" in page.inner_text("#pptxChip"),
        "点选元素后输入区显示元素目标",
    )
    ok(text_list.is_hidden(), "点选图片不展开文本区")
    ok(wait_toast(page, "只读元素", condition="只读元素提示出现"), "选中只读元素时提示不能自动回写")
    group = slide_point(page, 0.15, 0.5)  # 组合形状（组合内文本之外）
    page.keyboard.down("Control")  # Mouse.click 不带 modifiers：修饰键经键盘按下再点
    page.mouse.click(group["x"], group["y"])
    page.keyboard.up("Control")
    page.fill("#ntext", "PPT 多元素批注")
    page.click("[data-act='add']")
    ok(
        wait_until(
            lambda: any(n["text"] == "PPT 多元素批注" for n in local_notes(page)),
            page,
            5,
            condition="多元素批注进入本地存储",
        ),
        "多元素批注可创建",
    )
    multi = next(n for n in local_notes(page) if n["text"] == "PPT 多元素批注")["pptx"]
    ok(
        multi["kind"] == "elements"
        and multi["via"] == "click"
        and multi["slide"] == "s257"
        and [e["key"] for e in multi["elements"]] == ["e11", "e12"],
        "多元素批注保存每个目标的稳定身份，顺序就是点选顺序（不用一个区域坐标代替）",
    )
    ok(
        multi["elements"][0]["ro"] == ["text", "geometry", "style"] and "ro" in multi["elements"][1],
        "图片与组合按能力矩阵带只读限制",
    )
    blank = slide_point(page, 0.95, 0.9)
    page.mouse.click(blank["x"], blank["y"])
    ok(
        wait_until(lambda: page.locator("#pptxChip.on").count() == 0, page, 5, condition="元素目标清除"),
        "点幻灯片空白处清除元素目标",
    )

    # 页缩略图选整页：目标就是这张幻灯片（kind page），不经元素覆盖层
    page.locator("#pageTree .page-item").nth(0).hover()
    page.locator('[data-pick="0"]').click()
    ok(
        wait_until(lambda: "整页" in page.inner_text("#pptxChip"), page, 5, condition="整页目标 chip 出现"),
        "页缩略图可把整页选为批注目标",
    )
    page.fill("#ntext", "PPT 页树整页批注")
    page.click("[data-act='add']")
    ok(
        wait_until(
            lambda: any(n["text"] == "PPT 页树整页批注" for n in local_notes(page)),
            page,
            5,
            condition="整页批注进入本地存储",
        ),
        "整页批注可创建",
    )
    whole = next(n for n in local_notes(page) if n["text"] == "PPT 页树整页批注")["pptx"]
    ok(
        whole["kind"] == "page" and whole["via"] == "thumb" and whole["slide"] == "s260",
        "整页批注记录幻灯片身份与定位来源（页缩略图）",
    )

    toggle.click()
    # 文本从可见的元素文本区选择，不在渲染图上覆盖与原稿排版不同的透明字。
    ok(
        text_list.is_visible() and page.locator("#host .pptx-text").count() == 0,
        "元素文本可见，幻灯片上没有错位的透明文字层",
    )
    visible = page.locator("#pptxTextList .pptx-text").first.evaluate("el => getComputedStyle(el).color")
    ok(visible not in ("transparent", "rgba(0, 0, 0, 0)"), "用户按可见字符选择，选择位置与显示位置一致")

    def select_pptx_text(p):
        if p.is_hidden("#pptxTextList"):
            p.click("#pptxTextToggle")
        para = p.locator("#pptxTextList .pptx-text p").first
        para.scroll_into_view_if_needed()
        line = para.evaluate("""el => {
            const r = document.createRange(); r.selectNodeContents(el);
            const b = r.getBoundingClientRect();
            return {x:b.x,y:b.y,width:b.width,height:b.height};
        }""")
        p.mouse.move(line["x"] + 1, line["y"] + line["height"] / 2)
        p.mouse.down()
        p.mouse.move(line["x"] + line["width"] - 1, line["y"] + line["height"] / 2, steps=8)
        p.mouse.up()

    select_pptx_text(page)
    ok(page.is_visible("#selbar"), "PPT 元素文本可选择，拖选弹出操作条")
    page.click("#selbar [data-sel='comment']")
    page.fill("#ntext", "PPT 文字引用批注")
    page.click("[data-act='add']")
    ok(
        wait_until(
            lambda: any(n["text"] == "PPT 文字引用批注" for n in local_notes(page)),
            page,
            5,
            condition="文字引用批注进入本地存储",
        ),
        "文字引用批注可创建",
    )
    quoted = next(n for n in local_notes(page) if n["text"] == "PPT 文字引用批注")
    a = quoted.get("pptx") or {}
    ok(
        a.get("kind") == "text"
        and a.get("via") == "selection"
        and a.get("slide") == "s260"
        and [e["key"] for e in a.get("elements", [])] == ["e2"],
        "文本批注定位到所选元素与幻灯片",
    )
    text_anchor = a.get("text") or {}
    ok(
        text_anchor.get("para") == 0
        and text_anchor.get("start") == 0
        and text_anchor.get("end") == 5
        and text_anchor.get("runs") == [{"start": 0, "end": 2}, {"start": 2, "end": 5}]
        and quoted.get("quote"),
        "跨 run 选区保留逻辑段落、码点偏移、引用原文与样式边界（😀 按 1 个码点计）",
    )
    ok("幻灯片定位" in page.inner_text("#nlist"), "批注卡片显示幻灯片定位行")
    saved_notes = local_notes(page)
    for state in ("折叠", "展开"):
        toggle.click()
        slide = canvas_box(page)
        pin = page.locator("#host .ae-pin").bounding_box()
        region = page.locator("#host .ae-region").bounding_box()
        ok(
            local_notes(page) == saved_notes
            and abs((pin["x"] + pin["width"] / 2 - slide["x"]) / slide["width"] - 0.5) < 0.01
            and abs((pin["y"] + pin["height"] / 2 - slide["y"]) / slide["height"] - 0.1) < 0.01
            and abs((region["x"] - slide["x"]) / slide["width"] - 0.25) < 0.01
            and abs((region["y"] - slide["y"]) / slide["height"] - 0.18) < 0.01
            and abs(region["width"] / slide["width"] - 0.3) < 0.01
            and abs(region["height"] / slide["height"] - 0.1) < 0.01,
            f"{state}时点、框位置不变，元素与文字定位不变",
        )
    for op in ("delete", "replace"):
        select_pptx_text(page)
        page.click(f"#selbar [data-sel='{op}']")
        if op == "replace":
            page.fill("#repText", "修改后的标题")
            toggle.click()
            toggle.click()
            ok(page.is_visible("#repbox") and page.input_value("#repText") == "修改后的标题", "折叠再展开保留改写草稿")
            page.click("#repOk", timeout=3000)
        ok(
            any(n.get("edit", {}).get("op") == op and n.get("pptx") == a for n in local_notes(page)),
            f"展开后 {op} 保留同一文字定位",
        )

    page.reload()
    ok(text_list.is_visible(), "刷新保留手动展开")
    texts = page.inner_text("#nlist")  # 列表只显示当前页（第 1 页）；多元素批注在第 2 页，由 local_notes 另行核对
    ok(
        all(
            word in texts
            for word in ("PPT 整页批注", "PPT 页点标注", "PPT 页框选区域", "PPT 页树整页批注", "PPT 文字引用批注")
        ),
        "file:// 刷新后第 1 页的整页、点、区域、页树整页与文字引用批注仍在",
    )
    reloaded = {n["text"]: n.get("pptx") or {} for n in local_notes(page)}
    ok((reloaded.get("PPT 多元素批注") or {}).get("slide") == "s257", "刷新后第 2 页的多元素批注仍带幻灯片定位")
    pin_a, region_a = reloaded.get("PPT 页点标注", {}), reloaded.get("PPT 页框选区域", {})
    ok(
        pin_a.get("kind") == "point"
        and abs(pin_a.get("point", {}).get("x", -1) - 0.5) < 0.002
        and abs(pin_a.get("point", {}).get("y", -1) - 0.1) < 0.002,
        "点标注的 pptx 定位按画布归一化（0.5, 0.1）",
    )
    ok(
        region_a.get("kind") == "region" and abs(region_a.get("region", {}).get("w", -1) - 0.3) < 0.002,
        "区域标注的 pptx 定位按画布归一化（宽 0.3）",
    )
    exchange = [*local_notes(page), cell]  # 纳入画面选中的表格批注，往返与原审阅去重均核对 cell。
    extra = [
        {"v": 1, "kind": "point", "via": "point", "slide": "s260", "point": {"x": 0.1234, "y": 0.9999}},
        {
            "v": 1,
            "kind": "region",
            "via": "region",
            "slide": "s260",
            "region": {"x": 0.1234, "y": 0.5678, "w": 0.004, "h": 0.0001},
        },
        {
            "v": 1,
            "kind": "elements",
            "via": "click",
            "slide": "s257",
            "elements": [
                {
                    "key": "e15",
                    "id": "15",
                    "name": "合成流程图",
                    "kind": "smartArt",
                    "z": 4,
                    "digest": "c" * 64,
                    "ro": ["text", "geometry", "style"],
                }
            ],
        },
        {"v": 2},
    ]
    exchange += [
        {
            "id": "pptx-exchange-" + str(n),
            "page": 1,
            "text": "交换精度 " + str(n),
            "target": "报告",
            "status": "open",
            "pptx": a,
        }
        for n, a in enumerate(extra)
    ]
    expected = {n["text"]: json.loads(json.dumps(n.get("pptx"))) for n in exchange}
    for a in expected.values():
        for el in (a or {}).get("elements", []):
            el["name"] = ""  # 展示名不属于交换身份
        for field in ("point", "region"):
            if a and field in a:
                a[field] = {k: round(v, 4) for k, v in a[field].items()}  # 存储契约为四位小数
    page.evaluate("items => {notes=items}", exchange)
    for lang in ("zh-CN", "en"):
        page.click("#notesBtn")
        page.select_option("#expLang", lang)
        md = page.evaluate("exportText()")
        browser_back = page.evaluate("md => parseImport(md)", md)
        actual = {n["text"]: n.get("pptx") for n in browser_back}
        if actual != expected:
            print(
                "PPT exchange mismatch:",
                json.dumps(
                    {
                        key: {"expected": value, "actual": actual.get(key)}
                        for key, value in expected.items()
                        if actual.get(key) != value
                    },
                    ensure_ascii=False,
                ),
            )
        ok(actual == expected, f"{lang} 浏览器 Markdown 往返保留五类 PPT 定位、表格单元格、SmartArt、小区域与未知版本")
        page.evaluate("items => {notes=items;mirror()}", exchange)
        original_ids = [n["id"] for n in local_notes(page)]
        page.click("#openImp")
        page.fill("#impText", md)
        page.click("#doImp")
        ok(
            wait_until(lambda: page.input_value("#impText") == "", page, 5, condition="原审阅回导完成")
            and [n["id"] for n in local_notes(page)] == original_ids,
            f"{lang} 保留原批注回导 Markdown，不因展示名或浮点尾数产生重复批注",
        )
        page.keyboard.press("Escape")
        page.click("#notesBtn")
        destination = tmp / ("pptx_exchange_" + lang)
        destination.mkdir()
        (destination / "review.json").write_text((d / "review.json").read_text(), encoding="utf-8")
        md_file = tmp / ("pptx_exchange_" + lang + ".md")
        md_file.write_text(md, encoding="utf-8")
        result = notes_cli("import", str(destination), str(md_file))
        ok(
            result.returncode == 0 and {n["text"]: n.get("pptx") for n in disk_notes(destination)} == expected,
            f"{lang} 浏览器导出经 CLI 导入不丢定位或精度",
        )
        result = notes_cli("export", str(destination), "--all", "--lang", lang)
        cli_back = page.evaluate("md => parseImport(md)", result.stdout)
        ok(
            result.returncode == 0 and {n["text"]: n.get("pptx") for n in cli_back} == expected,
            f"{lang} CLI 导出经浏览器导入保留定位，定位行不并入正文",
        )
        page.evaluate("() => {notes=[];mirror()}")
        page.click("#openImp")
        page.fill("#impText", result.stdout)
        page.click("#doImp")
        ok(
            wait_until(
                lambda: len(local_notes(page)) == len(expected), page, 5, condition="PPT Markdown 导入写入本地存储"
            )
            and {n["text"]: n.get("pptx") for n in local_notes(page)} == expected,
            f"{lang} 实际导入按钮经过清洗和本地保存仍保留完整 PPT 定位",
        )
        page.keyboard.press("Escape")
    distinct = [
        {
            "page": 2,
            "target": "报告",
            "text": "同文不同元素",
            "pptx": {"v": 1, "kind": "elements", "via": "click", "slide": "s257", "elements": [el]},
        }
        for el in multi["elements"]
    ]
    saved = page.evaluate("async items => {notes=[];mirror();await runImport(items,'test');return notes}", distinct)
    ok(
        len(saved) == 2 and [n["pptx"]["elements"][0]["key"] for n in saved] == ["e11", "e12"],
        "浏览器导入同文不同元素的批注时不会误去重",
    )
    future = [{"page": 1, "text": "未来定位", "pptx": {"v": 2, "elements": [{"name": name}]}} for name in ("甲", "乙")]
    saved = page.evaluate("async items => {notes=[];mirror();await runImport(items,'test');return notes}", future)
    ok(len(saved) == 2, "未知版本定位仍按完整内容去重，不丢弃展示名字段")
    page.keyboard.press("Escape")
    page.select_option("#localePick", "en")
    ok(
        page.inner_text("#pptxTextTitle") == "Element text" and "Drag" in page.inner_text("#pptxTextHint"),
        "元素文本标题和拖选提示随界面切换为英文",
    )
    ctx.close()

    # 服务模式：批注落盘；旧服务（不声明 pptx 特性）时阻断写入
    sd = tmp / "pptx_server"
    pptx_build(sd, "server.pptx", "--pptx-pdf", str(pdf))
    port = free_port()
    server = start_server(sd, port)
    sctx = browser.new_context(viewport={"width": 1680, "height": 1050})
    try:
        base = f"http://127.0.0.1:{port}/"
        spage = sctx.new_page()
        spage.goto(base)
        ok(
            "外部 PDF" in spage.inner_text("#pptxBanner") and "未核验" in spage.inner_text("#pptxBanner"),
            "外部画面仍需逐页核验",
        )
        ok("pptx" in spage.request.get(base + "api/notes").json()["features"], "服务声明 pptx 特性")
        check_last_slide(spage, "服务模式")
        add_note(spage, "PPT 服务模式批注", pin=(0.4, 0.2))
        ok(
            wait_until(
                lambda: any(n["text"] == "PPT 服务模式批注" for n in disk_notes(sd)),
                spage,
                8,
                condition="批注写进 notes.json",
            ),
            "服务模式下 PPT 页批注落盘",
        )
        ok(
            next(n for n in disk_notes(sd) if n["text"] == "PPT 服务模式批注")["pptx"]["kind"] == "point",
            "服务端接受并落盘 pptx 定位字段",
        )
        go_page(spage, 2)
        media = slide_point(spage, 0.45, 0.07)
        spage.mouse.click(media["x"], media["y"])
        spage.fill("#ntext", "PPT 服务模式元素批注")
        spage.click("[data-act='add']")
        ok(
            wait_until(
                lambda: any(n["text"] == "PPT 服务模式元素批注" for n in disk_notes(sd)),
                spage,
                8,
                condition="元素批注写进 notes.json",
            ),
            "服务模式下元素批注落盘",
        )
        element_note = next(n for n in disk_notes(sd) if n["text"] == "PPT 服务模式元素批注")
        ok(
            element_note["pptx"]["kind"] == "elements"
            and [e["key"] for e in element_note["pptx"]["elements"]] == ["e16"],
            "服务端保存元素目标的稳定身份与只读限制",
        )
        ok(spage.locator("#pptxBlock").is_hidden(), "新版服务下不显示阻断提示")
        # 保存被拒后重试：完整 pptx 定位（文本选区 + run 边界）仍在
        go_page(spage, 1)
        select_pptx_text(spage)
        spage.click("#selbar [data-sel='comment']")
        spage.fill("#ntext", "X" * 20001)
        spage.click("[data-act='add']")
        ok(
            wait_until(
                lambda: len(spage.input_value("#ntext")) == 20001 and "20000" in spage.inner_text("#toast"),
                spage,
                8,
                condition="超长引用批注被服务拒绝并恢复输入",
            ),
            "服务拒绝超长引用批注后保留原输入",
        )
        spage.fill("#ntext", "PPT 服务模式文字批注")
        spage.click("[data-act='add']")
        ok(
            wait_until(
                lambda: any(n["text"] == "PPT 服务模式文字批注" for n in disk_notes(sd)),
                spage,
                8,
                condition="缩短后的文字批注写进 notes.json",
            ),
            "保存被拒后重试成功",
        )
        retry = next(n for n in disk_notes(sd) if n["text"] == "PPT 服务模式文字批注")
        ok(
            retry["pptx"]["kind"] == "text"
            and retry["pptx"]["text"]["runs"]
            and retry["pptx"]["text"]["end"] > retry["pptx"]["text"]["start"],
            "重试后的批注仍保留完整 pptx 定位（段落、偏移与 run 边界）",
        )

        # 改后重建：Agent 经公开回写入口修改源 PPTX 后重建对照页，页面提示更新、
        # 批注按幻灯片键跟随，元素模型读到回写后的几何
        def sd_cli(tool, *args, expect=0):
            done = subprocess.run(
                [sys.executable, str(SCRIPTS / tool), *map(str, args)],
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
            )
            if expect is not None:
                assert done.returncode == expect, (
                    f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
                )
            return done

        sd_meta = json.loads((sd / "review.json").read_text(encoding="utf-8"))
        sd_e2 = next(e for e in sd_meta["pptx"]["slides"][0]["elements"] if e["key"] == "e2")
        ops_path = sd / "e2e-ops.json"
        ops_path.write_text(
            json.dumps(
                {
                    "v": 1,
                    "ops": [
                        {
                            "id": "e2e-move",
                            "slide": "s260",
                            "aspect": "geometry",
                            "unit": "normalized",
                            "set": {"x": 0.3, "y": 0.35},
                            "target": {"key": "e2", "id": sd_e2["id"], "digest": sd_e2["evidenceDigest"]},
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        sd_cli("pptx_edit.py", "ops", str(sd), "--ops", str(ops_path))
        rebuilt = sd_cli("build_viewer.py", "--rebuild", str(sd))
        ok("画面可能过期" in rebuilt.stderr and pdf.read_bytes() == pdf_bytes, "只回写 PPTX，重建提醒 PDF 可能过期")
        after = json.loads((sd / "review.json").read_text(encoding="utf-8"))
        ok(
            after["pptx"]["fingerprint"] != sd_meta["pptx"]["fingerprint"],
            "回写并重建后 review.json 记录了新的源文件指纹",
        )
        e2_after = next(e for e in after["pptx"]["slides"][0]["elements"] if e["key"] == "e2")
        ok(abs(e2_after["geometry"]["normalized"]["x"] - 0.3) < 0.001, "重建后的元素模型读到回写后的几何")
        ok(
            all((n.get("pptx") or {}).get("slide") for n in disk_notes(sd)),
            "重建后全部 PPT 批注仍带幻灯片定位（页面键跟随，页码同步）",
        )
        ok(
            wait_dom(
                spage,
                "() => !document.getElementById('reloadBanner').hidden",
                15,
                condition="重建后页面显示「对照页已更新」提示",
            )
            and "对照页已更新" in spage.inner_text("#reloadBanner"),
            "回写后重建，运行中的页面顶部出现更新提示",
        )
        spage.reload()
        ok(spage.is_visible("#pptxTextList"), "重建后保留手动展开")
        ok("画面可能过期" in spage.inner_text("#pptxBanner"), "重建后的横幅保留过期提示")
        ok(
            wait_mode(spage, "server", condition="重建后页面回到服务模式")
            and "PPT 服务模式批注" in spage.inner_text("#nlist"),
            "刷新后批注卡片仍在（定位随幻灯片键恢复）",
        )
        old = sctx.new_page()

        def legacy(route):
            response = route.fetch()
            doc = response.json()
            doc["features"] = [feature for feature in doc.get("features", []) if feature != "pptx"]
            route.fulfill(response=response, json=doc)

        old.route("**/api/notes", legacy)
        old.goto(base)
        ok(
            wait_dom(old, "() => !document.getElementById('pptxBlock').hidden", 8)
            and "旧版本" in old.inner_text("#pptxBlock"),
            "旧版服务不认 pptx 特性时显示阻断提示",
        )
        before = len(disk_notes(sd))
        select_pptx_text(old)
        ok(
            wait_toast(old, "不能写入", condition="阻断提示出现") and not old.is_visible("#selbar"),
            "阻断期间选中文字不弹操作条，提示不能写入（多目标与文本定位不会被静默丢掉）",
        )
        # 面板整体 inert（与 DOCX 旧服务阻断同一条规则）：不能操作批注输入，服务端也没有新增
        ok(
            old.evaluate("() => document.getElementById('bottomPanel').inert") and len(disk_notes(sd)) == before,
            "阻断期间批注面板不可操作，notes.json 没有新增",
        )
        old.close()
    finally:
        sctx.close()
        stop(server)


def word_pane_launch_checks(browser, tmp: Path):
    from word_taskpane import index_page

    pane = index_page()
    origin = "https://127.0.0.1:43821"
    office = """
        window.Office = {
          PlatformType: {PC: "PC", Mac: "Mac"}, HostType: {Word: "Word"}, AsyncResultStatus: {Succeeded: "ok"},
          onReady(callback) { callback({host: "Word", platform: "PC"}); },
          context: {
            platform: "PC", requirements: { isSetSupported() { return window.supported; } },
            document: {getFilePropertiesAsync(done) {done({status: "ok", value: {url: window.docUrl}});}}
          }
        };
    """
    with browser.new_context() as context:
        page = context.new_page()
        has_office = True
        sent = []

        def route_resource(route):
            url = route.request.url
            if url == origin + "/index.html":
                route.fulfill(body=pane, content_type="text/html")
            elif url == "https://appsforoffice.microsoft.com/lib/1/hosted/office.js" and has_office:
                route.fulfill(content_type="application/javascript", body=office)
            elif url == origin + "/api/bind":
                sent.append(route.request.post_data_json)
                route.fulfill(status=409, content_type="application/json", body='{"error":"bad-binding"}')
            else:
                route.abort()

        page.route("**/*", route_resource)
        page.goto(origin + "/index.html")
        ok(
            page.locator("#bind").is_disabled() and "WordApi" in page.inner_text("#status"),
            "缺少 WordApi 时提示并禁止绑定",
        )
        has_office = False
        page.reload()
        ok(
            page.locator("#bind").is_disabled() and "Office.js" in page.inner_text("#status"),
            "Office.js 不可用时提示并禁止绑定",
        )
        has_office = True
        page.add_init_script("window.supported = true")
        expected = hashlib.sha256(r"C:\合同 A\review.docx".encode()).hexdigest()
        for source in (r"C:\合同 A\review.docx", "file:///c:/%E5%90%88%E5%90%8C%20A/review.docx"):
            page.reload()
            page.evaluate("value => { window.docUrl = value; }", source)
            page.fill("#token", "synthetic")
            with page.expect_response(origin + "/api/bind"):
                page.click("#bind")
            ok(sent[-1] == {"documentKey": expected}, "盘符路径与等价 file URI 发送同一原件的完整路径摘要")

        bound_count = len(sent)
        for source in (
            "",
            "https://example.invalid/review.docx",
            r"\\server\share\review.docx",
            "file://server/share/review.docx",
        ):
            page.reload()
            page.evaluate("value => { window.docUrl = value; }", source)
            page.fill("#token", "synthetic")
            page.click("#bind")
            page.wait_for_function("() => document.getElementById('status').textContent.includes('已保存到本机')")
            ok(len(sent) == bound_count, "未保存、云端与共享路径在提交绑定前被拒绝")


def docx_review_checks(browser, tmp: Path):
    """场景 docx-review：DOCX 直接审阅（详见 e2e_scenarios 注册表）。

    只用现场合成的样例文档（仓库不放真实材料）：4 页 A4 纵向 + 1 页横向，
    覆盖 #135 的浏览器验收——原分页显示、verified 横幅与限制清单、正文可拖选、
    点标注与快捷删除在 DOCX 页上可用、选中原生修订时提示不能自动回写。
    """
    sys.path.insert(0, str(ROOT / "fixtures" / "docx"))
    import make_sample as ms
    import notes_store
    import wakeup
    import word_context

    d = tmp / "docx_review"
    d.mkdir()
    build(d, ms.build_docx(d / "sample.docx"), None)
    meta = json.loads((d / "review.json").read_text(encoding="utf-8"))
    ok(meta["format"] == {"report": "docx", "version": 1}, "review.json 标记 DOCX 格式版本 1")
    ok(meta["docx"]["pagination"] == "verified" and len(meta["pages"]) == 5, "分页可信度 verified，共 5 页")
    ok(
        meta["pages"][0]["w"] < meta["pages"][0]["h"] and meta["pages"][4]["w"] > meta["pages"][4]["h"],
        "第 1 页纵向、第 5 页横向的页面尺寸进了 review.json",
    )
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto((d / "index.html").as_uri())
    banner = page.inner_text("#docxBanner")
    ok(
        "按 Word 保存的分页显示" in banner and "与文档记录的 5 页一致" in banner,
        "横幅标明按 Word 分页显示且与文档记录一致（verified）",
    )
    ok("回写 DOCX" in banner and "只读结构" in banner, "横幅说明支持的纯文字可回写，且保留只读结构限制")
    ok(page.locator("#jump option").count() == 5, "页码选择器列出 5 页")
    first = page.locator("#host section.page").first.bounding_box()
    ok(
        first and first["width"] < first["height"],
        "A4 纵向页按原比例显示，无横向拉伸（%.0f×%.0f）" % (first["width"], first["height"]),
    )
    stage_text = page.evaluate(f"() => {STAGE}.textContent")
    ok(
        "第 1 页 / 共 5 页" in stage_text and "合成示例 · 仅供测试" in stage_text,
        "页脚 PAGE / NUMPAGES 按实际页码，页眉按页显示",
    )
    ok("关键条款已用黄色高亮" in stage_text and "删除线文字" in stage_text, "高亮与删除线的文字可辨认")
    page.click("#docxDetails summary")
    limits = page.inner_text("#docxList")
    ok(
        all(word in limits for word in ("原生修订", "Word 批注", "文本框", "域")),
        "限制清单列出原生修订、Word 批注、文本框与域",
    )
    first_para = page.evaluate(f"""() => {{
        const d = {STAGE}.querySelector('section.page [data-docx-p]');
        return {{n: +d.dataset.docxP, pid: d.dataset.docxPid || null, digest: d.dataset.docxD,
                 text: docxTextNodes(d).map(t => t.data).join('')}};
    }}""")
    drag_select(page, page.locator("#host section.page [data-docx-p]").first)
    ok(page.is_visible("#selbar"), "DOCX 正文文字可选择，拖选弹出操作条")
    page.click("#selbar [data-sel='delete']")
    ok(
        wait_toast(page, "已记下：删除这段", condition="普通段快捷删除的提示出现")
        and "校验定位并回写" in page.inner_text("#toast"),
        "普通段快捷删除照常记录，提示交给 Agent 后校验定位并回写",
    )
    go_page(page, 3)
    page3 = page.evaluate(f"() => {STAGE}.textContent")
    ok("货到付款" in page3 and "验收合格后三十日内付款" in page3, "原生修订的删除与插入文字都保留")
    revision = page.locator("#host [data-docx-ro*='revision']").first
    revision.scroll_into_view_if_needed()  # 修订段在续表之下，先滚进视口再拖选
    drag_select(page, revision)
    ok(page.is_visible("#selbar"), "修订段同样可以选择")
    page.click("#selbar [data-sel='delete']")
    ok(
        wait_toast(page, "不能自动回写", condition="只读结构的提示出现") and "原生修订" in page.inner_text("#toast"),
        "选中原生修订时快捷删除提示涉及原生修订、不能自动回写",
    )
    notes = page.evaluate("() => JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    dels = [n for n in notes if (n.get("edit") or {}).get("op") == "delete"]
    ok(len(dels) == 2 and all(n.get("quote") for n in dels), "两条快捷删除都记成批注并带选中文本（file:// 存本地存储）")
    # #136：引用选区写入段落定位（paraId、序号、摘要、段落内字符偏移），指纹与 review.json 一致
    quoted = dels[0].get("docx") or {}
    ok(
        quoted.get("v") == 1
        and quoted.get("kind") == "quote"
        and quoted.get("via") == "selection"
        and quoted.get("fp") == meta["docx"]["fingerprint"],
        "引用批注带 docx 定位 v1：来源为浏览器选区，指纹等于 review.json 记录的源文件指纹",
    )
    ok(
        quoted.get("para") == {"id": first_para["pid"], "n": first_para["n"], "digest": first_para["digest"]},
        "引用批注定位到所选段落（paraId、段落序号、文本摘要与页面一致）",
    )
    picked = "".join(first_para["text"][quoted.get("start", 0) : quoted.get("end", 0)].split())
    ok(
        picked and "".join(dels[0]["quote"].split()).startswith(picked[:280]) and isinstance(quoted.get("run"), int),
        "字符偏移切出的段落文字就是引用的文字，并带文字运行序号作提示",
    )
    fallback = page.evaluate(f"""() => {{
        const d = [...{STAGE}.querySelectorAll('[data-docx-p][data-docx-d]')].find(x => x.textContent.trim().length > 12);
        const text = docxTextNodes(d).map(t => t.data).join('').trim();
        return {{hit: docxFromText(text), n: +d.dataset.docxP, none: docxFromText('这段文字不在本页 zqxj')}};
    }}""")
    ok(
        fallback["hit"]
        and fallback["hit"]["via"] == "text"
        and fallback["hit"]["para"]["n"] == fallback["n"]
        and fallback["none"] is None,
        "拿不到 Shadow DOM 选区时按文本唯一匹配反查段落并记下来源；本页找不到的文字不写定位",
    )
    readonly_fallback = page.evaluate(f"""() => {{
        const d = {STAGE}.querySelector('[data-docx-p][data-docx-ro*="revision"]');
        const original = sr.getSelection;
        try {{ sr.getSelection = () => null; return docxReadonly(docxTextNodes(d).map(t => t.data).join('')); }}
        finally {{ if (original) sr.getSelection = original; else delete sr.getSelection; }}
    }}""")
    ok("revision" in readonly_fallback, "拿不到 Shadow DOM 选区时，文本反查仍提示原生修订不能回写")
    add_note(page, "DOCX 页点标注", pin=(0.5, 0.1))
    page.click('[data-act="pin"]')  # 框选区域：进入标注模式后按住拖出一块（拖出 6px 以上才算框）
    box = page.locator("#slide").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.18)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.55, box["y"] + box["height"] * 0.28, steps=4)
    page.mouse.up()
    page.fill("#ntext", "DOCX 页框选区域")
    page.click("[data-act='add']")
    ok(
        wait_until(
            lambda: "DOCX 页框选区域" in page.inner_text("#nlist"), page, 5, condition="区域标注卡片出现在列表里"
        )
        and page.locator("#host .ae-region").count() >= 1,
        "框选区域标注落在 DOCX 页上并记成批注",
    )
    marked = {
        n["text"]: n.get("docx") or {}
        for n in page.evaluate("() => JSON.parse(localStorage.getItem('ae.' + RID + '.notes'))")
    }
    page_paras = set(page.evaluate(f"() => [...{STAGE}.querySelectorAll('[data-docx-p]')].map(d => +d.dataset.docxP)"))
    pin_a, region_a = marked.get("DOCX 页点标注", {}), marked.get("DOCX 页框选区域", {})
    ok(
        pin_a.get("kind") == "pin" and pin_a.get("via") == "point" and pin_a.get("para", {}).get("n") in page_paras,
        "点标注定位到落点所在的段落",
    )
    ok(
        region_a.get("kind") == "region"
        and region_a.get("para", {}).get("n") in page_paras
        and region_a.get("endPara", region_a.get("para"))["n"] >= region_a["para"]["n"],
        "框选定位到框内的段落（首段到末段）",
    )
    page.reload()
    texts = page.inner_text("#nlist")
    ok("DOCX 页点标注" in texts and "DOCX 页框选区域" in texts, "file:// 刷新后 DOCX 页上的点标注与框选区域仍在")
    go_page(page, 5)
    fifth = page.locator("#host section.page").first.bounding_box()
    ok(
        fifth and fifth["width"] > fifth["height"],
        "横向附件页按原比例显示（%.0f×%.0f）" % (fifth["width"], fifth["height"]),
    )
    imported = [
        {
            "id": f"docx-import-{n}",
            "page": 1,
            "target": "报告",
            "text": "同文异段批注",
            "quote": "重复段",
            "docx": {
                "v": 1,
                "kind": "quote",
                "via": "selection",
                "para": {"id": None, "n": n, "digest": "0123456789ab"},
                "start": 0,
                "end": 3,
            },
        }
        for n in (0, 1)
    ]
    page.click("#notesBtn")
    page.click("#openImp")
    page.fill("#impText", json.dumps({"reviewId": meta["reviewId"], "notes": imported}, ensure_ascii=False))
    page.click("#doImp")
    ok(
        wait_until(
            lambda: (
                page.evaluate(
                    "() => JSON.parse(localStorage.getItem('ae.' + RID + '.notes')).filter(n => n.text === '同文异段批注').length"
                )
                == 2
            ),
            page,
            5,
            condition="两个不同段落的同文批注均导入本地存储",
        ),
        "DOCX 同文异段批注在 file:// 导入时不会互相去重",
    )
    # #137：同段内跨过非 w:t 结构时，页面和回写命令一样明确拒绝自动回写。
    nd = tmp / "docx_nontext"
    nd.mkdir()
    tokens = ("<w:tab/>", "<w:br/>", "<w:noBreakHyphen/>", "<w:softHyphen/>", '<w:sym w:char="0041"/>')
    paragraphs = "".join(
        f"<w:p><w:r><w:t>选区{k}开始</w:t>{token}<w:t>末尾{k}</w:t></w:r></w:p>" for k, token in enumerate(tokens)
    )
    build(nd, ms.package(nd / "nontext.docx", ms.body_xml(paragraphs)), None)
    page.goto((nd / "index.html").as_uri())
    for k, token in enumerate(tokens):
        target = page.locator("#host [data-docx-p]").nth(k)
        # 本场景须跨过结构两侧的正文；通用 drag_select 仅沿第一行拖动，碰到 br 会漏掉末行。
        target.scroll_into_view_if_needed()
        points = target.evaluate("""d => {
            const nodes = docxTextNodes(d), r = document.createRange();
            r.selectNodeContents(nodes[0]);
            const first = r.getClientRects()[0];
            r.selectNodeContents(nodes[nodes.length - 1]);
            const rects = r.getClientRects(), last = rects[rects.length - 1];
            return {start: [first.left + 1, first.top + first.height / 2],
                    end: [last.right - 1, last.top + last.height / 2]};
        }""")
        page.mouse.move(*points["start"])
        page.mouse.down()
        page.mouse.move(*points["end"], steps=8)
        page.mouse.up()
        ok(
            target.evaluate(
                """(d, k) => !!sel && sel.text.includes(`选区${k}开始`)
            && sel.text.includes(`末尾${k}`) && sel.docx?.start === 0
            && sel.docx.end === cpLen(docxTextNodes(d).map(t => t.data).join(''))""",
                k,
            ),
            f"跨 {token} 的真实拖选覆盖前后正文及完整字符范围",
        )
        page.click("#selbar [data-sel='delete']")
        ok(
            wait_toast(page, "不能自动回写", condition="非文本结构的快捷修改限制提示出现")
            and "制表符、符号或换行结构" in page.inner_text("#toast"),
            f"跨 {token} 的快捷删除说明不能自动回写",
        )
        fallback_reason = page.evaluate(f"""() => {{
            const d = [...{STAGE}.querySelectorAll('[data-docx-p]')][{k}], original = sr.getSelection;
            try {{ sr.getSelection = () => null; return docxReadonly(docxTextNodes(d).map(t => t.data).join('')); }}
            finally {{ if (original) sr.getSelection = original; else delete sr.getSelection; }}
        }}""")
        ok("nonText" in fallback_reason, f"跨 {token} 的文本反查同样识别不能回写的结构")
    ctx.close()
    # #136 服务模式：定位落盘；旧服务（不声明 docx 特性）时阻断写入
    sd = tmp / "docx_server"
    sd.mkdir()
    build(sd, ms.build_docx(sd / "sample.docx"), None)
    port = free_port()
    server = start_server(sd, port)
    sctx = browser.new_context()
    try:
        base = f"http://127.0.0.1:{port}/"
        spage = sctx.new_page()
        spage.goto(base)
        ok("docx" in spage.request.get(base + "api/notes").json()["features"], "服务声明 docx 特性")
        drag_select(spage, spage.locator("#host section.page [data-docx-p]").first)
        spage.click("#selbar [data-sel='delete']")
        ok(
            wait_until(
                lambda: any((n.get("docx") or {}).get("kind") == "quote" for n in disk_notes(sd)),
                spage,
                8,
                condition="带 docx 定位的批注写进 notes.json",
            ),
            "服务模式下引用批注的 docx 定位落盘",
        )
        ok(spage.locator("#docxBlock").is_hidden(), "新版服务下不显示阻断提示")
        drag_select(spage, spage.locator("#host section.page [data-docx-p]").first)
        spage.click("#selbar [data-sel='comment']")
        spage.fill("#ntext", "X" * 20001)
        spage.click("[data-act='add']")
        ok(
            wait_until(
                lambda: len(spage.input_value("#ntext")) == 20001 and "20000" in spage.inner_text("#toast"),
                spage,
                8,
                condition="超长引用批注被服务拒绝并恢复输入",
            ),
            "服务拒绝超长引用批注后保留原输入",
        )
        spage.fill("#ntext", "缩短后重试引用")
        spage.click("[data-act='add']")
        ok(
            wait_until(
                lambda: any(
                    n["text"] == "缩短后重试引用" and (n.get("docx") or {}).get("kind") == "quote"
                    for n in disk_notes(sd)
                ),
                spage,
                8,
                condition="引用批注重试后仍带 DOCX 定位",
            ),
            "保存被拒后修改正文重试仍保留原段落定位",
        )
        # 合成待定稿批次，验证顶栏处理记录中的直接写入口同样受旧服务阻断。
        seed = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import notes_store as store
d = Path(sys.argv[2])
seq = store.handoff_submit(d, '', target='review')[1]['seq']
store.handoff_claim(d, seq=seq)
for note in store.load(d)['notes']:
    store.set_status(d, note['id'], 'resolved', by='Synthetic', resolution='Synthetic change')
store.handoff_done(d, seq=seq)
"""
        subprocess.run([sys.executable, "-c", seed, str(SCRIPTS), str(sd)], check=True, capture_output=True)
        old = sctx.new_page()

        def legacy(route):
            response = route.fetch()
            doc = response.json()
            doc["features"] = [feature for feature in doc.get("features", []) if feature != "docx"]
            route.fulfill(response=response, json=doc)

        old.route("**/api/notes", legacy)
        old.goto(base)
        ok(
            wait_dom(old, "() => !document.getElementById('docxBlock').hidden", 8)
            and "旧版本" in old.inner_text("#docxBlock"),
            "旧版服务不认 docx 字段时显示阻断提示",
        )
        before = len(disk_notes(sd))
        drag_select(old, old.locator("#host section.page [data-docx-p]").nth(1))
        ok(
            wait_toast(old, "不能写入", condition="阻断提示出现") and not old.is_visible("#selbar"),
            "阻断期间选中文字不弹操作条，提示不能写入",
        )
        ok(
            old.evaluate("() => document.getElementById('bottomPanel').inert") and len(disk_notes(sd)) == before,
            "阻断期间批注面板不可操作，notes.json 没有新增",
        )
        posts = []
        old.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
        old.click("#historyBtn")
        old.locator("#currentTaskToggle").check()
        old.locator('[data-bfinal="1"]').wait_for(state="visible")
        old.once("dialog", lambda dialog: dialog.accept())
        old.click('[data-bfinal="1"]')
        ok(
            wait_toast(old, "不能写入", condition="处理记录定稿操作也显示旧服务阻断")
            and not any(url.endswith("/api/handoff/finalize") for url in posts)
            and all(n["status"] == "drafted" for n in disk_notes(sd)),
            "旧服务阻断顶栏处理记录的直接写接口",
        )
        old.locator("#batches [data-close]").click()

        receiver = wakeup.bind_wait(sd, "Codex", "synthetic-word-receiver")
        manifest = json.loads((sd / "review.json").read_text(encoding="utf-8"))
        passage = {
            "n": first_para["n"],
            "paraId": first_para["pid"],
            "digest": hashlib.sha256(first_para["text"].encode()).hexdigest(),
            "original": first_para["text"],
            "current": first_para["text"],
            "revisions": [],
            "threads": [],
        }
        private_message = "只给接收会话的合成附言"
        seq = word_context.submit(
            sd,
            receiver["bindingId"],
            manifest["docx"]["fingerprint"],
            [passage],
            "word-browser-history",
            lambda: None,
            message=private_message,
        )
        notes_store.handoff_claim(sd, seq=seq)
        explanation = "合成 Word 说明：保持原文，统一标题格式。"
        word_context.return_suggestions(sd, seq, {"summary": explanation}, "Codex", "synthetic-word-receiver")
        spage.click("#historyBtn")
        received = wait_batches(spage, f"第 {seq} 批", condition="浏览器处理记录读到交回的 Word 批次")
        if received:
            spage.locator("#currentTaskToggle").check()
        ok(
            received
            and explanation in spage.inner_text("#batchList")
            and private_message not in spage.inner_text("#batchList"),
            "浏览器处理记录显示 Word 批次的 Agent 说明，隐藏附言",
        )

        old.once("dialog", lambda dialog: dialog.accept())
        old.click("header #stopReviewBtn")
        ok(
            wait_until(lambda: server.poll() is not None, old, 8, condition="旧服务仍能通过恢复入口停止")
            and any(url.endswith("/api/server/stop") for url in posts),
            "旧服务阻断内容写入时仍允许停止服务以便升级",
        )
        old.close()
    finally:
        sctx.close()
        stop(server)


def generated_draft_checks(browser, tmp: Path):
    """场景 generated-draft-loop：默认范式初稿闭环（详见 e2e_scenarios 注册表）。

    确定性的产品流程验证：安装副本的公开核验入口放行初稿、对照页接受带基础
    样式的产物、批注在页序调整后按稳定页面键找回。不冒充实际模型的生成质量
    评测（那由 evals/ 的技能评测覆盖）。
    """
    installed = tmp / "installed-skills" / "annotation-everything"
    env = {**os.environ, "CLAUDE_SKILLS_DIR": str(installed.parent)}
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    case = tmp / "draft-case"
    case.mkdir(parents=True)

    base_css = (scripts.parent / "references" / "report-base.css").read_text(encoding="utf-8")
    head_html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>季度经营回顾初稿</title><style>" + base_css + "</style></head><body>"
    )
    sec_sum = (
        '<section class="page" data-page="1" data-key="sum" id="page-sum">'
        '<h2>结论：收入同比增长 12%</h2><p class="ae-kpi">+12%</p>'
        "<p>新开 3 家门店贡献主要增量。</p>"
        '<p class="ae-source">materials/q3-notes.md 第 2 节</p></section>'
    )
    sec_rev = (
        '<section class="page" data-page="2" data-key="rev" id="page-rev">'
        "<h2>收入结构</h2>"
        "<table><tr><th>渠道</th><th>上季</th><th>本季</th></tr>"
        "<tr><td>堂食</td><td>66%</td><td>62%</td></tr>"
        "<tr><td>外卖</td><td>34%</td><td>38%</td></tr></table></section>"
    )
    sec_next = (
        '<section class="page" data-page="3" data-key="next" id="page-next">'
        "<h2>下一步</h2><p>两件事。</p>"
        '<p class="ae-gap">十月周报缺失，待补充后复核结论。</p></section>'
    )
    tail_html = "</body></html>"
    script_md = (
        "# 讲稿：季度经营回顾初稿\n\n"
        "### 第 1 页｜结论\n**讲法**：\n先说结论：收入同比增长 12%。\n"
        "### 第 2 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n"
        "### 第 3 页｜下一步\n**讲法**：\n两件事。\n"
    )
    report, script = case / "report.html", case / "script.md"
    report.write_text(head_html + sec_sum + sec_rev + sec_next + tail_html, encoding="utf-8")
    script.write_text(script_md, encoding="utf-8")
    source = case / "materials" / "q3-notes.md"
    source.parent.mkdir()
    source.write_text(
        "# 三季度笔记\n\n## 1. 渠道\n上季堂食、外卖占比 66%、34%，本季 62%、38%。\n"
        "## 2. 收入\n本季收入 112 万元，上年同期 100 万元。新开 3 家门店贡献主要增量。\n",
        encoding="utf-8",
    )

    def sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    record = {
        "schema": "ae-report-record/1",
        "generatedAt": "2026-11-02T09:00:00+08:00",
        "request": {
            "purpose": "季度经营汇报",
            "audience": "管理层",
            "coreQuestions": ["收入为什么增长"],
            "length": "3 页",
            "script": "yes",
        },
        "sources": [
            {"path": "materials/q3-notes.md", "status": "read", "coverage": "全文", "sha256": sha(source), "note": ""}
        ],
        "method": {"kind": "builtin", "name": "annotation-everything 内置范式", "version": "0.9.0", "unavailable": []},
        "links": {
            "report": "report.html",
            "script": "script.md",
            "sha256": {"report": sha(report), "script": sha(script)},
            "sourceNote": "materials/q3-notes.md",
        },
        "findings": [
            {
                "claim": "收入同比增长 12%",
                "type": "calculation",
                "sources": ["materials/q3-notes.md"],
                "pages": ["sum"],
                "calculation": {"op": "percent-change", "inputs": {"a": 100, "b": 112}, "expected": 12},
                "note": "口径：对上年同期",
            }
        ],
        "gaps": ["十月周报缺失"],
        "openItems": [{"item": "提价幅度待定", "blocking": False}],
        "checks": [
            {"id": "content.requirements", "kind": "content", "status": "not_run", "scope": "全部需求", "note": ""},
            {"id": "visual.pages", "kind": "visual", "status": "not_run", "scope": "全部 3 页", "note": ""},
        ],
        "verdict": {"draftComplete": True, "deliverable": None},
    }
    record_path = case / "report-record.json"
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def cli(tool, *args, expect=0):
        done = subprocess.run(
            [sys.executable, str(scripts / tool), *map(str, args)], env=env, capture_output=True, text=True, timeout=60
        )
        if expect is not None:
            assert done.returncode == expect, (
                f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
            )
        return done

    # 公开核验入口：初稿通过，可交付未被支持（内容与视觉核验未执行）
    def check_draft():
        return json.loads(
            cli(
                "report_check.py",
                str(report),
                "--script",
                str(script),
                "--record",
                str(record_path),
                "--locale",
                "zh-CN",
                "--json",
            ).stdout
        )

    initial = check_draft()["record"]
    ok(initial["fresh"] is False, "仅有文件摘要不能冒充已核验的输入版本")
    inputs = initial["currentInputs"]
    ok(inputs["sources"].get("materials/q3-notes.md") == sha(source), "初稿材料摘要来自实际合成文件")
    # 只登记本次初稿所用的输入版本，内容和视觉项仍未执行。
    record["verifiedInputs"] = inputs
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    checked = check_draft()
    ok(checked["schema"] == "ae-report-check/1", "核验入口输出 ae-report-check/1 结构化结果")
    ok(checked["verdict"]["draftComplete"] is True, "初稿生成判定为完成")
    ok(checked["verdict"]["deliverable"] is False, "未执行内容与视觉核验时不支持可交付")
    ok(
        checked["coverage"]["content"] == "not_run" and checked["coverage"]["visual"] == "not_run",
        "覆盖情况如实显示未执行",
    )
    ok(checked["record"]["fresh"] is True, "记录与当前产物对应（新鲜度通过）")

    review = case / "q3-review"
    cli(
        "build_viewer.py",
        "--report",
        str(report),
        "--script",
        str(script),
        "--out",
        str(review),
        "--name",
        "季度回顾初稿",
        "--no-scan-skills",
    )
    rid_before = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="对照页进入服务模式")
        page_count = page.locator("#jump option").count()
        ok(page_count == 3, f"带基础样式的三页报告进入对照页（{page_count} 页）")
        colors = page.evaluate(
            "() => { const r = document.getElementById('host').shadowRoot;"
            "  const h = r.querySelector('.page h1, .page h2');"
            "  const k = r.querySelector('.ae-kpi');"
            "  return [getComputedStyle(h).color, k ? getComputedStyle(k).color : null]; }"
        )
        ok(colors[0] == "rgb(31, 41, 51)", f"基础样式正文色生效（{colors[0]}）")
        ok(colors[1] == "rgb(154, 52, 18)", f"基础样式 KPI 强调色生效（{colors[1]}）")
        go_page(page, 2)
        go_page(page, 3)
        ok(
            page.evaluate(
                "() => { const r = document.getElementById('host').shadowRoot;"
                "  return Boolean(r.querySelector('.ae-gap')); }"
            ),
            "缺口标记随报告进入页面",
        )
        go_page(page, 2)
        annotation = "外卖占比的数字加同比说明"
        add_note(page, annotation, pin=(0.5, 0.4))
        ok(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "批注自动落盘")
        ok(disk_notes(review)[0]["key"] == "rev" and disk_notes(review)[0]["page"] == 2, "批注关联稳定页面键 rev")
    finally:
        stop(server)
        ctx.close()

    # 页序调整（next 提到第 2 页，rev 退到第 3 页）后重建：真实改稿按新页序重写报告文档
    # （data-page 跟着新位置更新），讲稿同步；批注按 key 找回，审阅标识不变
    sec_next_2 = sec_next.replace('data-page="3"', 'data-page="2"')
    sec_rev_3 = sec_rev.replace('data-page="2"', 'data-page="3"')
    report.write_text(head_html + sec_sum + sec_next_2 + sec_rev_3 + tail_html, encoding="utf-8")
    reordered_script = script_md.replace(
        "### 第 2 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n### 第 3 页｜下一步\n**讲法**：\n两件事。\n",
        "### 第 2 页｜下一步\n**讲法**：\n两件事。\n### 第 3 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n",
    )
    script.write_text(reordered_script, encoding="utf-8")
    cli("build_viewer.py", "--rebuild", str(review))
    rid_after = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
    ok(rid_after == rid_before, "重建后审阅标识不变")
    note = disk_notes(review)[0]
    ok(note["key"] == "rev" and note["page"] == 3, f"批注按页面键校正到新页码（key={note['key']} page={note['page']}）")

    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="重建后的对照页再次进入服务模式")
        go_page(page, 3)  # 批注列表按当前页过滤：翻到批注所在的新页码
        ok(
            wait_until(lambda: annotation in page.locator("#nlist").inner_text(), page, 5),
            "重建后批注卡片可见且内容完整",
        )
    finally:
        stop(server)
        ctx.close()


def measure_report_views(viewer, report, count=3):
    """合成页的浏览器证据仅检查渲染与溢出。实际交付仍须逐页看图。"""
    standalone = viewer.context.new_page()
    evidence = []
    try:
        standalone.goto(report.resolve().as_uri())
        for n in range(1, count + 1):
            go_page(viewer, n)
            views = {}
            problems = []
            for env, tab, selector in (
                ("html", standalone, f'section.page[data-page="{n}"]'),
                ("viewer", viewer, "#host section.page"),
            ):
                section = tab.locator(selector)
                tab.evaluate("() => document.fonts.ready")
                image = section.screenshot()
                m = section.evaluate("""s=>({w:s.clientWidth,h:s.clientHeight,sw:s.scrollWidth,sh:s.scrollHeight})""")
                issues = []
                if m["sw"] > m["w"] or m["sh"] > m["h"]:
                    issues.append(f"{env} 画布溢出 {m['sw']}×{m['sh']}")
                problems.extend(issues)
                views[env] = {
                    "viewport": f"{m['w']}x{m['h']}",
                    "rendered": m["w"] > 0 and m["h"] > 0,
                    "checked": True,
                    "issues": issues,
                    "sha256": hashlib.sha256(image).hexdigest(),
                }
            evidence.append({"page": n, "checked": True, "issues": problems, "views": views})
    finally:
        standalone.close()
    return evidence


def report_verdict_checks(browser, tmp: Path):
    """场景 report-verdict-loop：结构与视觉核验的可交付判定（详见 e2e_scenarios 注册表）。

    视觉逐页检查由本场景里的真实渲染执行：逐页测量画布溢出，把测量结果作为
    逐页证据写进核验记录，再由安装副本的核验入口做确定规则判定。正确产物
    （程序+内容+结构+视觉全部 covered）支持「报告可交付」；故障产物——如实
    登记的溢出、或声明逐页通过却缺页覆盖——不能通过整体交付验收。判定离线
    完成：不落批注、不触发复核或定稿，报告仍在对照页可审阅。不冒充实际模型
    的生成质量评测（那由 evals/ 覆盖）。
    """
    installed = tmp / "installed-skills" / "annotation-everything"
    env = {**os.environ, "CLAUDE_SKILLS_DIR": str(installed.parent)}
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    base_css = (scripts.parent / "references" / "report-base.css").read_text(encoding="utf-8")
    head = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>交付判定场景（合成）</title><style>" + base_css + "</style></head><body>"
    )

    def section(n, key, title, body):
        return (
            f'<section class="page" data-page="{n}" data-key="{key}" id="page-{key}"><h2>{title}</h2>{body}</section>'
        )

    script_md = (
        "# 讲稿：交付判定场景（合成）\n\n"
        "### 第 1 页｜结论\n**讲法**：\n先说结论：收入同比增长 12%。\n"
        "### 第 2 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n"
        "### 第 3 页｜下一步\n**讲法**：\n两件事。\n"
    )
    material_text = (
        "# 三季度笔记\n\n## §1 收入\n2025 年三季度收入 112 万元，上年同期 100 万元。\n"
        "## §2 变动与结构\n新开 3 家门店贡献主要增量。堂食占比由上季 66% 降至 62%，"
        "外卖占比由 34% 升至 38%。咖啡豆成本上升 9%。\n"
    )

    def sha_text(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def sha_file(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def write_case(name: str, report: str) -> dict:
        d = tmp / name
        (d / "materials").mkdir(parents=True)
        paths = {
            "dir": d,
            "report": d / "report.html",
            "script": d / "script.md",
            "material": d / "materials" / "q3-notes.md",
        }
        paths["report"].write_text(head + report + "</body></html>", encoding="utf-8")
        paths["script"].write_text(script_md, encoding="utf-8")
        paths["material"].write_text(material_text, encoding="utf-8")
        return paths

    def record_for(paths: dict, *, visual: dict, declared=None) -> dict:
        """除视觉项外全部齐备的可交付形态记录；视觉项与交付声明由调用方给定。"""
        return {
            "schema": "ae-report-record/1",
            "generatedAt": "2026-11-02T09:00:00+08:00",
            "request": {
                "purpose": "季度经营汇报",
                "audience": "管理层",
                "coreQuestions": ["三季度收入为什么增长"],
                "length": "3 页",
                "script": "yes",
            },
            "sources": [
                {
                    "path": "materials/q3-notes.md",
                    "status": "read",
                    "coverage": "全文",
                    "sha256": sha_text(material_text),
                    "note": "",
                }
            ],
            "method": {
                "kind": "builtin",
                "name": "annotation-everything 内置范式",
                "version": "0.9.0",
                "unavailable": [],
            },
            "links": {
                "report": "report.html",
                "script": "script.md",
                "sha256": {"report": sha_file(paths["report"]), "script": sha_file(paths["script"])},
                "sourceNote": "materials/q3-notes.md 及同目录讲稿",
            },
            "findings": [
                {
                    "claim": "三季度收入同比增长 12%",
                    "type": "calculation",
                    "sources": ["materials/q3-notes.md"],
                    "pages": ["sum"],
                    "refs": [
                        {
                            "path": "materials/q3-notes.md",
                            "locator": "§1 收入",
                            "quote": "上年同期 100 万元",
                            "found": True,
                        }
                    ],
                    "support": "supported",
                    "basis": "对比材料两期收入原文，并按声明输入复算 percent-change",
                    "calculation": {
                        "op": "percent-change",
                        "inputs": {"a": 100, "b": 112},
                        "expected": 12,
                        "unit": "万元",
                        "period": "2025Q3 对 2024Q3",
                        "definition": "对上年同期收入的增长百分比",
                        "inputLocations": {
                            "a": "materials/q3-notes.md §1：上年同期 100 万元",
                            "b": "materials/q3-notes.md §1：三季度收入 112 万元",
                        },
                    },
                    "note": "收入 112 对上年 100",
                }
            ],
            "gaps": ["十月周报缺失"],
            "checks": (
                [
                    {
                        "id": cid,
                        "kind": "content",
                        "status": "pass",
                        "scope": "全部",
                        "note": "真实渲染核验场景的合成声明",
                    }
                    for cid in (
                        "content.requirements",
                        "content.claims",
                        "content.fact-vs-inference",
                        "content.units-dates",
                        "content.numbers-charts",
                        "content.cross-page",
                        "content.script-consistency",
                        "content.open-questions",
                    )
                ]
                + [
                    {
                        "id": cid,
                        "kind": "structure",
                        "status": "pass",
                        "scope": "全部页",
                        "note": "真实渲染核验场景的合成声明",
                    }
                    for cid in (
                        "structure.flow",
                        "structure.headings",
                        "structure.claim-support",
                        "structure.dup-gaps",
                        "structure.length",
                    )
                ]
                + [visual]
            ),
            "openItems": [{"item": "提价幅度待定", "blocking": False}],
            "verdict": {"draftComplete": True, "deliverable": declared},
        }

    def cli(tool, *args, expect=0):
        done = subprocess.run(
            [sys.executable, str(scripts / tool), *map(str, args)], env=env, capture_output=True, text=True, timeout=60
        )
        if expect is not None:
            assert done.returncode == expect, (
                f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
            )
        return done

    # ── 正确产物：渲染测量无溢出 → 证据写进记录 → 可交付判定成立 ──
    good_body = "".join(
        [
            section(
                1,
                "sum",
                "结论：收入同比增长 12%",
                '<p class="ae-kpi">+12%</p><p>新开 3 家门店贡献主要增量。</p>'
                '<p class="ae-source">materials/q3-notes.md 第 2 节</p>',
            ),
            section(
                2,
                "rev",
                "收入结构",
                "<table><tr><th>渠道</th><th>上季</th><th>本季</th></tr>"
                "<tr><td>堂食</td><td>66%</td><td>62%</td></tr>"
                "<tr><td>外卖</td><td>34%</td><td>38%</td></tr></table>",
            ),
            section(3, "next", "下一步", '<p>两件事。</p><p class="ae-gap">十月周报缺失，待补充后复核结论。</p>'),
        ]
    )
    good = write_case("verdict-good", good_body)
    review = good["dir"] / "q3-review"
    cli(
        "build_viewer.py",
        "--report",
        str(good["report"]),
        "--script",
        str(good["script"]),
        "--out",
        str(review),
        "--name",
        "交付判定正确产物",
        "--no-scan-skills",
    )
    rid_before = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="正确产物对照页进入服务模式")
        ok(page.locator("#jump option").count() == 3, "正确产物三页进入对照页")
        evidence = measure_report_views(page, good["report"])
        ok(all(not e["issues"] for e in evidence), f"真实渲染逐页测量：正确产物无溢出（{evidence}）")
    finally:
        stop(server)
        ctx.close()
    visual_pass = {
        "id": "visual.pages",
        "kind": "visual",
        "status": "pass",
        "scope": "全部 3 页（1280×720 实际渲染，逐页测量）",
        "note": "逐页渲染检查",
        "pages": evidence,
    }
    record_path = good["dir"] / "report-record.json"
    record_path.write_text(
        json.dumps(record_for(good, visual=visual_pass, declared=True), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    bind_verified_inputs({"report": good["report"], "script": good["script"], "record": record_path})
    checked = json.loads(
        cli(
            "report_check.py",
            str(good["report"]),
            "--script",
            str(good["script"]),
            "--record",
            str(record_path),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(checked["verdict"]["deliverable"] is True, "程序、内容、结构、视觉全部 covered 时报告可交付判定成立")
    ok(
        checked["coverage"] == {"content": "covered", "structure": "covered", "visual": "covered"},
        f"三类覆盖全部 covered（{checked['coverage']}）",
    )
    ok(checked["verdict"]["draftComplete"] is True, "初稿与可交付分别输出（初稿完成）")
    ok(disk_notes(review) == [], "核验判定不落批注")
    rid_after = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
    ok(rid_after == rid_before, "核验判定不改变审阅标识，不触发复核或定稿")
    # 判定之后审阅照常：批注仍能落盘
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="判定后对照页仍进入服务模式")
        add_note(page, "外卖占比的数字加同比说明", pin=(0.5, 0.4))
        ok(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "判定之后批注照常落盘，审阅不受影响")
    finally:
        stop(server)
        ctx.close()

    # ── 故障产物：第 3 页 1600px 宽块真实溢出 ──
    wide = (
        '<div style="width:1600px"><table>'
        "<tr><th>项目</th><th>数值</th></tr><tr><td>咖啡豆成本</td><td>+9%</td></tr>"
        "</table></div>"
    )
    faulty_body = "".join(
        [
            section(1, "sum", "结论：收入同比增长 12%", '<p class="ae-kpi">+12%</p><p>新开 3 家门店贡献主要增量。</p>'),
            section(2, "rev", "收入结构", "<p>外卖占比 38%。</p>"),
            section(3, "next", "下一步", "<p>两件事。</p>" + wide),
        ]
    )
    faulty = write_case("verdict-faulty", faulty_body)
    faulty_review = faulty["dir"] / "q3-review"
    cli(
        "build_viewer.py",
        "--report",
        str(faulty["report"]),
        "--script",
        str(faulty["script"]),
        "--out",
        str(faulty_review),
        "--name",
        "交付判定故障产物",
        "--no-scan-skills",
    )
    port = free_port()
    server = start_server(faulty_review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="故障产物对照页进入服务模式")
        evidence = measure_report_views(page, faulty["report"])
        overflow_pages = [e["page"] for e in evidence if e["issues"]]
        ok(overflow_pages == [3], f"真实渲染逐页测量：只有第 3 页溢出（{overflow_pages}）")
    finally:
        stop(server)
        ctx.close()
    # 如实登记溢出：声明与证据一致（程序检查通过），但视觉覆盖 uncovered，
    # 「程序检查通过」不代替视觉检查通过，可交付被挡下
    visual_fail = {
        "id": "visual.pages",
        "kind": "visual",
        "status": "fail",
        "scope": "全部 3 页（1280×720 实际渲染，逐页测量）",
        "note": "逐页渲染检查，第 3 页溢出",
        "pages": evidence,
    }
    record_path = faulty["dir"] / "report-record.json"
    record_path.write_text(
        json.dumps(record_for(faulty, visual=visual_fail, declared=False), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    checked = json.loads(
        cli(
            "report_check.py",
            str(faulty["report"]),
            "--script",
            str(faulty["script"]),
            "--record",
            str(record_path),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(checked["verdict"]["deliverable"] is False, "如实登记的溢出阻止可交付判定（程序检查通过不代替视觉检查通过）")
    ok(checked["coverage"]["visual"] == "uncovered", f"视觉覆盖如实显示未通过（{checked['coverage']['visual']}）")
    ok(checked["verdict"]["draftComplete"] is True, "故障产物的初稿仍可进入审阅")
    # 缺页覆盖反例：声明逐页通过但证据缺第 3 页，判定入口直接判否
    missing = record_for(faulty, visual=visual_fail)
    missing["verdict"] = {"draftComplete": True, "deliverable": True}
    for item in missing["checks"]:
        if item["id"] == "visual.pages":
            item.update(
                {"status": "pass", "note": "声称全部检查通过", "pages": [e for e in evidence if e["page"] in (1, 2)]}
            )
    record_path.write_text(json.dumps(missing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    done = cli(
        "report_check.py",
        str(faulty["report"]),
        "--script",
        str(faulty["script"]),
        "--record",
        str(record_path),
        "--locale",
        "zh-CN",
        "--json",
        expect=1,
    )
    payload = json.loads(done.stdout)
    visual_item = [c for c in payload["checks"] if c["id"] == "record.visual"][0]
    ok(
        visual_item["code"] == "record.visual-coverage" and "3" in visual_item["detail"],
        f"声明逐页通过但缺页覆盖被程序判否（{visual_item['code']}：{visual_item['detail']}）",
    )
    ok(payload["verdict"]["deliverable"] is False, "缺页覆盖的反例不能通过整体交付验收")
    # 故障产物仍在对照页可审阅
    port = free_port()
    server = start_server(faulty_review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="故障产物对照页仍进入服务模式")
        go_page(page, 3)
        ok(True, "故障产物第 3 页在对照页照常渲染审阅")
    finally:
        stop(server)
        ctx.close()


def revision_update_checks(browser, tmp: Path):
    """场景 revision-update-loop：改稿更新核验（详见 e2e_scenarios 注册表）。

    真实公开操作串起一条改稿链：可交付初态 → 改数字（源文件+讲稿同步）→ 旧可
    交付判定失效 → 维护记录（更新哈希、revision 重新核验声明）→ 恢复；来源变动
    → 材料哈希不符 → unverified；只改样式 → 真实渲染重测视觉证据后按范围恢复；
    无法确认影响范围 → 摘要披露待核验范围与原因、可交付被拦；页序调整 → 批注按
    稳定页面键找回、记录引用保持关联。判定用安装副本的核验入口，不落批注。
    """
    installed = tmp / "installed-skills" / "annotation-everything"
    env = {**os.environ, "CLAUDE_SKILLS_DIR": str(installed.parent)}
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    base_css = (scripts.parent / "references" / "report-base.css").read_text(encoding="utf-8")

    def section(n, key, title, body):
        return (
            f'<section class="page" data-page="{n}" data-key="{key}" id="page-{key}"><h2>{title}</h2>{body}</section>'
        )

    material_text = "# 三季度笔记\n\n三季度收入 112 万元，上年同期 100 万元。\n"
    script_md = (
        "# 讲稿：改稿核验场景（合成）\n\n"
        "### 第 1 页｜结论\n**讲法**：\n先说结论：收入同比增长 12%。\n"
        "### 第 2 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n"
        "### 第 3 页｜下一步\n**讲法**：\n两件事。\n"
    )
    case = tmp / "revision-case"
    case.mkdir(parents=True)
    (case / "materials").mkdir()
    report, script, material = case / "report.html", case / "script.md", case / "materials" / "q3-notes.md"
    report_path = report

    def sha_file(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def write_report(body: str, style_extra: str = "") -> None:
        head = (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            "<title>改稿核验场景（合成）</title><style>" + base_css + style_extra + "</style></head><body>"
        )
        report_path.write_text(head + body + "</body></html>", encoding="utf-8")

    def write_body(v12: str = "12%") -> str:
        return "".join(
            [
                section(
                    1,
                    "sum",
                    f"结论：收入同比增长 {v12}",
                    f'<p class="ae-kpi">+{v12}</p><p>新开 3 家门店贡献主要增量。</p>'
                    '<p class="ae-source">materials/q3-notes.md 第 1 节</p>',
                ),
                section(
                    2,
                    "rev",
                    "收入结构",
                    "<table><tr><th>渠道</th><th>本季</th></tr><tr><td>外卖</td><td>38%</td></tr></table>",
                ),
                section(3, "next", "下一步", "<p>两件事。</p>"),
            ]
        )

    material.write_text(material_text, encoding="utf-8")
    script.write_text(script_md, encoding="utf-8")
    write_report(write_body())

    def cli(tool, *args, expect=0):
        done = subprocess.run(
            [sys.executable, str(scripts / tool), *map(str, args)], env=env, capture_output=True, text=True, timeout=60
        )
        if expect is not None:
            assert done.returncode == expect, (
                f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
            )
        return done

    def base_record(record_report_sha: str) -> dict:
        return {
            "schema": "ae-report-record/1",
            "generatedAt": "2026-11-02T09:00:00+08:00",
            "request": {
                "purpose": "季度经营汇报",
                "audience": "管理层",
                "coreQuestions": ["三季度收入为什么增长"],
                "length": "3 页",
                "script": "yes",
            },
            "sources": [
                {
                    "path": "materials/q3-notes.md",
                    "status": "read",
                    "coverage": "全文",
                    "sha256": sha_file(material),
                    "note": "",
                }
            ],
            "method": {
                "kind": "builtin",
                "name": "annotation-everything 内置范式",
                "version": "0.9.0",
                "unavailable": [],
            },
            "links": {
                "report": "report.html",
                "script": "script.md",
                "sha256": {"report": record_report_sha, "script": sha_file(script)},
                "sourceNote": "materials/q3-notes.md 及同目录讲稿",
            },
            "findings": [
                {
                    "claim": "三季度收入同比增长 12%",
                    "type": "calculation",
                    "sources": ["materials/q3-notes.md"],
                    "pages": ["sum"],
                    "refs": [
                        {
                            "path": "materials/q3-notes.md",
                            "locator": "§1 收入",
                            "quote": "上年同期 100 万元",
                            "found": True,
                        }
                    ],
                    "support": "supported",
                    "basis": "对比材料两期收入原文，并按声明输入复算 percent-change",
                    "calculation": {
                        "op": "percent-change",
                        "inputs": {"a": 100, "b": 112},
                        "expected": 12,
                        "unit": "万元",
                        "period": "2025Q3 对 2024Q3",
                        "definition": "对上年同期收入的增长百分比",
                        "inputLocations": {
                            "a": "materials/q3-notes.md §1：上年同期 100 万元",
                            "b": "materials/q3-notes.md §1：三季度收入 112 万元",
                        },
                    },
                    "note": "收入 112 对上年 100",
                }
            ],
            "gaps": [],
            "checks": (
                [
                    {
                        "id": cid,
                        "kind": "content",
                        "status": "pass",
                        "scope": "全部",
                        "note": "真实渲染核验场景的合成声明",
                    }
                    for cid in (
                        "content.requirements",
                        "content.claims",
                        "content.fact-vs-inference",
                        "content.units-dates",
                        "content.numbers-charts",
                        "content.cross-page",
                        "content.script-consistency",
                        "content.open-questions",
                    )
                ]
                + [
                    {
                        "id": cid,
                        "kind": "structure",
                        "status": "pass",
                        "scope": "全部页",
                        "note": "真实渲染核验场景的合成声明",
                    }
                    for cid in (
                        "structure.flow",
                        "structure.headings",
                        "structure.claim-support",
                        "structure.dup-gaps",
                        "structure.length",
                    )
                ]
                + [
                    {
                        "id": "visual.pages",
                        "kind": "visual",
                        "status": "pass",
                        "scope": "全部 3 页（1280×720 实际渲染，逐页测量）",
                        "note": "逐页渲染检查",
                        "pages": [],
                    }
                ]
            ),
            "openItems": [],
            "verdict": {"draftComplete": True, "deliverable": True},
        }

    def run_check(expect=0):
        return json.loads(
            cli(
                "report_check.py",
                str(report_path),
                "--script",
                str(script),
                "--record",
                str(record_path),
                "--locale",
                "zh-CN",
                "--json",
                expect=expect,
            ).stdout
        )

    def render_evidence() -> list[dict]:
        """对照页真实渲染逐页测量，返回视觉证据。"""
        port = free_port()
        review = case / "q3-review"
        server = start_server(review, port, scripts=scripts)
        ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
        try:
            page = ctx.new_page()
            page.goto(f"http://127.0.0.1:{port}/")
            wait_mode(page, "server", condition="改稿核验对照页进入服务模式")
            return measure_report_views(page, report_path)
        finally:
            stop(server)
            ctx.close()

    record_path = case / "report-record.json"
    review = case / "q3-review"

    # ── 初态：真实渲染证据 + 完整记录 → 可交付 ──
    cli(
        "build_viewer.py",
        "--report",
        str(report_path),
        "--script",
        str(script),
        "--out",
        str(review),
        "--name",
        "改稿核验场景",
        "--no-scan-skills",
    )
    evidence = render_evidence()
    ok(all(not e["issues"] for e in evidence), f"初态真实渲染逐页测量无溢出（{[e['issues'] for e in evidence]}）")
    record = base_record(sha_file(report_path))
    for item in record["checks"]:
        if item["id"] == "visual.pages":
            item["pages"] = evidence
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report_path, "script": script, "record": record_path})
    checked = run_check()
    first_inputs = checked["record"]["currentInputs"]
    ok(checked["verdict"]["deliverable"] is True, "初态完整记录支持可交付判定")
    ok(checked["record"]["revision"] is None, "初次生成形态没有 revision 声明")

    # ── 改数字（源文件+讲稿同步）：旧可交付判定失效 ──
    write_report(write_body(v12="15%"))
    script.write_text(script_md.replace("同比增长 12%", "同比增长 15%"), encoding="utf-8")
    checked = run_check(expect=1)
    ok(checked["verdict"]["deliverable"] is False, "改数字后旧的可交付判定不再有效")
    ok(
        checked["record"]["fresh"] is False and checked["coverage"]["content"] == "unverified",
        f"记录对不上当前产物（fresh={checked['record']['fresh']}，coverage={checked['coverage']['content']}）",
    )
    ok(checked["verdict"]["draftComplete"] is True, "记录过期挡可交付，不挡初稿审阅")

    # ── 维护记录：更新哈希 + revision 重新核验声明 → 恢复 ──
    cli("build_viewer.py", "--rebuild", str(review))
    evidence = render_evidence()
    record = base_record(sha_file(report_path))
    for item in record["checks"]:
        if item["id"] == "visual.pages":
            item["pages"] = evidence
    record["revision"] = {
        "basis": "改动落在第 1 页收入数字，讲稿同步；跨页口径与引用未受影响",
        "rechecked": ["content.numbers-charts", "content.cross-page", "content.script-consistency", "content.claims"],
        "pending": [],
    }
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report_path, "script": script, "record": record_path}, previous=first_inputs)
    checked = run_check()
    ok(checked["verdict"]["deliverable"] is True, "受影响项重新核验并维护记录后可交付恢复（未受影响证据保留）")
    ok(checked["record"]["revision"]["rechecked"][0] == "content.numbers-charts", "结构化结果披露本次重新核验范围")

    # ── 来源变动：材料哈希不符 → unverified ──
    material.write_text(material_text.replace("112", "119"), encoding="utf-8")
    checked = run_check(expect=1)
    ok(checked["verdict"]["deliverable"] is False, "来源变动后旧结论不能为新材料背书")
    ok(checked["coverage"]["content"] == "unverified", f"来源变动的覆盖降级（{checked['coverage']['content']}）")
    material.write_text(material_text, encoding="utf-8")  # 恢复材料

    # ── 只改样式：真实渲染重测视觉证据后按范围恢复，内容类覆盖保留 ──
    write_report(write_body(v12="15%"), style_extra=" .page{padding:80px}")
    checked = run_check(expect=1)
    ok(checked["verdict"]["deliverable"] is False, "改样式后同样需要维护核验记录")
    cli("build_viewer.py", "--rebuild", str(review))
    style_evidence = render_evidence()
    ok(all(not e["issues"] for e in style_evidence), "样式改动的视觉影响经真实渲染重测（无溢出）")
    record = base_record(sha_file(report_path))
    for item in record["checks"]:
        if item["id"] == "visual.pages":
            item["pages"] = style_evidence
    record["revision"] = {
        "basis": "改动是全局页边距样式，内容与来源未变；视觉逐页重测",
        "rechecked": ["visual.pages"],
        "pending": [],
    }
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report_path, "script": script, "record": record_path}, previous=first_inputs)
    checked = run_check()
    ok(checked["verdict"]["deliverable"] is True, "只改样式经视觉重测与记录维护后恢复")
    ok(checked["coverage"]["content"] == "covered", "内容类覆盖保留（未受影响证据不重查）")

    # ── 无法确认影响范围：待核验披露拦下可交付 ──
    record = base_record(sha_file(report_path))
    for item in record["checks"]:
        if item["id"] == "visual.pages":
            item["pages"] = style_evidence
    record["revision"] = {
        "basis": "样式改动疑似影响图表对齐，但无法确认涉及哪些页",
        "rechecked": ["visual.pages"],
        "pending": [{"scope": "第 2 页图表与讲稿对应说法", "reason": "边距变化是否影响表格可读无法确认"}],
    }
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report_path, "script": script, "record": record_path}, previous=first_inputs)
    checked = run_check()
    ok(checked["verdict"]["deliverable"] is False, "存在待核验项时不能判可交付")
    reasons = "；".join(checked["verdict"]["reasons"])
    ok(
        "第 2 页图表与讲稿对应说法" in reasons and "边距变化是否影响表格可读无法确认" in reasons,
        f"待核验范围与原因写入判定原因（{reasons}）",
    )
    summary_run = cli(
        "report_check.py", str(report_path), "--script", str(script), "--record", str(record_path), "--locale", "zh-CN"
    )
    ok("待核验" in summary_run.stdout and "第 2 页图表" in summary_run.stdout, "摘要如实披露待核验范围")

    # ── 页序调整：稳定页面键保持批注与记录引用的关联 ──
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="页序调整前对照页进入服务模式")
        add_note(page, "收入数字引用请标注期间", pin=(0.5, 0.4))
        ok(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "批注落盘")
    finally:
        stop(server)
        ctx.close()
    # 真实改稿按新页序重写文档顺序并更新 data-page，讲稿同步
    body_reordered = "".join(
        [
            section(
                1,
                "sum",
                "结论：收入同比增长 15%",
                '<p class="ae-kpi">+15%</p><p>新开 3 家门店贡献主要增量。</p>'
                '<p class="ae-source">materials/q3-notes.md 第 1 节</p>',
            ),
            section(2, "next", "下一步", "<p>两件事。</p>"),
            section(
                3,
                "rev",
                "收入结构",
                "<table><tr><th>渠道</th><th>本季</th></tr><tr><td>外卖</td><td>38%</td></tr></table>",
            ),
        ]
    )
    write_report(body_reordered)
    script.write_text(
        script_md.replace("同比增长 12%", "同比增长 15%").replace(
            "### 第 2 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n### 第 3 页｜下一步\n**讲法**：\n两件事。\n",
            "### 第 2 页｜下一步\n**讲法**：\n两件事。\n### 第 3 页｜收入结构\n**讲法**：\n外卖占比继续上升。\n",
        ),
        encoding="utf-8",
    )
    cli("build_viewer.py", "--rebuild", str(review))
    note = disk_notes(review)[0]
    ok(note["key"] == "sum" and note["page"] == 1, "批注按页面键保持在结论页")
    reordered_evidence = render_evidence()
    record = base_record(sha_file(report_path))
    for item in record["checks"]:
        if item["id"] == "visual.pages":
            item["pages"] = reordered_evidence
    record["revision"] = {
        "basis": "页序调整，内容与来源未变；批注与记录引用按稳定页面键关联",
        "rechecked": ["structure.flow", "content.cross-page"],
        "pending": [],
    }
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report_path, "script": script, "record": record_path}, previous=first_inputs)
    checked = run_check()
    page_refs = [c for c in checked["checks"] if c["id"] == "record.pageRefs"][0]
    ok(page_refs["status"] == "pass", "页序重排后记录引用经稳定页面键保持关联")
    ok(checked["verdict"]["deliverable"] is True, "页序调整维护后判定恢复")
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="重建后的对照页进入服务模式")
        ok(page.locator("#jump option").count() == 3, "重建后仍为三页")
        go_page(page, 1)
        ok(
            wait_until(lambda: "收入数字引用请标注期间" in page.locator("#nlist").inner_text(), page, 5),
            "重建后批注在结论页可见",
        )
    finally:
        stop(server)
        ctx.close()


def legacy_report_checks(browser, tmp: Path):
    """场景 legacy-report-compat：旧报告无核验记录仍直接审阅（详见 e2e_scenarios 注册表）。

    无记录旧报告走完整审阅回路：对照页、批注落盘、页面提交（已初改·待复核）、
    claim 接收、初改、重建、done --draft 停在待复核；报告质量状态与批次状态分离
    （核验入口对旧报告显示无记录，批次状态不受影响）。整体核验请求下按完整清单
    建立记录恢复可交付；原始依据不可得的缺口形态如实显示，不伪称核验完成。
    """
    installed = tmp / "installed-skills" / "annotation-everything"
    env = {**os.environ, "CLAUDE_SKILLS_DIR": str(installed.parent)}
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    base_css = (scripts.parent / "references" / "report-base.css").read_text(encoding="utf-8")

    case = tmp / "legacy-case"
    case.mkdir(parents=True)
    report = case / "report.html"
    script = case / "script.md"
    body = "".join(
        [
            '<section class="page" data-page="1" data-key="sum" id="page-sum">'
            "<h2>结论</h2><p>收入同比上升。</p></section>",
            '<section class="page" data-page="2" data-key="rev" id="page-rev">'
            "<h2>结构</h2><p>外卖占比上升。</p></section>",
            '<section class="page" data-page="3" data-key="next" id="page-next">'
            "<h2>下一步</h2><p>两件事。</p></section>",
        ]
    )
    report.write_text(
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>旧版季度回顾（合成，无核验记录）</title><style>"
        + base_css
        + "</style></head><body>"
        + body
        + "</body></html>",
        encoding="utf-8",
    )
    script.write_text(
        "# 讲稿：旧版季度回顾（合成）\n\n"
        "### 第 1 页｜结论\n**讲法**：\n先说结论。\n"
        "### 第 2 页｜结构\n**讲法**：\n外卖占比上升。\n"
        "### 第 3 页｜下一步\n**讲法**：\n两件事。\n",
        encoding="utf-8",
    )

    def cli(tool, *args, expect=0, in_env=None):
        done = subprocess.run(
            [sys.executable, str(scripts / tool), *map(str, args)],
            env=in_env or env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if expect is not None:
            assert done.returncode == expect, (
                f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
            )
        return done

    def run_check(record=None, expect=0):
        args = ["report_check.py", str(report), "--script", str(script)]
        if record is not None:
            args += ["--record", str(record)]
        args += ["--locale", "zh-CN", "--json"]
        return json.loads(cli(*args, expect=expect).stdout)

    # ── 旧报告没有核验记录：核验入口如实显示，不阻塞审阅 ──
    checked = run_check()
    ok(
        checked["verdict"]["draftComplete"] is True and not checked["record"]["fresh"],
        "无记录旧报告：初稿判定不受阻，不被迫补建记录",
    )
    ok(
        any("没有可用的核验记录" in r for r in checked["verdict"]["reasons"]),
        "缺记录是如实披露（记录缺失说明原因，不是程序失败）",
    )

    # ── 真实审阅回路：对照页 → 批注 → 提交（已初改·待复核）→ 接收 → 初改 → 停 ──
    review = case / "old-review"
    cli(
        "build_viewer.py",
        "--report",
        str(report),
        "--script",
        str(script),
        "--out",
        str(review),
        "--name",
        "旧版季度回顾",
        "--no-scan-skills",
    )
    rid_before = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="旧报告对照页进入服务模式")
        ok(page.locator("#jump option").count() == 3, "旧报告三页进入对照页")
        add_note(page, "收入上升的幅度请补数字", pin=(0.5, 0.4))
        ok(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "旧报告批注落盘")
        page.click("#handBtn")
        page.check('input[name="htarget"][value="review"]')
        page.fill("#handMsg", "先改，改完等我复核")
        page.click("#doHand")
        ok(
            wait_until(lambda: (review / "handoff.json").exists(), page, 5),
            "旧报告的提交照常落盘（目标：已初改·待复核）",
        )
    finally:
        stop(server)
        ctx.close()
    item = json.loads((review / "handoff.json").read_text(encoding="utf-8"))["items"][-1]
    ok(item.get("target") == "review", "提交目标记录为已初改·待复核")
    claimed = cli("notes.py", "claim", str(review))
    ok(claimed.returncode == 0, "Agent 照常接收旧报告的批次")
    batch = json.loads(claimed.stdout)
    seq = batch.get("seq")
    ok(seq is not None and batch.get("target") == "review", f"接收输出带批号与目标（seq={seq}）")
    # 初改：改源文件 + 重建 + 初改标记（target=review 的批次里 resolve 自动记为已初改·待复核）
    report.write_text(
        report.read_text(encoding="utf-8").replace("收入同比上升。", "收入同比上升 12%。"), encoding="utf-8"
    )
    cli("build_viewer.py", "--rebuild", str(review))
    note_id = disk_notes(review)[0]["id"]
    cli("notes.py", "resolve", str(review), note_id, "--seq", str(seq), "--by", "初改", "--note", "结论页补上 12%")
    done = cli("notes.py", "done", str(review), "--seq", str(seq), "--draft", "--summary", "初改完成，等用户复核")
    ok(done.returncode == 0, "初改收尾")
    batch_after = json.loads((review / "handoff.json").read_text(encoding="utf-8"))["items"][-1]
    ok(batch_after.get("status") == "drafted", f"批次停在已初改·待复核，等用户（status={batch_after.get('status')}）")
    note_after = [n for n in disk_notes(review) if n["id"] == note_id][0]
    ok(note_after.get("status") == "drafted", "批注记为已初改·待复核（drafted）")
    rid_after = json.loads((review / "review.json").read_text(encoding="utf-8"))["reviewId"]
    ok(rid_after == rid_before, "改稿与重建保持审阅标识")

    # ── 状态分离：报告质量状态独立于批次状态 ──
    checked = run_check()
    ok(
        checked["verdict"]["draftComplete"] is True and not checked["record"]["fresh"],
        "初改后报告仍无核验记录：报告质量状态如实独立显示，不受批次影响",
    )
    ok(checked["verdict"]["deliverable"] is False, "无记录不等于可交付")

    # ── 整体核验请求：按完整清单建立记录（真实渲染视觉证据）→ 可交付 ──
    (case / "materials").mkdir(exist_ok=True)
    material = case / "materials" / "old-notes.md"
    material.write_text("# 旧季度笔记\n\n收入 112，上年 100；外卖占比 38%。\n", encoding="utf-8")

    def sha_file(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="整体核验前对照页进入服务模式")
        evidence = measure_report_views(page, report)
        ok(all(not e["issues"] for e in evidence), "整体核验逐页渲染测量完成")
    finally:
        stop(server)
        ctx.close()
    record = {
        "schema": "ae-report-record/1",
        "generatedAt": "2026-11-02T10:00:00+08:00",
        "request": {
            "purpose": "季度经营回顾",
            "audience": "管理层",
            "coreQuestions": ["收入与结构表现"],
            "length": "3 页",
            "script": "yes",
        },
        "sources": [
            {
                "path": "materials/old-notes.md",
                "status": "read",
                "coverage": "全文",
                "sha256": sha_file(material),
                "note": "整体核验时重新读取",
            }
        ],
        "method": {"kind": "builtin", "name": "annotation-everything 内置范式", "version": "0.9.0", "unavailable": []},
        "links": {
            "report": "report.html",
            "script": "script.md",
            "sha256": {"report": sha_file(report), "script": sha_file(script)},
            "sourceNote": "旧报告整体核验（无原始生成记录）",
        },
        "findings": [
            {
                "claim": "收入同比上升 12%",
                "type": "fact",
                "sources": ["materials/old-notes.md"],
                "pages": ["sum"],
                "refs": [
                    {"path": "materials/old-notes.md", "locator": "全文", "quote": "收入 112，上年 100", "found": True}
                ],
                "support": "supported",
                "basis": "按材料两期数字复算核对手工口径",
                "note": "旧报告的结论重新定位到材料",
            }
        ],
        "gaps": [],
        "checks": (
            [
                {"id": cid, "kind": "content", "status": "pass", "scope": "全部", "note": "整体核验补建"}
                for cid in (
                    "content.requirements",
                    "content.claims",
                    "content.fact-vs-inference",
                    "content.units-dates",
                    "content.numbers-charts",
                    "content.cross-page",
                    "content.script-consistency",
                    "content.open-questions",
                )
            ]
            + [
                {"id": cid, "kind": "structure", "status": "pass", "scope": "全部页", "note": "整体核验补建"}
                for cid in (
                    "structure.flow",
                    "structure.headings",
                    "structure.claim-support",
                    "structure.dup-gaps",
                    "structure.length",
                )
            ]
            + [
                {
                    "id": "visual.pages",
                    "kind": "visual",
                    "status": "pass",
                    "scope": "全部 3 页（1280×720 实际渲染，逐页测量）",
                    "note": "逐页渲染检查",
                    "pages": evidence,
                }
            ]
        ),
        "openItems": [],
        "verdict": {"draftComplete": True, "deliverable": True},
    }
    record_path = case / "report-record.json"
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report, "script": script, "record": record_path})
    checked = run_check(record=record_path)
    ok(checked["verdict"]["deliverable"] is True, "整体核验请求下为旧报告建立完整记录并恢复可交付判定")
    ok(checked["record"]["fresh"] is True, "补建的记录对应当前产物")

    # ── 原始依据不可得：缺口登记，不伪称核验完成 ──
    gap_case = tmp / "legacy-gap"
    gap_case.mkdir(parents=True)
    gap_report = gap_case / "report.html"
    gap_report.write_text(report.read_text(encoding="utf-8"), encoding="utf-8")
    gap_script = gap_case / "script.md"
    gap_script.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
    gap_record = json.loads(json.dumps(record))
    gap_record["sources"] = []
    gap_record["links"] = {
        "report": "report.html",
        "script": "script.md",
        "sha256": {"report": sha_file(gap_report), "script": sha_file(gap_script)},
        "sourceNote": "原始材料不可获得，仅报告自身可用",
    }
    for it in gap_record["findings"]:
        it["sources"] = []
        it["refs"] = []
        it["support"] = "unverified"
        it["basis"] = "原始材料不可获得，无法对照"
    for it in gap_record["checks"]:
        if it["id"] in ("content.claims", "content.numbers-charts"):
            it["status"] = "not_run"
            it["note"] = "原始材料不可获得，无法核对"
    gap_record["gaps"] = ["原始材料不可获得：核验依据以报告自身为准，待材料补充后复核"]
    gap_record["verdict"] = {"draftComplete": True, "deliverable": None}
    gap_path = gap_case / "report-record.json"
    gap_path.write_text(json.dumps(gap_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    gap_checked = json.loads(
        cli(
            "report_check.py",
            str(gap_report),
            "--script",
            str(gap_script),
            "--record",
            str(gap_path),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(gap_checked["verdict"]["deliverable"] is False, "原始依据不可得的记录不能伪称可交付")
    gap_reasons = "；".join(gap_checked["verdict"]["reasons"])
    ok("内容核验" in gap_reasons, f"未执行的内容核验在原因中如实列出（{gap_reasons}）")
    gap_summary_run = cli(
        "report_check.py", str(gap_report), "--script", str(gap_script), "--record", str(gap_path), "--locale", "zh-CN"
    )
    ok("原始材料不可获得" in gap_summary_run.stdout, "摘要披露缺口登记")


def update_notice_checks(browser, tmp: Path):
    """#128：从真实重建到手动刷新，提示醒目且不打断未发送的批注。"""
    review = tmp / "update_notice"
    build(review)
    port = free_port()
    server = start_server(review, port)
    context = browser.new_context(viewport={"width": 1366, "height": 768})
    page = context.new_page()
    artifacts = os.environ.get("AE_UPDATE_NOTICE_ARTIFACTS")

    def rebuild():
        index = review / "index.html"
        before = index.stat().st_mtime_ns
        subprocess.run(
            [sys.executable, str(SCRIPTS / "build_viewer.py"), "--rebuild", str(review)],
            check=True,
            capture_output=True,
        )
        # 显式推进文件系统时间，避免为跨过 mtime 粒度固定睡眠。
        modified = max(index.stat().st_mtime_ns, before + 2_000_000_000)
        os.utime(index, ns=(modified, modified))

    def notice_fits():
        boxes = [page.locator(selector).bounding_box() for selector in ("#reloadBanner", "#reloadBtn", "#reloadClose")]
        viewport = page.viewport_size
        return all(
            box
            and box["x"] >= 0
            and box["y"] >= 0
            and box["x"] + box["width"] <= viewport["width"]
            and box["y"] + box["height"] <= viewport["height"]
            for box in boxes
        )

    try:
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server")
        navigations = []
        page.on("framenavigated", lambda frame: navigations.append(frame.url) if frame == page.main_frame else None)
        ok(not page.is_visible("#reloadBanner"), "首次打开对照页不显示更新提示")
        go_page(page, 2)
        page.fill("#ntext", "合成草稿：第 2 页尚未发送")
        go_page(page, 3)
        page.fill("#ntext", "合成草稿：第 3 页尚未发送")
        page.fill("#nskills", "humanizer-zh")
        page.select_option("#ntarget", "讲稿")
        rebuild()
        shown = wait_until(
            lambda: page.is_visible("#reloadBanner"), page, 10, condition="真实重建后轮询显示顶部更新横幅"
        )
        ok(
            shown and "对照页已更新" in page.inner_text("#reloadBanner"),
            "真实重建后，主要工作区顶部明确显示「对照页已更新」",
        )
        box = page.locator("#reloadBanner").bounding_box()
        ok(
            notice_fits()
            and box
            and box["y"] < 130
            and box["height"] >= 60
            and page.locator("#reloadBtn").bounding_box()["height"] >= 36,
            "更新横幅位于页面顶部，说明与刷新按钮醒目可见",
        )
        ok(
            page.evaluate("""() => {
            const slide = document.getElementById('slide').getBoundingClientRect();
            const frame = document.getElementById('host').shadowRoot.getElementById('ae-frame').getBoundingClientRect();
            return frame.top >= slide.top && frame.bottom <= slide.bottom
                && frame.left >= slide.left && frame.right <= slide.right;
        }"""),
            "矮窗口里显示更新横幅后，报告仍完整缩放在可见区域内",
        )
        ok(
            wait_poll(page)
            and page.is_visible("#reloadBanner")
            and not navigations
            and page.input_value("#ntext") == "合成草稿：第 3 页尚未发送",
            "后续轮询不会自动关闭提示、刷新页面或改动正在写的批注",
        )

        height_with_notice = page.locator("#host").bounding_box()["height"]
        page.click("#reloadClose")
        ok(
            page.locator("#host").bounding_box()["height"] > height_with_notice,
            "关闭更新横幅后立即恢复报告尺寸，无需等待下次轮询",
        )
        ok(
            not page.is_visible("#reloadBanner")
            and wait_poll(page)
            and not page.is_visible("#reloadBanner")
            and not navigations,
            "关闭提示不刷新页面，同一次重建的后续轮询不会重新弹出",
        )
        rebuild()
        ok(
            wait_until(lambda: page.is_visible("#reloadBanner"), page, 10, condition="再次重建后重新显示更新横幅"),
            "关闭后再次重建会重新显示提示",
        )
        page.click("#focusBtn")
        ok(
            wait_dom(page, "() => document.body.classList.contains('focus-mode')", 5)
            and page.is_visible("#reloadBanner")
            and notice_fits(),
            "专注模式仍能看到更新横幅",
        )
        page.keyboard.press("Escape")
        wait_dom(page, "() => !document.body.classList.contains('focus-mode')", 5)
        page.set_viewport_size({"width": 1366, "height": 900})

        for locale, title, action, close in (
            ("zh-CN", "对照页已更新", "刷新", "关闭更新提示"),
            ("en", "Review page updated", "Reload", "Dismiss update notice"),
        ):
            page.select_option("#localePick", locale)
            ok(
                title in page.inner_text("#reloadBanner")
                and page.inner_text("#reloadBtn") == action
                and page.get_attribute("#reloadClose", "aria-label") == close,
                f"{locale} 的更新说明、刷新与关闭操作均使用对应文案",
            )
            if artifacts:
                output = Path(artifacts)
                output.mkdir(parents=True, exist_ok=True)
                capture_screenshot(page, output / ("update-notice.%s.png" % ("zh" if locale == "zh-CN" else "en")))
            page.set_viewport_size({"width": 360, "height": 740})
            ok(
                page.is_visible("#reloadBanner") and notice_fits(),
                f"{locale} 在 360px 窄窗口下仍完整显示更新提示与两个操作",
            )
            page.set_viewport_size({"width": 1366, "height": 900})

        # 不等 400ms 草稿防抖，直接点击刷新，覆盖最后一次输入。
        page.fill("#ntext", "合成草稿：点击刷新前的最后一次输入")
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.click("#reloadBtn")
        wait_mode(page, "server")
        ok(
            len(navigations) == 1 and not page.is_visible("#reloadBanner"),
            "只有手动点击才刷新页面，载入新版后更新横幅消失",
        )
        ok(
            page.input_value("#ntext") == "合成草稿：点击刷新前的最后一次输入"
            and page.input_value("#nskills") == "humanizer-zh"
            and page.input_value("#ntarget") == "讲稿",
            "手动刷新保留当前页未发送批注的最新文字、技能和对象",
        )
        go_page(page, 2)
        ok(
            page.input_value("#ntext") == "合成草稿：第 2 页尚未发送" and not disk_notes(review),
            "刷新也保留其他页的未发送批注，不会将草稿自动提交",
        )
    finally:
        context.close()
        stop(server)


def server_mode_checks(browser, tmp: Path):
    """场景 server-mode：服务模式全流程与恢复、离线、安全边界（详见 e2e_scenarios 注册表）。"""
    import_md = server_import_export_fixture(tmp)
    # ---------- 3. 服务模式 ----------
    sdir = tmp / "server_mode"
    build(sdir)
    port = free_port()
    srv = start_server(sdir, port)
    ctx = browser.new_context()
    page = ctx.new_page()
    base = f"http://127.0.0.1:{port}/"
    page.goto(base)
    wait_mode(page, "server", condition="首次轮询确认服务后徽标进入服务模式")
    ok("已连接本地服务" in page.inner_text("#mode"), "经服务打开显示「已连接本地服务」")
    ok(
        page.locator("header kbd").count() == 0
        and "P" in page.get_attribute("#pinBtn", "title")
        and "Ctrl" in page.get_attribute("#addBtn", "title"),
        "快捷键显示在工具提示与说明中",
    )
    go_page(page, 3)
    page.evaluate("""() => { const p = document.querySelector('.talk p'); const r = document.createRange();
            r.selectNodeContents(p); const s = getSelection(); s.removeAllRanges(); s.addRange(r);
            document.dispatchEvent(new MouseEvent('mouseup')); }""")
    page.keyboard.press("Escape")
    add_note(page, "服务模式批注：讲法第一句太长", pin=(0.3, 0.4))
    ok(
        wait_until(
            lambda: (
                lambda ns: (
                    len(ns) == 1
                    and ns[0]["page"] == 3
                    and ns[0].get("key") == "sum"
                    and ns[0]["pin"]
                    and ns[0]["quoteFrom"] == "讲稿"
                )
            )(disk_notes(sdir)),
            page,
            5,
            condition="批注经服务写入 notes.json",
        ),
        "批注即时写入 notes.json（页码、页面键、标点、讲稿引用）",
    )
    ok(page.evaluate("localStorage.getItem('ae.' + RID + '.notes')") is None, "服务模式不在浏览器里留整份批注副本")
    page.click('[data-act="edit"]')
    page.fill("#etext", "服务模式批注（已编辑）")
    page.click('[data-act="save"]')
    ok(
        wait_until(
            lambda: disk_notes(sdir)[0]["text"] == "服务模式批注（已编辑）", page, 5, condition="编辑后的正文落盘"
        ),
        "页面编辑批注后落盘",
    )
    # 标点交互：拖动、悬停高亮、点击弹出操作
    page.on("dialog", lambda dlg: dlg.accept())
    nid0, old_pin = disk_notes(sdir)[0]["id"], disk_notes(sdir)[0]["pin"]
    pin = page.locator(f'#host .ae-pin[data-id="{nid0}"]')
    bb = pin.bounding_box()
    cx, cy = bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 80, cy + 40, steps=6)
    page.mouse.up()
    moved = wait_until(
        lambda: (lambda pn: bool(pn) and pn["x"] > old_pin["x"] and pn["y"] > old_pin["y"])(
            [n for n in disk_notes(sdir) if n["id"] == nid0][0]["pin"]
        ),
        page,
        5,
        condition="拖动后的标点位置落盘",
    )
    new_pin = [n for n in disk_notes(sdir) if n["id"] == nid0][0]["pin"]
    ok(moved, f"拖动标点：新位置落盘（{old_pin} → {new_pin}）")
    page.hover(f'#nlist [data-note="{nid0}"] .body')
    ok("hl" in (pin.get_attribute("class") or ""), "鼠标移到右侧批注上，对应标点高亮")
    bb = pin.bounding_box()
    page.mouse.click(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
    ok(
        wait_dom(page, "() => document.getElementById('pinpop').classList.contains('on')", 5, condition="标点弹窗打开")
        and "服务模式批注" in page.inner_text("#pinpop"),
        "点击标点弹出这条批注及操作",
    )
    page.keyboard.press("Escape")
    add_note(page, "临时标点批注", pin=(0.6, 0.6))
    wait_until(
        lambda: any(n["text"] == "临时标点批注" for n in disk_notes(sdir)), page, 5, condition="临时标点批注落盘"
    )
    tid = [n for n in disk_notes(sdir) if n["text"] == "临时标点批注"][0]["id"]
    tpin = page.locator(f'#host .ae-pin[data-id="{tid}"]')
    # 落盘先于标点重绘；点击动作等待新标点可见后再进行鼠标交互。
    tpin.click()
    page.click('#pinpop [data-pp="unpin"]')
    ok(
        wait_until(
            lambda: [n for n in disk_notes(sdir) if n["id"] == tid][0]["pin"] is None,
            page,
            5,
            condition="「去掉标注」落盘",
        ),
        "在标注弹窗里「去掉标注」",
    )
    page.click(f'#nlist [data-note="{tid}"] [data-act="del"]')
    ok(
        wait_until(
            lambda: not any(n["id"] == tid for n in disk_notes(sdir)), page, 5, condition="删除的批注从 notes.json 消失"
        ),
        "删除批注（确认后）",
    )
    # 技能：代理写入技能目录 → 轮询把它应用到页面 → 输入栏有候选 → 批注带上技能
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "notes.py"),
            "skills",
            str(sdir),
            "--set",
            "humanizer-zh=中文润色",
            "dataviz=图表",
        ],
        check=True,
        capture_output=True,
    )
    # 候选目录只经轮询（applyServer → renderSkillList）进入页面：等目录确实应用，而不是睡过一个周期
    wait_dom(
        page,
        "() => skillCatalog.some(s => s.name === 'humanizer-zh')",
        10,
        condition="轮询把新的技能目录应用到页面（humanizer-zh 进入候选目录）",
    )
    page.click("#nskills")
    ok(
        page.locator('#skillList [role="option"]').filter(has_text="humanizer-zh").count() == 1,
        "技能目录出现在「技能」输入栏的候选里",
    )
    go_page(page, 2)  # 放在第 2 页，不影响第 3 页「全部已处理」的检查
    page.fill("#ntext", "这段口气太硬，润色一下")
    page.fill("#nskills", "humanizer-zh, dataviz")
    page.click('[data-act="add"]')
    sk = wait_until(
        lambda: [n for n in disk_notes(sdir) if n["text"] == "这段口气太硬，润色一下"],
        page,
        5,
        condition="带技能的批注落盘",
    )
    ok(
        bool(sk)
        and sk[0].get("skills") == ["humanizer-zh", "dataviz"]
        and "⚙ humanizer-zh" in page.inner_text("#nlist"),
        "批注带上指定技能并显示",
    )
    shown = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "show", str(sdir)], capture_output=True, text=True
    ).stdout
    ok(
        "技能：humanizer-zh（这条指定）、dataviz（这条指定）——处理这条前先调用这些技能" in shown,
        "notes.py show 列出这条批注要调用的技能",
    )
    # 常驻技能：G 打开，按范围设置，保存后每条批注卡片都标出、notes.py show 每条都列出
    page.keyboard.press("Escape")
    page.keyboard.press("g")
    ok(page.is_visible("#always"), "按 G 打开常驻技能设置")
    page.fill("#alwaysRows .arow:last-child .aname", "checker-x")
    page.click("#alwaysAdd")
    page.fill("#alwaysRows .arow:last-child .aname", "humanizer-zh")
    page.select_option("#alwaysRows .arow:last-child .ascope", "讲稿")
    page.click("#alwaysSave")
    ok(
        wait_until(
            lambda: (
                json.loads((sdir / "skills.json").read_text()).get("always")
                == [{"name": "checker-x", "scope": "all"}, {"name": "humanizer-zh", "scope": "讲稿"}]
            ),
            page,
            5,
            condition="常驻技能写入 skills.json",
        ),
        "常驻技能存进审阅目录的 skills.json，技能目录不受影响",
    )
    ok(
        wait_until(
            lambda: "常驻 checker-x" in page.inner_text("#nlist") and page.inner_text("#alwaysN") == "2",
            page,
            8,
            condition="保存响应后卡片与按钮刷新（常驻技能 2）",
        ),
        "保存后：批注卡片标出适用的常驻技能，按钮显示个数",
    )
    shown = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "show", str(sdir)], capture_output=True, text=True
    ).stdout
    ok("checker-x（常驻·全部批注）" in shown and "常驻技能（用户要求" in shown, "notes.py show 每条批注都列出常驻技能")
    # 快捷修改：选中报告文字 → D 删除；选中讲稿文字 → R 改为
    go_page(page, 4)
    drag_select(page, page.locator("#host section.page p").first)
    ok(page.is_visible("#selbar"), "选中报告文字后弹出「删除 / 改为 / 批注」工具条")
    ok(
        page.is_visible("#pairRow")
        and "讲稿这页也有相近的句子" in page.inner_text("#pairRow")
        and page.is_checked("#pairOn"),
        "讲稿同一页有相近的句子：提示「同时改」并默认勾选",
    )
    page.keyboard.press("d")
    ok(
        wait_dom(
            page,
            "() => document.getElementById('selbar').textContent.includes('确认删除')",
            5,
            condition="第一次 D 后选区条进入「待确认」",
        )
        and not any((n.get("edit") or {}).get("op") == "delete" for n in disk_notes(sdir)),
        "按一次 D 只进入「待确认」，不会误记删除（防止打拼音时误触）",
    )
    page.keyboard.press("d")
    dels = wait_until(
        lambda: [n for n in disk_notes(sdir) if (n.get("edit") or {}).get("op") == "delete"],
        page,
        5,
        condition="「删除这段」落盘",
    )
    ok(
        bool(dels)
        and dels[0]["target"] == "报告和讲稿"
        and "毛利率" in dels[0]["edit"]["from"]
        and (dels[0].get("pair") or {}).get("side") == "讲稿"
        and "平台抽成" in dels[0]["pair"]["text"],
        "再按 D：记下「删除这段」，对象自动为报告和讲稿，并带上讲稿的对应句",
    )
    ok("↔ 讲稿" in page.inner_text("#nlist"), "批注卡片上显示另一侧也要改")
    drag_select(page, page.locator("#pageScript .talk p").nth(1))
    ok(page.is_checked("#pairOn"), "选中讲稿文字：报告里有相近的句子，同样提示同时改")
    page.keyboard.press("b")
    ok(not page.is_checked("#pairOn") and page.input_value("#ntarget") == "讲稿", "按 B 取消同时改，对象回到讲稿")
    page.keyboard.press("r")
    ok(
        wait_dom(
            page,
            "() => document.getElementById('repbox').classList.contains('on')"
            " && document.getElementById('repText').value.includes('平台抽成')",
            5,
            condition="改写框弹出并预填选中的原文",
        ),
        "按 R：弹出改写框，预填选中的原文",
    )
    page.fill("#repText", "平台抽成上调，外卖毛利率降了 2 个百分点。")
    page.keyboard.press("Enter")
    reps = wait_until(
        lambda: [n for n in disk_notes(sdir) if (n.get("edit") or {}).get("op") == "replace"],
        page,
        5,
        condition="「改为」落盘",
    )
    ok(
        bool(reps)
        and reps[0]["target"] == "讲稿"
        and reps[0]["edit"]["to"].startswith("平台抽成上调，")
        and not reps[0].get("pair"),
        "改写框按回车：记下「改为」（只改讲稿）",
    )
    ok(
        page.locator("#nlist del").count() >= 2 and page.locator("#nlist ins").count() >= 1,
        "快捷修改在批注区显示为删除线 → 新文字",
    )
    shown = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "show", str(sdir)], capture_output=True, text=True
    ).stdout
    ok(
        "·删除】删除「" in shown and "·改写】「" in shown and "」改为「平台抽成上调，" in shown,
        "notes.py show 把快捷修改写成明确指令",
    )
    ok(
        "↔ 另一侧（讲稿）也要改" in shown and "↔ 提示：报告第 4 页有相近的句子" in shown,
        "notes.py show 列出同时改的对应句，并提醒没勾选同改的那条另一侧可能也要改",
    )
    # 风格优化：框选区域（第 4 页的表格）、整页
    page.keyboard.press("Escape")
    page.keyboard.press("s")
    ok(page.is_visible("#stylemenu"), "按 S 弹出风格优化范围菜单")
    page.keyboard.press("2")
    tb = page.locator("#host section.page table").bounding_box()
    page.mouse.move(tb["x"] - 4, tb["y"] - 4)
    page.mouse.down()
    page.mouse.move(tb["x"] + tb["width"] + 4, tb["y"] + tb["height"] + 4, steps=8)
    page.mouse.up()
    ok("风格优化 · 框选处" in page.inner_text("#styleChip"), "S → 2 后拖动框选，输入框标明「风格优化 · 框选处」")
    page.fill("#ntext", "表格太挤，加大行距并对齐")
    page.click('[data-act="add"]')
    rg = wait_until(
        lambda: [n for n in disk_notes(sdir) if n["text"] == "表格太挤，加大行距并对齐"],
        page,
        5,
        condition="框选区域的风格优化落盘",
    )
    ok(
        bool(rg)
        and rg[0]["style"] == {"scope": "region"}
        and rg[0]["region"]["w"] > 5
        and "table" in (rg[0].get("anchor") or ""),
        f"框选区域的风格优化落盘，附位置线索（{(rg[0].get('anchor') or '')[:40] if rg else ''}）",
    )
    reg = page.locator(f'#host .ae-region[data-id="{rg[0]["id"]}"]')
    bb = reg.bounding_box()
    page.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
    page.mouse.down()
    page.mouse.move(bb["x"] + bb["width"] / 2 + 40, bb["y"] + bb["height"] / 2 + 30, steps=6)
    page.mouse.up()
    ok(
        wait_until(
            lambda: (
                lambda mn: (
                    mn["region"]["x"] > rg[0]["region"]["x"]
                    and mn["region"]["w"] == rg[0]["region"]["w"]
                    and mn["style"] == {"scope": "region"}
                )
            )([n for n in disk_notes(sdir) if n["id"] == rg[0]["id"]][0]),
            page,
            5,
            condition="拖动后的区域位置落盘",
        ),
        "拖动区域：新位置落盘，大小不变",
    )
    bb = reg.bounding_box()
    page.mouse.click(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
    ok(page.is_visible("#pinpop") and "表格太挤" in page.inner_text("#pinpop"), "点击区域弹出这条批注")
    page.keyboard.press("Escape")
    page.keyboard.press("s")
    page.keyboard.press("1")
    page.keyboard.press("Escape")  # 离开输入框
    page.click('[data-act="add"]')
    whole = wait_until(
        lambda: [n for n in disk_notes(sdir) if (n.get("style") or {}).get("scope") == "page"],
        page,
        5,
        condition="整页风格优化落盘",
    )
    ok(
        bool(whole)
        and whole[0]["text"] == "风格优化：整页"
        and whole[0]["target"] == "报告"
        and "整页" in whole[0].get("anchor", ""),
        "整页风格优化：不写方向也能添加",
    )
    shown = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "show", str(sdir)], capture_output=True, text=True
    ).stdout
    ok(
        "·风格优化·框选处】" in shown and "·框选 " in shown and "位置线索：" in shown and "·风格优化·整页】" in shown,
        "notes.py show 写明风格优化的范围、框的坐标与位置线索",
    )
    # 通用标注：P 之后拖动 = 框选（普通批注也能框）；框拖右下角调大小；已有批注可重新标注（单击 = 点）、去掉标注
    page.keyboard.press("Escape")
    page.keyboard.press("p")
    sec = page.locator("#host section.page").bounding_box()
    page.mouse.move(sec["x"] + sec["width"] * 0.1, sec["y"] + sec["height"] * 0.15)
    page.mouse.down()
    page.mouse.move(sec["x"] + sec["width"] * 0.35, sec["y"] + sec["height"] * 0.35, steps=8)
    page.mouse.up()
    ok(
        page.locator("#host .ae-region.pending").count() == 1
        and page.locator("#host .ae-pin.pending").count() == 0
        and "on" not in (page.get_attribute("#pinBtn", "class") or ""),
        "标注模式下拖动 = 框选一块区域（不是放点），放好后退出标注模式",
    )
    ok(not page.is_visible("#styleChip"), "普通框选不会变成风格优化")
    page.fill("#ntext", "这块口径要和讲稿一致")
    page.click('[data-act="add"]')
    bx = wait_until(
        lambda: [n for n in disk_notes(sdir) if n["text"] == "这块口径要和讲稿一致"],
        page,
        5,
        condition="普通批注的框选落盘",
    )
    ok(
        bool(bx)
        and bx[0].get("region")
        and abs(bx[0]["region"]["w"] - 25) < 2
        and not bx[0].get("style")
        and not bx[0].get("pin")
        and bx[0]["target"] == "报告"
        and bx[0].get("anchor"),
        f"普通批注框选：区域与位置线索落盘（{bx[0].get('region') if bx else ''}）",
    )
    bid, r1 = bx[0]["id"], bx[0]["region"]
    ok("框选 " in page.inner_text(f'#nlist [data-note="{bid}"] .meta'), "批注卡片标明「框选 n」")
    rz = page.locator(f'#host .ae-region[data-id="{bid}"] .rz').bounding_box()
    page.mouse.move(rz["x"] + rz["width"] / 2, rz["y"] + rz["height"] / 2)
    page.mouse.down()
    page.mouse.move(rz["x"] + 70, rz["y"] + 45, steps=6)
    page.mouse.up()
    resized = wait_until(
        lambda: (lambda r2: r2["w"] > r1["w"] and r2["h"] > r1["h"] and r2["x"] == r1["x"] and r2["y"] == r1["y"])(
            [n for n in disk_notes(sdir) if n["id"] == bid][0]["region"]
        ),
        page,
        5,
        condition="调整大小后的区域落盘",
    )
    r2 = [n for n in disk_notes(sdir) if n["id"] == bid][0]["region"]
    ok(resized, f"拖框的右下角调大小：落盘，位置不变（{r1} → {r2}）")
    page.click(f'#nlist [data-note="{bid}"] [data-act="edit"]')
    page.click(f'#nlist [data-note="{bid}"] [data-act="remark"]')
    ok("on" in (page.get_attribute("#pinBtn", "class") or ""), "编辑里点「重新标注」进入标注模式")
    page.mouse.click(sec["x"] + sec["width"] * 0.8, sec["y"] + sec["height"] * 0.8)
    ok(
        wait_until(
            lambda: (
                (lambda rn: bool(rn.get("pin")) and not rn.get("region"))(
                    [n for n in disk_notes(sdir) if n["id"] == bid][0]
                )
                and page.locator(f'#host .ae-pin[data-id="{bid}"]').count() == 1
            ),
            page,
            5,
            condition="放点替换原来的框（落盘）",
        ),
        "重新标注时单击 = 放点，原来的框被替换",
    )
    page.click(f'#nlist [data-note="{bid}"] [data-act="unpin"]')
    ok(
        wait_until(
            lambda: (
                (lambda rn: not rn.get("pin") and not rn.get("region"))(
                    [n for n in disk_notes(sdir) if n["id"] == bid][0]
                )
                and page.locator(f'#host [data-id="{bid}"]').count() == 0
            ),
            page,
            5,
            condition="「去掉标注」落盘",
        ),
        "编辑里「去掉标注」",
    )
    page.click(f'#nlist [data-note="{bid}"] [data-act="remark"]')
    page.click(f'#nlist [data-note="{bid}"] [data-act="cancel"]')
    page.mouse.click(sec["x"] + sec["width"] * 0.5, sec["y"] + sec["height"] * 0.9)
    ok(
        wait_until(
            lambda: (
                "on" not in (page.get_attribute("#pinBtn", "class") or "")
                and not [n for n in disk_notes(sdir) if n["id"] == bid][0].get("pin")
            ),
            page,
            5,
            condition="取消重新标注后退出标注模式",
        ),
        "点了「重新标注」又取消：退出标注模式，之后随手点报告不会改这条批注",
    )
    # 从一条的编辑直接切到另一条：草稿各归各的
    cur = {n["id"]: n for n in disk_notes(sdir)}
    cards = page.locator("#nlist [data-note]")
    ids = [cards.nth(k).get_attribute("data-note") for k in range(cards.count())]
    editable = [x for x in ids if (cur[x].get("edit") or {}).get("op") != "delete"]
    A, B = editable[0], editable[1]
    page.click(f'#nlist [data-note="{A}"] [data-act="edit"]')
    page.fill("#etext", "AAA 改到一半")
    other_page = page.evaluate("P.find(p => p.n !== P[i].n).n")
    page.select_option("#epage", str(other_page))
    page.click(f'#nlist [data-note="{B}"] [data-act="edit"]')
    ok(page.input_value("#etext") != "AAA 改到一半", "从批注 A 的编辑直接点批注 B 的「编辑」，B 不会带上 A 的草稿")
    ok(page.input_value("#epage") == str(cur[B]["page"]), "批注 B 不会带上 A 尚未保存的目标页")
    page.click(f'#nlist [data-note="{A}"] [data-act="edit"]')
    ok(page.input_value("#etext") == "AAA 改到一半", "切回 A，A 的草稿还在")
    ok(page.input_value("#epage") == str(other_page), "切回 A，尚未保存的目标页还在")
    page.click(f'#nlist [data-note="{A}"] [data-act="cancel"]')
    # 原页面已不存在的批注：提示条有数，在「批注」里挪到正确的页
    lost_id = B
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys;sys.path.insert(0,sys.argv[1]);import notes_store as s;from pathlib import Path;"
            "s.update(Path(sys.argv[2]),sys.argv[3],{'page':99,'orphan':True})",
            str(SCRIPTS),
            str(sdir),
            lost_id,
        ],
        check=True,
    )
    # 服务端修订只经轮询进入页面：以提示条出现为「轮询已应用」的证据
    ok(
        wait_dom(
            page,
            "() => document.getElementById('resume').textContent.includes('条批注的原页面在新版报告里找不到')",
            10,
            condition="轮询应用修订后提示条给出孤立批注数量",
        ),
        "原页面找不到的批注：提示条给出数量",
    )
    page.keyboard.press("Escape")
    page.keyboard.press("n")
    page.select_option(f'#orphanBox select[data-mv="{lost_id}"]', "2")
    kept_destination = True
    for locale in ("en", "zh-CN"):
        page.locator("#localePick").evaluate(
            "(el, value) => {el.value=value;el.dispatchEvent(new Event('change'))}", locale
        )
        kept_destination = kept_destination and page.input_value(f'#orphanBox select[data-mv="{lost_id}"]') == "2"
    ok(kept_destination, "孤立批注选择目标页后切换语言，保留尚未提交的目标页")
    page.click(f'#orphanBox [data-mvgo="{lost_id}"]')
    ok(
        wait_until(
            lambda: (lambda mn: mn["page"] == 2 and not mn.get("orphan"))(
                [n for n in disk_notes(sdir) if n["id"] == lost_id][0]
            ),
            page,
            5,
            condition="挪动结果落盘",
        ),
        "在「批注」里把它挪到第 2 页",
    )
    page.keyboard.press("Escape")
    # 快捷键
    page.keyboard.press("p")
    ok("on" in (page.get_attribute("#pinBtn", "class") or ""), "按 P 进入标注模式")
    page.keyboard.press("Escape")
    page.keyboard.press("c")
    ok(page.evaluate("document.activeElement.id") == "ntext", "按 C 聚焦输入框")
    page.keyboard.press("Escape")
    # 输入框停靠：讲稿很长时不用往下翻
    page.evaluate(
        "() => { const t = document.querySelector('#pageScript'); for (let k = 0; k < 60; k++) t.insertAdjacentHTML('beforeend', '<p>很长的讲稿段落……</p>'); }"
    )
    page.evaluate("document.getElementById('script').scrollTop = 0")
    box = page.evaluate("""() => { const f = document.getElementById('nform').getBoundingClientRect(), s = document.getElementById('panelBody').getBoundingClientRect();
            return [f.top >= s.top, f.bottom <= s.bottom + 1]; }""")
    ok(all(box), "讲稿很长时，输入框停靠在面板底部，不用滚动就能写")
    go_page(page, 3)
    # 正在写草稿时，Claude 标已处理触发轮询刷新：草稿与焦点都要保住
    page.click("#ntext")
    page.keyboard.type("正在写的草稿")
    nid = [n for n in disk_notes(sdir) if n["text"].startswith("服务模式批注")][0]["id"]
    baseline_rev = page.evaluate("() => rev")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "notes.py"),
            "resolve",
            str(sdir),
            nid,
            "--note",
            "已拆成两句",
            "--by",
            "claude",
        ],
        check=True,
        capture_output=True,
    )
    # 不变量前置证据：先证明一次轮询把服务端新修订应用到页面（rev 离开基线），再检查草稿与焦点保住
    refreshed = wait_rev(page, baseline_rev, 10)
    txt = page.inner_text("#nlist")
    ok(
        refreshed and "已处理 · Claude" in txt and "处理说明：已拆成两句" in txt,
        "Claude 用 CLI 标已处理后页面自动刷新显示",
    )
    ok(
        refreshed
        and page.input_value("#ntext") == "正在写的草稿"
        and page.evaluate("document.activeElement.id") == "ntext",
        "轮询刷新不打断正在写的草稿（内容与焦点都在）",
    )
    page.keyboard.type("，继续")
    ok(page.input_value("#ntext") == "正在写的草稿，继续", "刷新后继续输入不丢字")
    page.click("#next")
    ok(
        wait_dom(page, "() => document.getElementById('ntext').value === ''", 5, condition="翻到下一页后输入框重置"),
        "翻到下一页，输入框是该页自己的（空）",
    )
    page.click("#prev")
    ok(
        wait_dom(
            page,
            "() => document.getElementById('ntext').value === '正在写的草稿，继续'",
            5,
            condition="翻回来后本页草稿恢复",
        ),
        "翻回来，草稿还在",
    )
    ok("全部已处理" in page.inner_text("#nlist") or "✓" in page.inner_text("#jump"), "已处理完的页有 ✓ 标记")
    page.fill("#ntext", "")
    # 交给 Agent：代理在后台等待，用户点按钮后等待命令退出（Claude Code 里即唤醒会话）
    waiter = subprocess.Popen(
        [
            sys.executable,
            str(SCRIPTS / "notes.py"),
            "wait",
            str(sdir),
            "--timeout",
            "30",
            "--interval",
            "0.3",
            "--by",
            "claude",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    CLEANUP.add(waiter)  # wait 就算在提交后才启动，也会先读到已存在的待处理批次并立即退出，无需固定垫等待
    page.keyboard.press("Escape")  # 先离开输入框（在输入框里按 A 是打字）
    page.keyboard.press("a")
    page.fill("#handMsg", "先改第 3 页")
    page.click("#doHand")
    ok(
        wait_until(
            lambda: (
                (sdir / "handoff.json").exists()
                and json.loads((sdir / "handoff.json").read_text())["items"][-1]["message"] == "先改第 3 页"
            ),
            page,
            5,
            condition="提交与附言落盘（handoff.json）",
        ),
        "按 A 打开「交给 Agent」，提交与附言记进审阅目录",
    )
    try:
        wout, _ = waiter.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        waiter.kill()
        wout = ""
    ok(
        waiter.returncode == 0
        and "第 1 批" in wout
        and "先改第 3 页" in wout
        and "指定了技能：dataviz、humanizer-zh" in wout,
        "后台等待的 notes.py wait 随即退出，输出提交、附言与要用的技能",
    )
    ok(
        wait_until(
            lambda: "Agent 已认领" in page.inner_text("#handState"),
            page,
            10,
            condition="轮询应用批次状态（Agent 已认领）",
        ),
        "代理接收后页面显示「Agent 已认领」",
    )
    ok("接手未确认" in page.inner_text("#agentDelivery"), "等待进程退出后，页面如实显示主会话接手未确认")
    fixed = [n for n in disk_notes(sdir) if n["status"] == "open"][0]
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "notes.py"),
            "resolve",
            str(sdir),
            fixed["id"],
            "--note",
            "标题缩短了",
            "--by",
            "claude",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "done", str(sdir), "--summary", "第 3 页已改"],
        check=True,
        capture_output=True,
    )
    ok(
        wait_until(
            lambda: (
                "Agent 已处理 · 第 1 批（解决 1 条）" in page.inner_text("#handState")
                and "第 3 页已改" in (page.get_attribute("#handState", "title") or "")
            ),
            page,
            10,
            condition="轮询应用收尾状态（Agent 已处理）",
        ),
        "代理收尾后页面显示「Agent 已处理 · 第 1 批（解决 1 条）」与处理摘要",
    )
    page.click("#handState")
    batches_ready = wait_batches(page, "第 1 批", condition="点 Agent 状态后处理记录打开并载入批次")
    page.check("#currentTaskToggle")
    bl = page.inner_text("#batchList") if batches_ready else ""
    ok(
        "第 1 批" in bl
        and "解决 1 条" in bl
        and "处理摘要：第 3 页已改" in bl
        and "处理说明：标题缩短了" in bl
        and "附言：先改第 3 页" in bl,
        "点 Agent 状态打开处理记录：批次、解决几条、处理摘要、每条的处理说明",
    )
    page.click(f'#batchList [data-goto="{fixed["id"]}"]')
    ok(
        wait_dom(
            page, "() => !document.getElementById('batches').classList.contains('on')", 5, condition="处理记录关闭"
        )
        and page.input_value("#jump") == str(fixed["page"] - 1),
        "在处理记录里点一条批注：跳到它所在的页",
    )
    page.keyboard.press("j")
    ok(wait_dom(page, JS_BATCHES_ON, 5, condition="处理记录打开"), "按 J 打开处理记录")
    page.keyboard.press("Escape")
    go_page(page, 1)
    page.reload()
    ok(
        wait_until(
            lambda: (
                "上次批注到第" in page.inner_text("#resume")
                and "Agent 已处理完第 1 批（解决 1 条）" in page.inner_text("#resume")
            ),
            page,
            10,
            condition="重新打开后的提示条恢复",
        ),
        "重新打开时提示上次批注到哪页、Agent 是否处理完",
    )
    page.keyboard.press("l")
    from datetime import datetime

    def user_time(n):
        return max(
            datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
            for v in (n["at"], n.get("updatedAt") or n["at"])
        )

    last_page = max(disk_notes(sdir), key=user_time)["page"]
    ok(
        wait_until(
            lambda: page.inner_text("#stat").startswith(f"第 {last_page} /"),
            page,
            5,
            condition=f"统计行跳到第 {last_page} 页",
        ),
        f"按 L 跳到上次批注的页（第 {last_page} 页）",
    )
    time.sleep(1.1)  # 保留的固定等待：跨过文件系统 mtime 粒度，保证重建后 indexMtime 可被轮询观察到变化
    subprocess.run(
        [sys.executable, str(SCRIPTS / "build_viewer.py"), "--rebuild", str(sdir)], check=True, capture_output=True
    )
    ok(
        wait_until(
            lambda: page.is_visible("#reloadBtn"), page, 10, condition="轮询发现对照页更新（顶部横幅显示刷新按钮）"
        ),
        "Claude 重建对照页后顶部横幅显示刷新按钮",
    )

    # ---------- 4. 断线暂存与补传 ----------
    stop(srv)
    # 断线是事件：下一次轮询连接失败后徽标才变化，以「服务未连接」出现为准，不垫固定等待
    ok(
        wait_until(
            lambda: "服务未连接" in page.inner_text("#mode"), page, 10, condition="下一次轮询连接失败（服务未连接）"
        ),
        "服务停止后页面提示未连接",
    )
    add_note(page, "删", pin=(0.2, 0.2))
    add_note(page, "删", pin=(0.7, 0.7))
    ok(
        wait_until(
            lambda: "待补传 2" in page.inner_text("#mode"), page, 10, condition="两条批注的补传尝试都失败并计入待补传"
        ),
        "断线时两条批注暂存浏览器并显示待补传",
    )
    page.click("#handBtn")
    page.click("#doHand")
    ok(
        wait_until(lambda: "待补传" in page.inner_text("#handState"), page, 8, condition="断线提交进入页面暂存"),
        "断线时点「交给 Agent」也先暂存",
    )
    srv = start_server(sdir, port)
    flushed = wait_until(
        lambda: len([n for n in disk_notes(sdir) if n["text"] == "删"]) == 2,
        page,
        10,
        condition="断线暂存的两条批注补传落盘",
    )
    dels = [n for n in disk_notes(sdir) if n["text"] == "删"]
    ok(flushed and "已连接" in page.inner_text("#mode"), f"服务恢复后补传，同文不同标点两条都在（{len(dels)} 条）")

    def queued_handoff_saved():
        last = json.loads((sdir / "handoff.json").read_text())["items"][-1]
        return last["seq"] == 2 and last["status"] == "pending" and {n["id"] for n in dels} <= set(last["openIds"])

    ok(
        wait_until(queued_handoff_saved, page, 8, condition="批注补传后的提交快照包含这两条批注"),
        "暂存的「交给 Agent」在批注补传之后才提交（提交快照里包含这两条）",
    )
    # 处理记录：用户展开的批次在状态变化重绘后仍展开
    page.keyboard.press("Escape")
    page.keyboard.press("j")
    wait_dom(page, JS_BATCHES_ON, 5, condition="处理记录弹窗打开")
    page.click('#batchList details[data-seq="1"] summary')
    subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), "claim", str(sdir)], check=True, capture_output=True)
    # 「处理中」只会随轮询应用的认领状态出现：它是重绘确实发生过的证据，然后再查展开状态保持
    ok(
        wait_dom(
            page,
            "() => document.getElementById('batchList').textContent.includes('处理中')",
            10,
            condition="轮询应用认领状态（处理记录出现「处理中」）",
        )
        and page.evaluate("document.querySelector('#batchList details[data-seq=\"1\"]').open"),
        f"处理记录随状态刷新，用户展开的批次保持展开（{page.inner_text('#batchList')[:120]!r}）",
    )
    page.keyboard.press("Escape")
    # 背后是旧版服务（没有 marks 功能）：提示并拦住框选，不让改动被静默丢掉
    old = ctx.new_page()

    def strip_features(route):
        r = route.fetch()
        body = r.json()
        body.pop("features", None)
        route.fulfill(response=r, json=body)

    old.route("**/api/notes", strip_features)
    old.goto(f"http://127.0.0.1:{port}/")
    wait_mode(old, "old", condition="旧服务徽标出现（首次轮询按功能集判定）")
    ok("旧版服务" in old.inner_text("#mode"), "背后是旧版服务：状态处显示「旧版服务」")
    old.keyboard.press("p")
    ob = old.locator("#host section.page").bounding_box()
    old.mouse.move(ob["x"] + 40, ob["y"] + 40)
    old.mouse.down()
    old.mouse.move(ob["x"] + 240, ob["y"] + 160, steps=6)
    old.mouse.up()
    ok(
        old.locator("#host .ae-region.pending").count() == 0 and "旧版本" in old.inner_text("#toast"),
        "旧版服务时拖框被拦下并提示停掉旧服务",
    )
    old.close()

    # ---------- 先改后审：停在待复核 → 请求复核 → 复核者退回；再一批直接定稿 ----------
    def cli(*args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), *args], capture_output=True, text=True, check=True
        )

    def last_batch():
        return json.loads((sdir / "handoff.json").read_text())["items"][-1]

    cli("done", str(sdir), "--summary", "收尾上一批")
    page.keyboard.press("j")
    wait_dom(page, JS_BATCHES_ON, 5, condition="处理记录弹窗打开")
    page.click("#batches [data-close] kbd")
    ok(
        wait_dom(
            page, "() => !document.getElementById('batches').classList.contains('on')", 5, condition="处理记录关闭"
        ),
        "点关闭按钮上的「Esc」标签也能关掉处理记录",
    )
    page.keyboard.press("a")
    page.check('input[name="htarget"][value="review"]')
    page.uncheck("#hSub")
    page.fill("#handMsg", "先初改，我看过再复核")
    page.click("#doHand")
    ok(
        wait_until(
            lambda: (
                last_batch()["target"] == "review"
                and last_batch()["allowSubagents"] is False
                and last_batch()["status"] == "pending"
            ),
            page,
            10,
            condition="提交选项落盘（handoff.json 最新批次）",
        ),
        "交给 Agent 时选「已初改·待复核」、不允许子代理，选项随提交落盘",
    )
    lb = last_batch()
    ok(
        page.inner_text("#nflight").startswith("处理中") and page.inner_text("#ncount") == "",
        f"交给 Agent 后，「批注」按钮显示「处理中 N」而不是未处理红点（{page.inner_text('#notesBtn')!r}）",
    )
    cli("claim", str(sdir), "--by", "sonnet-初改")
    target = [n for n in disk_notes(sdir) if n["id"] in lb["openIds"]][0]
    cli("resolve", str(sdir), target["id"], "--note", "标题改短", "--by", "sonnet-初改")
    cli("done", str(sdir), "--summary", "初改 1 条", "--by", "sonnet-初改")
    go_page(page, target["page"])
    state_ready = wait_until(
        lambda: "已初改 · 待复核" in page.inner_text("#handState") and page.inner_text("#ndraft") == "待复核 1",
        page,
        10,
        condition="轮询应用初改收尾状态（已初改 · 待复核 / 待复核 1）",
    )
    ok(
        state_ready,
        f"初改收尾后：状态显示「已初改 · 待复核」，「批注」按钮显示「待复核 1」（{page.inner_text('#handState')!r} / {page.inner_text('#notesBtn')!r}）",
    )
    card = page.inner_text(f'#nlist [data-note="{target["id"]}"]')
    ok(
        "已初改·待复核" in card and "初改说明：标题改短" in card and "痕迹：初改（sonnet-初改 · 第" in card,
        "待复核的批注卡片显示状态、初改说明与处理痕迹",
    )
    page.keyboard.press("j")
    wait_batches(page, f"第 {lb['seq']} 批")
    page.check("#currentTaskToggle")
    batches_ready = wait_batches(page, "要求：做到已初改·待复核", condition="处理记录打开并载入初改批次")
    bl = page.inner_text("#batchList")
    ok(
        batches_ready and "初改 · sonnet-初改" in bl and "已初改·待复核的 1 条" in bl,
        "处理记录显示要求、初改阶段与待复核的批注",
    )
    page.click(f'#batchList [data-breview="{lb["seq"]}"]')
    ok(
        page.is_visible("#hand")
        and f"请 Agent 复核第 {lb['seq']} 批" in page.inner_text("#handTitle")
        and not page.is_visible("#hTargetRow"),
        "点「请 Agent 复核」打开复核请求（不再问做到哪一步）",
    )
    page.fill("#handMsg", "重点看标题")
    page.click("#doHand")
    ok(
        wait_until(
            lambda: last_batch()["status"] == "review" and last_batch()["reviewMessage"] == "重点看标题",
            page,
            8,
            condition="复核请求落盘（handoff.json 最新批次）",
        ),
        "请求复核落盘：等待复核接收",
    )
    wout = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "notes.py"),
            "wait",
            str(sdir),
            "--timeout",
            "5",
            "--stage",
            "review",
            "--by",
            "opus-复核",
        ],
        capture_output=True,
        text=True,
    ).stdout
    ok(
        "收到复核请求" in wout and "重点看标题" in wout and target["id"] in wout,
        "复核者 wait --stage review 收到复核请求与待复核批注",
    )
    cli("review", str(sdir), target["id"], "--return", "--note", "口径要你定", "--by", "opus-复核")
    cli("done", str(sdir), "--summary", "退回 1 条", "--by", "opus-复核")
    returned = wait_until(
        lambda: "退回给你" in page.inner_text(f'#nlist [data-note="{target["id"]}"]'),
        page,
        10,
        condition="轮询应用退回状态（卡片显示「退回给你」）",
    )
    card = page.inner_text(f'#nlist [data-note="{target["id"]}"]')
    ok(
        returned and "口径要你定" in card and "已初改" not in card.split("痕迹")[0],
        "复核者退回：批注回到未处理，痕迹里写明退回原因",
    )
    page.keyboard.press("Escape")
    page.keyboard.press("a")
    page.check('input[name="htarget"][value="review"]')
    seq_before = last_batch()["seq"]
    page.click("#doHand")
    # 先等这次提交落盘（seq 前进），再让 CLI 认领，避免测试准备与页面写入竞争
    wait_until(lambda: last_batch()["seq"] > seq_before, page, 8, condition="新提交落盘（seq 前进）")
    cli("claim", str(sdir), "--by", "claude")
    cli("resolve", str(sdir), target["id"], "--note", "按你上次说的口径改", "--by", "claude")
    cli("done", str(sdir), "--by", "claude")
    page.keyboard.press("a")
    seq2 = last_batch()["seq"]
    wait_dom(
        page,
        's => !!document.querySelector(`#handDrafts [data-hfinal="${s}"]`)',
        10,
        arg=str(seq2),
        condition="待复核弹窗出现「直接定稿」按钮（轮询应用批次状态后）",
    )
    page.click(f'#handDrafts [data-hfinal="{seq2}"]')
    finalized = wait_until(lambda: last_batch()["status"] == "done", page, 8, condition="直接定稿落盘（批次 done）")
    lb = last_batch()
    fin = [n for n in disk_notes(sdir) if n["id"] == target["id"]][0]
    ok(
        finalized
        and lb["status"] == "done"
        and fin["status"] == "resolved"
        and fin["trail"][-1]["action"] == "accepted",
        "「交给 Agent」弹窗顶部的「直接定稿」：跳过复核，批注定为已处理并记为你定稿",
    )
    page.keyboard.press("Escape")

    # ---------- 5. 写入失败与坏字符 ----------
    if os.name == "nt":
        notes_path = sdir / "notes.json"
        os.chmod(notes_path, 0o444)
    else:
        os.chmod(sdir, 0o500)
    try:
        add_note(page, "写盘失败时的批注")
        ok(
            wait_until(
                lambda: "写盘失败时的批注" in page.inner_text("#nlist") and "待补传 1" in page.inner_text("#mode"),
                page,
                10,
                condition="写入失败后批注留在页面并计入待补传",
            ),
            "服务端写入失败（5xx）时批注仍在页面上并进入待补传",
        )
    finally:
        if os.name == "nt":
            os.chmod(sdir / "notes.json", 0o600)
        else:
            os.chmod(sdir, 0o700)
    ok(
        wait_until(
            lambda: (
                any(n["text"] == "写盘失败时的批注" for n in disk_notes(sdir))
                and "待补传" not in page.inner_text("#mode")
            ),
            page,
            10,
            condition="恢复可写后轮询补传落盘并清空待补传",
        ),
        "目录恢复可写后自动补传",
    )
    page.evaluate("() => setQuote('甲'.repeat(299) + '📈尾巴', '讲稿')")
    add_note(page, "引用里有被截断的 emoji")
    add_note(page, "后面一条普通批注")
    ok(
        wait_until(
            lambda: (
                (lambda texts: "引用里有被截断的 emoji" in texts and "后面一条普通批注" in texts)(
                    [n["text"] for n in disk_notes(sdir)]
                )
                and "待补传" not in page.inner_text("#mode")
            ),
            page,
            8,
            condition="两条批注都落盘且待补传清空",
        ),
        "引用含 emoji 被截断时照常保存，不卡住后面的批注",
    )

    # ---------- 6. 服务卡死 ----------
    if hasattr(signal, "SIGSTOP"):
        os.kill(srv.pid, signal.SIGSTOP)
    else:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
        ntdll.NtSuspendProcess.restype = wintypes.LONG
        handle = kernel32.OpenProcess(0x0800, False, srv.pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            status = ntdll.NtSuspendProcess(handle)
            if status != 0:
                raise RuntimeError(f"NtSuspendProcess failed: {status:#x}")
        finally:
            kernel32.CloseHandle(handle)
    try:
        add_note(page, "服务卡住时写的批注")
        # 时间边界：页面 8 秒请求超时真正走完，批注才转待补传——以模式变化为超时发生的证据
        ok(
            wait_until(
                lambda: "待补传" in page.inner_text("#mode"),
                page,
                14,
                condition="请求超时（页面 8 秒上限）后转入待补传",
            ),
            "服务卡住时请求超时，批注转入待补传",
        )
    finally:
        if hasattr(signal, "SIGKILL"):
            os.kill(srv.pid, signal.SIGKILL)
        else:
            srv.kill()
        srv.communicate()
    (sdir / ".annotation-server.json").unlink(missing_ok=True)
    srv = start_server(sdir, port)
    ok(
        wait_until(
            lambda: any(n["text"] == "服务卡住时写的批注" for n in disk_notes(sdir)),
            page,
            10,
            condition="重启后轮询补传落盘",
        ),
        "重启服务后补传到 notes.json",
    )

    # ---------- 7. 同一端口换成另一份审阅 ----------
    other = tmp / "other_review"
    build(other, name="B 稿票面")
    stop(srv)
    srv_b = start_server(other, port)
    add_note(page, "切换后立刻写的 A 稿意见")  # 页面还以为连着 A
    # A 停掉的空档里若刚好轮询过，页面先是「服务未连接」，下一次轮询（4 秒内）才认出端口上换成了 B
    # 若已发出写请求，还要等 flush 的拒绝处理结束；若没有发出，则由新轮询确认不匹配。
    mismatch_settled = wait_dom(
        page, "() => mode === 'mismatch' && flushing === null", 10, condition="确认服务不匹配且本次补传处理结束"
    )
    ok(
        mismatch_settled and not any("A 稿" in n["text"] for n in disk_notes(other)),
        "服务刚切换就写，也不会写进 B 稿的 notes.json",
    )
    ok(
        mismatch_settled and "服务不匹配" in page.inner_text("#mode") and "待补传" in page.inner_text("#mode"),
        "页面显示「服务不匹配」，改动留在待补传",
    )
    rid_a = json.loads((sdir / "review.json").read_text())["reviewId"]
    wait_until(lambda: "《B 稿票面》" in page.inner_text("#srvText"), page, 5)  # 提示条先显示，再异步问端口上是谁
    bar = page.inner_text("#srvBar")
    ok(
        "《B 稿票面》" in bar and f"serve.py {rid_a}" in bar and str(sdir) not in bar,
        "不匹配提示说出端口上现在是哪份审阅，给出按标识启动的命令，不含本机路径",
    )
    # 同一地址打开 B 稿的页面：发现 A 稿旧标签页留下的未补传改动，只能下载导回 A 稿
    pb = ctx.new_page()
    pb.goto(f"http://127.0.0.1:{port}/")
    pb.wait_for_selector("#strayBtn", state="visible", timeout=8000)
    ok("其他审阅的未保存改动" in pb.inner_text("#strayBtn"), "B 稿页面提示这个地址下有别的审阅的未保存改动")
    pb.click("#strayBtn")
    ok("另一个名字" not in pb.inner_text("#strays") and rid_a[:8] in pb.inner_text("#strays"), "列出 A 稿（按标识）")
    with pb.expect_download() as dl:
        pb.click("#strays [data-sdl]")
    rescued = json.loads(Path(dl.value.path()).read_text(encoding="utf-8"))
    ok(
        rescued["reviewId"] == rid_a and any(n["text"] == "切换后立刻写的 A 稿意见" for n in rescued["notes"]),
        "下载的 JSON 带 A 稿标识和那条未补传的批注",
    )
    rf = tmp / "rescued.json"
    rf.write_text(json.dumps(rescued, ensure_ascii=False), encoding="utf-8")
    wrong = subprocess.run(
        [sys.executable, str(SCRIPTS / "notes.py"), "import", str(other), str(rf)], capture_output=True, text=True
    )
    ok(wrong.returncode == 2 and "另一份审阅" in wrong.stderr, "导进 B 稿被拒绝")
    ok(not any("A 稿" in n["text"] for n in disk_notes(other)), "B 稿的 notes.json 始终没有 A 稿的批注")
    pb.close()
    stop(srv_b)
    srv = start_server(sdir, port)
    ok(
        wait_until(
            lambda: any(n["text"] == "切换后立刻写的 A 稿意见" for n in disk_notes(sdir)),
            page,
            10,
            condition="换回本审阅服务后轮询补传落盘",
        ),
        "换回本审阅的服务后补传到正确的位置",
    )

    # ---------- 8. 恶意网页与导入 ----------
    evil_dir = tmp / "evil"
    evil_dir.mkdir()
    (evil_dir / "index.html").write_text(
        f"""<!doctype html><script>
window.results = {{}};
const T = "http://127.0.0.1:{port}";
(async () => {{
  try {{ const r = await fetch(T + "/api/notes", {{method:"POST", headers:{{"Content-Type":"application/json"}},
        body: JSON.stringify({{page:1, text:"EVIL-json"}})}}); window.results.json = r.status; }}
  catch (e) {{ window.results.json = "blocked"; }}
  try {{ await fetch(T + "/api/notes", {{method:"POST", mode:"no-cors", headers:{{"Content-Type":"text/plain"}},
        body: JSON.stringify({{page:1, text:"EVIL-nocors"}})}}); window.results.nocors = "sent"; }}
  catch (e) {{ window.results.nocors = "blocked"; }}
  try {{ await fetch(T + "/api/handoff", {{method:"POST", mode:"no-cors", headers:{{"Content-Type":"text/plain"}},
        body: JSON.stringify({{message:"EVIL"}})}}); }} catch (e) {{}}
  try {{ const r = await fetch(T + "/api/notes"); window.results.read = await r.text(); }}
  catch (e) {{ window.results.read = "blocked"; }}
  const f = document.createElement("form"); f.method = "POST"; f.action = T + "/api/notes"; f.enctype = "text/plain";
  f.target = "sink"; const i = document.createElement("input"); i.name = '{{"page":1,"text":"EVIL-form","x":"'; i.value = '"}}';
  f.appendChild(i); const fr = document.createElement("iframe"); fr.name = "sink"; document.body.append(fr, f); f.submit();
  window.results.done = true;
}})();
</script>""",
        encoding="utf-8",
    )
    eport = free_port()
    ehttp = ThreadingHTTPServer(("127.0.0.1", eport), partial(SimpleHTTPRequestHandler, directory=str(evil_dir)))
    threading.Thread(target=ehttp.serve_forever, daemon=True).start()
    before = len(disk_notes(sdir))
    hbefore = len(json.loads((sdir / "handoff.json").read_text())["items"])
    log_path = sdir / "server.log"
    rejects_before = log_path.read_text(encoding="utf-8").count("[reject]") if log_path.exists() else 0
    epage = ctx.new_page()
    epage.goto(f"http://localhost:{eport}/")  # 另一个来源
    epage.wait_for_function("() => window.results && window.results.done", timeout=10000)
    # 先证明恶意请求确实到达服务并被拒绝（server.log 出现新的 [reject]），再核对什么都没写进去
    got_reject = wait_until(
        lambda: (log_path.read_text(encoding="utf-8").count("[reject]") if log_path.exists() else 0) > rejects_before,
        epage,
        10,
        condition="server.log 出现新的 [reject]（恶意请求被拒）",
    )
    res = epage.evaluate("window.results")
    after = disk_notes(sdir)
    ok(
        got_reject
        and len(after) == before
        and not any("EVIL" in n["text"] for n in after)
        and len(json.loads((sdir / "handoff.json").read_text())["items"]) == hbefore,
        f"跨源网页的 fetch / no-cors / 表单写入全部失败（{res.get('json')}, {res.get('nocors')}）",
    )
    ok(res.get("read") == "blocked", "跨源网页读不到批注内容")
    ok("[reject]" in (sdir / "server.log").read_text(), "被拒请求记录在 server.log")
    ehttp.shutdown()
    epage.close()
    page.bring_to_front()
    go_page(page, 2)
    evil = [
        {
            "id": 'z"><img src=x onerror="window.__p_id=1">',
            "page": 2,
            "target": "报告",
            "text": '<img src=x onerror="window.__p_txt=1">注入测试',
            "quote": "<script>window.__p_q=1</script>",
        }
    ]
    page.keyboard.press("n")
    page.click("#openImp")
    page.fill("#impText", json.dumps({"notes": evil}, ensure_ascii=False))
    page.click("#doImp")
    shown = wait_dom(page, JS_LIST_TEXT, 8, arg="注入测试", condition="导入的批注显示在列表（不执行脚本）")
    page.keyboard.press("Escape")
    pwned = page.evaluate("[window.__p_id, window.__p_txt, window.__p_q]")
    ok(
        shown and pwned == [None, None, None] and "注入测试" in page.inner_text("#nlist"),
        "导入带恶意 id / 内容的批注：照常显示为文字，不执行脚本",
    )
    imported = wait_until(
        lambda: [n for n in disk_notes(sdir) if "注入测试" in n["text"]], page, 8, condition="导入的批注落盘"
    )
    ok(bool(imported) and imported[0]["id"].replace("-", "").replace("_", "").isalnum(), "恶意 id 落盘前被重新生成")
    page.keyboard.press("n")
    page.click("#openImp")
    page.fill("#impText", import_md)
    page.click("#doImp")
    ok(
        wait_until(
            lambda: (lambda texts: "旧版批注甲" in texts and "file 模式批注" in texts)(
                [n["text"] for n in disk_notes(sdir)]
            ),
            page,
            8,
            condition="粘贴导入的批注落盘",
        ),
        "粘贴导出的 Markdown 导入到服务端 notes.json",
    )
    resolved = [n for n in disk_notes(sdir) if n["text"] == "file 模式批注"]
    ok(bool(resolved) and resolved[0]["status"] == "resolved", "导入保留已处理状态")
    ctx.close()
    if srv.poll() is None:
        stop(srv)


def external_method_checks(browser, tmp: Path):
    """场景 external-method-loop：外部生成技能共用验收（详见 e2e_scenarios 注册表）。

    明确指定的合成外部技能（fixtures/external-report-skill）被实际调用：运行其
    脚本，可观察的调用效果（产物标记、调用说明）写进核验记录；产物走安装副本的
    同一核验入口与同一记录契约，打开现有对照页渲染、批注。缺依据的外部产物
    （lite 变体）与换成内置方法声明的孪生记录判定完全一致——外部方法不放宽验收。
    确定性产品流程验证，不冒充实际模型的评测（那由 evals/generate-method-* 定义）。
    """
    base = tmp / "external-loop"
    installed = base / "installed-skills" / "annotation-everything"
    env = {
        **os.environ,
        "HOME": str(base / "home"),
        "USERPROFILE": str(base / "home"),
        "CLAUDE_SKILLS_DIR": str(base / "installed-skills"),
        "AE_HOME": str(base / "ae-home"),
    }
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    # 指定的外部技能放进同一合成技能目录：它在本场景里「可用」
    for fixture in ("external-report-skill", "external-report-skill-lite"):
        shutil.copytree(ROOT / "fixtures" / fixture, base / "installed-skills" / fixture, dirs_exist_ok=True)
    case = base / "case"
    (case / "materials").mkdir(parents=True)
    material = case / "materials" / "notes.md"
    material.write_text(
        "# 三季度经营笔记（合成）\n\n- 三季度收入 112 万元\n"
        "- 上年同期收入 100 万元\n- 外卖渠道占比 38%\n"
        "- 十月周报缺失，十月趋势暂无法核对\n",
        encoding="utf-8",
    )

    def cli(tool, *args, expect=0):
        done = subprocess.run(
            [sys.executable, str(scripts / tool), *map(str, args)], env=env, capture_output=True, text=True, timeout=60
        )
        if expect is not None:
            assert done.returncode == expect, (
                f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
            )
        return done

    # ── 选定方法：实际调用指定技能（不是只凭目录扫描或名称宣称） ──
    done = subprocess.run(
        [
            sys.executable,
            str(base / "installed-skills" / "external-report-skill" / "scripts" / "make_report.py"),
            "--materials",
            str(material),
            "--out",
            str(case),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    ok(
        done.returncode == 0 and "xs-banner" in done.stdout,
        f"指定的合成技能被实际调用（退出码 {done.returncode}，调用输出带产物标记）",
    )
    report, script = case / "report.html", case / "script.md"
    record_path = case / "report-record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    ok(report.exists() and script.exists() and record_path.exists(), "外部技能产出报告、讲稿与核验记录")
    ok(
        record["method"]["kind"] == "external"
        and record["method"]["name"] == "synthetic-brief-kit"
        and record["method"].get("version")
        and record["method"].get("invocation", "").strip(),
        "记录保留实际生成方法、版本信息与调用说明",
    )

    # ── 相同核验：同一入口、同一记录契约、同一判定语义 ──
    checked = json.loads(
        cli(
            "report_check.py",
            str(report),
            "--script",
            str(script),
            "--record",
            str(record_path),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(checked["schema"] == "ae-report-check/1", "外部产物走同一核验入口（ae-report-check/1）")
    ok(
        checked["verdict"]["draftComplete"] is True and checked["verdict"]["deliverable"] is False,
        "判定语义与内置产物一致：初稿完成、内容与视觉核验未执行不支持可交付",
    )
    ok(
        checked["record"]["method"]["name"] == "synthetic-brief-kit"
        and checked["record"]["method"]["kind"] == "external",
        "核验结果披露实际生成方法",
    )

    # ── 打开现有对照页：外部版式进同一审阅页，批注与页面键照常工作 ──
    review = case / "brief-review"
    cli(
        "build_viewer.py",
        "--report",
        str(report),
        "--script",
        str(script),
        "--out",
        str(review),
        "--name",
        "外部技能简报",
        "--no-scan-skills",
    )
    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="对照页进入服务模式")
        page_count = page.locator("#jump option").count()
        ok(page_count == 2, f"外部技能的两页报告进入现有对照页（{page_count} 页）")
        banner = page.evaluate(
            "() => { const r = document.getElementById('host').shadowRoot;"
            "  const b = r.querySelector('.xs-banner');"
            "  return b ? [getComputedStyle(b).backgroundColor, b.textContent] : null; }"
        )
        ok(
            banner and banner[0] == "rgb(11, 114, 133)" and "SYNTHETIC-BRIEF-KIT" in banner[1],
            f"外部技能自己的版式真实渲染（背景 {banner and banner[0]}，标记 {banner and banner[1]!r}）",
        )
        go_page(page, 1)
        source_seen = page.evaluate(
            "() => Boolean(document.getElementById('host').shadowRoot.querySelector('.ae-source'))"
        )
        ok(source_seen, "外部产物保留依据标注语义类")
        add_note(page, "外部来源标注补同比基数", pin=(0.5, 0.4))
        ok(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "批注照常落盘")
        note = disk_notes(review)[0]
        ok(
            note["key"] == "sum" and note["page"] == 1,
            f"批注关联稳定页面键 sum（key={note['key']} page={note['page']}）",
        )
    finally:
        stop(server)
        ctx.close()

    # ── 缺依据的外部产物：缺口如实列出、不可交付；与内置孪生判定一致 ──
    lite = base / "case-lite"
    lite_done = subprocess.run(
        [
            sys.executable,
            str(base / "installed-skills" / "external-report-skill-lite" / "scripts" / "make_report.py"),
            "--materials",
            str(material),
            "--out",
            str(lite),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    ok(lite_done.returncode == 0, "lite 变体技能实际运行生成缺依据产物")
    lite_checked = json.loads(
        cli(
            "report_check.py",
            str(lite / "report.html"),
            "--script",
            str(lite / "script.md"),
            "--record",
            str(lite / "report-record.json"),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(
        lite_checked["verdict"]["deliverable"] is False
        and lite_checked["coverage"]["content"] != "covered"
        and any("另行核对" in g for g in lite_checked["gaps"]),
        "缺依据的外部产物：缺口如实列出、覆盖不显示为通过、不可交付",
    )

    def outline(payload):
        return {
            "checks": [(c["id"], c["status"], c["code"]) for c in payload["checks"]],
            "coverage": payload["coverage"],
            "draftComplete": payload["verdict"]["draftComplete"],
            "deliverable": payload["verdict"]["deliverable"],
        }

    lite_record = json.loads((lite / "report-record.json").read_text(encoding="utf-8"))
    twin_dir = base / "case-lite-twin"
    twin_dir.mkdir()
    shutil.copy(lite / "report.html", twin_dir / "report.html")
    shutil.copy(lite / "script.md", twin_dir / "script.md")
    twin = dict(lite_record)
    twin["method"] = {
        "kind": "builtin",
        "name": "annotation-everything 内置范式",
        "version": "0.9.0",
        "unavailable": [],
    }
    twin_path = twin_dir / "report-record.json"
    twin_path.write_text(json.dumps(twin, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    twin_checked = json.loads(
        cli(
            "report_check.py",
            str(twin_dir / "report.html"),
            "--script",
            str(twin_dir / "script.md"),
            "--record",
            str(twin_path),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(outline(twin_checked) == outline(lite_checked), "相同缺陷的内置与外部产物判定完全一致（外部方法不放宽也不加严）")


def alignment_navigation_checks(browser, tmp: Path):
    """场景 alignment-navigation-loop：对齐记录、补充页篇幅与跨页双向导航闭环（issue #169）。

    真实安装副本 + 真实服务 + Chrome Playwright 端到端检验：
    - 多板块目录推断与边栏 #secs / #pageTree 跳转；
    - 结论 → 证据页 → 对应分析双向 href=\"#page-<key>\" 跳转、data-page-ref 兜底与 #prevBack 返回；
    - 1280×720 Shadow DOM 实际渲染无溢出与遮挡、data-kind=\"supplement\" 补充页不计入主篇幅；
    - 页面重排后 --rebuild 保持稳定 data-key、更新目录板块范围并迁回批注。
    """
    installed = tmp / "installed-skills" / "annotation-everything"
    env = {**os.environ, "CLAUDE_SKILLS_DIR": str(installed.parent)}
    subprocess.run(
        [sys.executable, str(ROOT / "ae.py"), "install"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    scripts = installed / "scripts"
    base_css = (scripts.parent / "references" / "report-base.css").read_text(encoding="utf-8")

    case = tmp / "align-nav-case"
    case.mkdir(parents=True)
    (case / "materials").mkdir()
    material = case / "materials" / "q3-notes.md"
    material.write_text("# 三季度经营笔记（合成）\n\n三季度收入 112 万元，上年同期 100 万元。\n", encoding="utf-8")

    def build_html(*, swapped: bool = False) -> str:
        toc_range_1 = (
            'data-range-start="ev-detail" data-range-end="sum"'
            if swapped
            else 'data-range-start="sum" data-range-end="ev-detail"'
        )
        sec_toc = (
            '<section class="page" data-page="1" data-key="toc" id="page-toc">'
            "<h2>目录</h2>"
            f'<a class="toc-row" href="#page-{"ev-detail" if swapped else "sum"}" {toc_range_1}>'
            '<span class="toc-label">一</span><span class="toc-title">结论与证据</span></a>'
            '<a class="toc-row" href="#page-sup-method" data-range-start="sup-method" data-range-end="sup-method">'
            '<span class="toc-label">附</span><span class="toc-title">补充口径</span></a>'
            "</section>"
        )
        p_sum, p_ev = (3, 2) if swapped else (2, 3)
        sec_sum = (
            f'<section class="page" data-page="{p_sum}" data-key="sum" id="page-sum">'
            '<h2>核心结论</h2><p class="ae-kpi">+12%</p>'
            "<p>收入同比增加 12 万元（三季度 112 万元对上年 100 万元）。</p>"
            '<p class="ae-source">materials/q3-notes.md 第 3 行</p>'
            '<p><a id="to-ev" href="#page-ev-detail">查看证据详情</a> · '
            '<a id="to-sup" data-page-ref="sup-method" href="#page-sup-method">补充计算口径</a></p>'
            "</section>"
        )
        sec_ev = (
            f'<section class="page" data-page="{p_ev}" data-key="ev-detail" id="page-ev-detail">'
            "<h2>关键证据</h2>"
            "<table><tr><th>时期</th><th>收入</th></tr><tr><td>2025Q3</td><td>112 万元</td></tr></table>"
            '<p><a id="back-sum" class="ae-back-link" href="#page-sum">返回对应结论</a></p>'
            "</section>"
        )
        sec_sup = (
            '<section class="page" data-page="4" data-key="sup-method" id="page-sup-method" data-kind="supplement">'
            "<h2>补充口径说明</h2><p>按同比百分比法复算（b - a）/ a。</p>"
            '<p><a id="sup-back" class="ae-back-link" href="#page-sum">返回对应分析</a></p>'
            "</section>"
        )
        pages = [sec_toc, sec_ev, sec_sum, sec_sup] if swapped else [sec_toc, sec_sum, sec_ev, sec_sup]
        return (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            "<title>对齐与导航闭环（合成）</title><style>"
            + base_css
            + "</style></head><body>"
            + "".join(pages)
            + "</body></html>"
        )

    def build_script(*, swapped: bool = False) -> str:
        mid = (
            ("### 第 2 页｜关键证据\n**讲法**：先看证据。\n### 第 3 页｜核心结论\n**讲法**：再给结论。\n")
            if swapped
            else ("### 第 2 页｜核心结论\n**讲法**：先说核心结论。\n### 第 3 页｜关键证据\n**讲法**：说明关键证据。\n")
        )
        return (
            "# 讲稿：对齐与导航闭环（合成）\n\n"
            "### 第 1 页｜目录\n**讲法**：总览结构。\n" + mid + "### 第 4 页｜补充口径说明\n**讲法**：说明口径细节。\n"
        )

    report, script = case / "report.html", case / "script.md"
    report.write_text(build_html(), encoding="utf-8")
    script.write_text(build_script(), encoding="utf-8")

    def sha_file(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def cli(tool, *args, expect=0):
        done = subprocess.run(
            [sys.executable, str(scripts / tool), *map(str, args)], env=env, capture_output=True, text=True, timeout=60
        )
        if expect is not None:
            assert done.returncode == expect, (
                f"{tool} 退出码 {done.returncode}（期望 {expect}）：{done.stderr or done.stdout}"
            )
        return done

    record_path = case / "report-record.json"
    record = {
        "schema": "ae-report-record/1",
        "generatedAt": "2026-11-16T10:00:00+08:00",
        "summary": "合成季度汇报：验证生成前对齐、补充页排除与双向导航闭环。",
        "request": {
            "purpose": "管理层季度汇报",
            "audience": "管理层",
            "coreQuestions": ["三季度收入是否增长"],
            "length": "3 页",
            "script": "yes",
            "lengthSpec": {"nature": "hard", "includeSupplements": False},
            "qa": {
                "used": True,
                "tool": "ask_question",
                "asked": ["density", "visual", "navigation"],
                "unanswered": [],
            },
            "alignment": {
                "density": {"value": "standalone", "source": "user", "status": "confirmed"},
                "visual": {
                    "value": "report-base 默认版式",
                    "source": "delegated",
                    "status": "confirmed",
                    "basis": "委派 Agent 按默认基础样式排版",
                },
                "navigation": {"value": "summary-toc + bidirectional", "source": "user", "status": "confirmed"},
            },
        },
        "sources": [
            {
                "path": "materials/q3-notes.md",
                "status": "read",
                "coverage": "全文",
                "sha256": sha_file(material),
                "note": "",
            }
        ],
        "method": {"kind": "builtin", "name": "annotation-everything 内置范式", "version": "0.9.0", "unavailable": []},
        "links": {
            "report": "report.html",
            "script": "script.md",
            "sha256": {"report": sha_file(report), "script": sha_file(script)},
            "sourceNote": "materials/q3-notes.md",
        },
        "findings": [
            {
                "claim": "三季度收入同比增长 12%",
                "type": "calculation",
                "sources": ["materials/q3-notes.md"],
                "pages": ["sum"],
                "refs": [
                    {
                        "path": "materials/q3-notes.md",
                        "locator": "第 3 行",
                        "quote": "三季度收入 112 万元，上年同期 100 万元",
                        "found": True,
                    }
                ],
                "support": "supported",
                "basis": "对比材料原文两期收入并复算 percent-change",
                "calculation": {
                    "op": "percent-change",
                    "inputs": {"a": 100, "b": 112},
                    "expected": 12,
                    "unit": "万元",
                    "period": "2025Q3 对 2024Q3",
                    "definition": "对上年同期增长百分比",
                    "inputLocations": {
                        "a": "materials/q3-notes.md 第 3 行：100",
                        "b": "materials/q3-notes.md 第 3 行：112",
                    },
                },
            }
        ],
        "gaps": [],
        "checks": (
            [
                {"id": cid, "kind": "content", "status": "pass", "scope": "全部", "note": "合成闭环"}
                for cid in (
                    "content.requirements",
                    "content.claims",
                    "content.fact-vs-inference",
                    "content.units-dates",
                    "content.numbers-charts",
                    "content.cross-page",
                    "content.script-consistency",
                    "content.open-questions",
                )
            ]
            + [
                {"id": cid, "kind": "structure", "status": "pass", "scope": "全部", "note": "合成闭环"}
                for cid in (
                    "structure.flow",
                    "structure.headings",
                    "structure.claim-support",
                    "structure.dup-gaps",
                    "structure.length",
                )
            ]
            + [
                {
                    "id": "visual.pages",
                    "kind": "visual",
                    "status": "pass",
                    "scope": "全部 4 页",
                    "note": "合成渲染检查",
                    "pages": [],
                }
            ]
        ),
        "openItems": [],
        "verdict": {"draftComplete": True, "deliverable": True},
    }
    review = case / "align-review"
    cli(
        "build_viewer.py",
        "--report",
        str(report),
        "--script",
        str(script),
        "--out",
        str(review),
        "--name",
        "对齐与导航闭环",
        "--no-scan-skills",
    )

    port = free_port()
    server = start_server(review, port, scripts=scripts)
    ctx = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server", condition="对齐与导航场景进入服务模式")
        sec_btns = page.locator("#secs button")
        ok(sec_btns.count() == 2, f"多板块目录推断出 2 个板块按钮（实际 {sec_btns.count()}）")
        sec_btns.nth(1).click()
        wait_dom(page, JS_PAGE_IS, 5, arg=4, condition="点击补充材料板块跳到第 4 页")
        ok(not page.locator("#prevBack").is_disabled(), "跨页跳转后「返回上一浏览页」按钮启用")
        page.click("#prevBack")
        wait_dom(page, JS_PAGE_IS, 5, arg=1, condition="点击返回上一浏览页回到第 1 页")
        go_page(page, 2)
        page.locator("#host #to-ev").click()
        wait_dom(page, JS_PAGE_IS, 5, arg=3, condition="结论页点击 #page-ev-detail 跳到证据页")
        page.locator("#host #back-sum").click()
        wait_dom(page, JS_PAGE_IS, 5, arg=2, condition="证据页双向链接返回对应结论页")
        evidence = measure_report_views(page, report, count=4)
        ok(all(not e["issues"] for e in evidence), "独立报告与对照页 4 页均无溢出")
        go_page(page, 2)
        add_note(page, "保留结论跳转与口径说明", pin=(0.5, 0.4))
        ok(wait_until(lambda: len(disk_notes(review)) == 1, page, 5), "重排前批注落盘")
    finally:
        stop(server)
        ctx.close()

    record["checks"][-1]["pages"] = evidence
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bind_verified_inputs({"report": report, "script": script, "record": record_path})
    checked = json.loads(
        cli(
            "report_check.py",
            str(report),
            "--script",
            str(script),
            "--record",
            str(record_path),
            "--locale",
            "zh-CN",
            "--json",
        ).stdout
    )
    ok(
        checked["verdict"]["deliverable"] is True
        and checked["record"]["length"]["countedPages"] == 3
        and checked["record"]["length"]["supplementPages"] == 1,
        "排除补充页后硬上限 3 页检查通过且 record.alignment / report.navigation 通过",
    )

    # 重排页面顺序并 rebuild：验证页面键与批注随页面搬迁，双向链接与板块导航继续准确
    report.write_text(build_html(swapped=True), encoding="utf-8")
    script.write_text(build_script(swapped=True), encoding="utf-8")
    cli("build_viewer.py", "--rebuild", str(review), "--no-scan-skills")
    moved = disk_notes(review)[0]
    ok(
        moved["key"] == "sum" and moved["page"] == 3,
        f"重排 rebuild 后批注跟随稳定页面键 sum 到第 3 页（actual page={moved['page']}）",
    )
    port2 = free_port()
    server2 = start_server(review, port2, scripts=scripts)
    ctx2 = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
    try:
        page2 = ctx2.new_page()
        page2.goto(f"http://127.0.0.1:{port2}/")
        wait_mode(page2, "server", condition="rebuild 后对齐场景重新进入服务模式")
        go_page(page2, 3)
        page2.locator("#host #to-ev").click()
        wait_dom(page2, JS_PAGE_IS, 5, arg=2, condition="重排后 #page-ev-detail 跳到新第 2 页")
        ok(True, "重排并 rebuild 后跨页双向跳转准确到达目标页")
    finally:
        stop(server2)
        ctx2.close()


# 编号与计数的合成审阅：第 3 页两条未处理 + 一条已处理（都带标注），第 4 页两条未处理（一条带标注），
# 第 5 页一条待复核。标点与框在同一页统一按出现顺序编号，已处理的不被排除在编号之外。
POLL_NUMBERING_NOTES = [
    {
        "id": "numpin000000001",
        "page": 3,
        "title": "结论",
        "target": "报告",
        "text": "编号甲（点）",
        "quote": "",
        "quoteFrom": "",
        "pin": {"x": 10, "y": 10},
        "status": "open",
        "at": "2026-10-01T00:00:01Z",
    },
    {
        "id": "numreg000000002",
        "page": 3,
        "title": "结论",
        "target": "报告",
        "text": "编号乙（框）",
        "quote": "",
        "quoteFrom": "",
        "region": {"x": 20, "y": 20, "w": 30, "h": 30},
        "anchor": "table「渠道」",
        "status": "open",
        "at": "2026-10-01T00:00:02Z",
    },
    {
        "id": "numres000000003",
        "page": 3,
        "title": "结论",
        "target": "讲稿",
        "text": "编号丙（已处理）",
        "quote": "",
        "quoteFrom": "",
        "pin": {"x": 40, "y": 40},
        "status": "resolved",
        "resolution": "已改好",
        "resolvedBy": "claude",
        "resolvedAt": "2026-10-02T00:00:00Z",
        "at": "2026-10-01T00:00:03Z",
    },
    {
        "id": "numopen00000004",
        "page": 4,
        "title": "成本",
        "target": "报告",
        "text": "编号丁",
        "quote": "",
        "quoteFrom": "",
        "status": "open",
        "at": "2026-10-01T00:00:04Z",
    },
    {
        "id": "numpin000000005",
        "page": 4,
        "title": "成本",
        "target": "报告",
        "text": "编号戊（点）",
        "quote": "",
        "quoteFrom": "",
        "pin": {"x": 50, "y": 50},
        "status": "open",
        "at": "2026-10-01T00:00:05Z",
    },
    {
        "id": "numdrf000000006",
        "page": 5,
        "title": "下一步",
        "target": "报告",
        "text": "编号己（待复核）",
        "quote": "",
        "quoteFrom": "",
        "status": "drafted",
        "draftBatch": 1,
        "draftedBy": "claude",
        "draftedAt": "2026-10-02T00:00:00Z",
        "resolution": "初改说明",
        "at": "2026-10-01T00:00:06Z",
    },
]

# 提交状态与续看提示重画时都会重写这几个节点。用 MutationObserver 数 DOM 改动，
# 不碰页面内部函数，所以「没有重画」是外部可观察的行为。
REPAINT_WATCH = """() => {
  window.__repaint = {handState: 0, agentDelivery: 0, resumeText: 0};
  const bump = key => () => { window.__repaint[key] += 1; };
  [['handState', 'handState'], ['agentDelivery', 'agentDelivery'], ['resumeText', 'resumeText']]
    .forEach(pair => {
      const el = document.getElementById(pair[0]);
      if (el) new MutationObserver(bump(pair[1])).observe(el, {childList: true, subtree: true, characterData: true});
    });
}"""


def read_repaint_counter(page):
    """读一次重画计数；多让出一个任务边界，排队的微任务（Observer 回调）随之一并跑完。"""
    return page.evaluate("() => new Promise(r => setTimeout(() => r(window.__repaint), 0))")


def write_json_atomic(path: Path, data) -> None:
    """原子替换 JSON 文件：读者不会看到写了一半的内容。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def mark_notes(d: Path, resolved_id: str, drafted_id: str) -> None:
    """按真实存储操作把两条合成批注标成「已处理」和「已初改·待复核」（notes_store 的同一入口）。"""
    code = (
        "import sys;sys.path.insert(0,sys.argv[1]);import notes_store as s;from pathlib import Path;"
        "d=Path(sys.argv[2]);"
        "s.set_status(d,sys.argv[3],'resolved',resolution='已改好',by='claude');"
        "s.set_status(d,sys.argv[4],'drafted',by='claude')"
    )
    subprocess.run(
        [sys.executable, "-c", code, str(SCRIPTS), str(d), resolved_id, drafted_id], check=True, capture_output=True
    )


def poll_repaint_numbering(page, d: Path):
    """跳页选项计数、卡片标注序号与页面标点编号，与改动前在同一合成审阅上逐项一致。"""
    ok(
        wait_until(lambda: len(disk_notes(d)) == len(POLL_NUMBERING_NOTES), page, 10, condition="合成批注已在磁盘上"),
        "编号：合成批注写入审阅目录",
    )
    labels = wait_until(
        lambda: (lambda ls: ls if "）" in ls[2] else None)(
            page.evaluate("() => [...document.getElementById('jump').options].map(o => o.textContent)")
        ),
        page,
        10,
        condition="跳页选项带上每页计数",
    )
    ok(
        labels == ["第 1 页", "第 2 页", "第 3 页（批注 2）", "第 4 页（批注 2）", "第 5 页（待复核 1）", "第 6 页"],
        "跳页选项的计数与改动前一致（%s）" % (labels,),
    )
    go_page(page, 3)
    pins = page.evaluate(
        "() => [...document.querySelector('#host').shadowRoot.querySelectorAll('.ae-pin')].map(e => e.textContent)"
    )
    regions = page.evaluate(
        "() => [...document.querySelector('#host').shadowRoot"
        ".querySelectorAll('.ae-region .lbl')].map(e => e.textContent)"
    )
    ok(
        pins == ["1", "3"] and regions == ["2"],
        "第 3 页的标点与框按出现顺序编号，已处理的不跳过（标点 %s、框 %s）" % (pins, regions),
    )
    metas = page.evaluate(
        "() => Object.fromEntries([...document.querySelectorAll('#nlist [data-note]')]"
        ".map(c => [c.dataset.note, c.querySelector('.meta').textContent]))"
    )
    ok(
        "标点 1" in metas.get("numpin000000001", "")
        and "框选 2" in metas.get("numreg000000002", "")
        and "标点 3" in metas.get("numres000000003", ""),
        "卡片上的标注序号与页面标点编号一致（%s）" % (metas,),
    )


def poll_repaint_checks(browser, tmp: Path):
    """场景 poll-repaint：轮询数据不变不重画，其他触发点照旧立即更新（详见 e2e_scenarios 注册表）。"""
    # ---------- 编号与计数 ----------
    ndir = tmp / "poll_repaint_numbering"
    build(ndir, name="poll-repaint-numbering")
    write_disk_notes(ndir, POLL_NUMBERING_NOTES)
    mark_notes(ndir, "numres000000003", "numdrf000000006")
    port = free_port()
    srv = start_server(ndir, port)
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        ok(wait_mode(page, "server"), "编号：经服务打开")
        poll_repaint_numbering(page, ndir)
    finally:
        ctx.close()
        stop(srv)

    # ---------- 轮询带来的提交状态与续看提示 ----------
    d = tmp / "poll_repaint"
    build(d, name="poll-repaint")
    port = free_port()
    srv = start_server(d, port)
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        ok(wait_mode(page, "server"), "轮询：经服务打开")
        go_page(page, 3)
        add_note(page, "轮询场景的合成批注")
        ok(
            wait_until(
                lambda: any(n["text"] == "轮询场景的合成批注" for n in disk_notes(d)), page, 5, condition="批注落盘"
            ),
            "轮询：先写一条合成批注",
        )
        page.click("#handBtn")
        page.fill("#handMsg", "合成附言：先改第 3 页")
        page.click("#doHand")
        ok(
            wait_until(
                lambda: (
                    (d / "handoff.json").exists()
                    and json.loads((d / "handoff.json").read_text())["items"][-1]["message"] == "合成附言：先改第 3 页"
                ),
                page,
                8,
                condition="提交与附言落盘",
            ),
            "轮询：交给 Agent 一批",
        )
        nid = [n for n in disk_notes(d) if n["text"] == "轮询场景的合成批注"][0]["id"]
        subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), "claim", str(d)], check=True, capture_output=True)
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "resolve",
                str(d),
                nid,
                "--note",
                "标题缩短了",
                "--by",
                "claude",
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "done", str(d), "--summary", "第 3 页已改"],
            check=True,
            capture_output=True,
        )
        ok(
            wait_until(
                lambda: "Agent 已处理 · 第 1 批（解决 1 条）" in page.inner_text("#handState"),
                page,
                10,
                condition="轮询应用收尾状态",
            ),
            "轮询：代理收尾后提交状态经轮询更新",
        )
        go_page(page, 2)
        page.evaluate(REPAINT_WATCH)
        before = read_repaint_counter(page)
        ok(
            wait_poll(page, 12, condition="第一次轮询往返") and wait_poll(page, 12, condition="第二次轮询往返"),
            "轮询：期间发生两次轮询往返",
        )
        after = read_repaint_counter(page)
        ok(before == after, "轮询数据不变时不重画提交状态与续看提示（%s → %s）" % (before, after))
        # 最新一批只改摘要字段：提交状态照旧重画（handSig 那几个字段没变也要画）
        hand = json.loads((d / "handoff.json").read_text())
        hand["items"][-1]["summary"] = "改后的合成摘要"
        write_json_atomic(d / "handoff.json", hand)
        ok(
            wait_until(
                lambda: "改后的合成摘要" in (page.get_attribute("#handState", "title") or ""),
                page,
                12,
                condition="轮询应用改后的摘要",
            ),
            "最新一批只改摘要字段时，提交状态重画",
        )
        # 本地写批注、翻页、切换界面语言：续看提示仍立即更新（不等下一轮轮询）
        go_page(page, 4)
        add_note(page, "轮询后的本地批注")
        ok("上次批注到第 4 页" in page.inner_text("#resume"), "轮询数据不变时，本地写一条批注后续看提示立即更新")
        go_page(page, 2)
        ok(
            "上次批注到第 4 页" in page.inner_text("#resume") and page.is_visible("#resumeGo"),
            "轮询数据不变时，翻页后续看提示立即更新",
        )
        page.select_option("#localePick", "en")
        ok("Last annotation on page 4" in page.inner_text("#resume"), "轮询数据不变时，切换界面语言后续看提示立即更新")
        page.select_option("#localePick", "zh-CN")
    finally:
        ctx.close()
        stop(srv)

    # ---------- 别的标签页写批注：storage 事件后本页提示更新 ----------
    fdir = tmp / "poll_repaint_file"
    build(fdir, name="poll-repaint-file")
    url = (fdir / "index.html").as_uri()
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.goto(url)
        ok("本地文件模式" in page.inner_text("#mode"), "storage：file:// 打开")
        ok(not page.is_visible("#resume"), "storage：没有批注时不显示续看提示")
        page2 = ctx.new_page()
        page2.goto(url)
        go_page(page2, 4)
        add_note(page2, "另一个标签页的批注")
        ok(
            wait_until(
                lambda: "上次批注到第 4 页" in page.inner_text("#resume"),
                page,
                10,
                condition="storage 事件后续看提示更新",
            ),
            "storage：别的标签页写批注后，本页的续看提示立即更新",
        )
        page2.close()
        legacy = [
            {
                "id": "stgold000000001",
                "page": 4,
                "title": "成本",
                "target": "报告",
                "text": "旧版批注甲",
                "quote": "",
                "quoteFrom": "",
                "pin": None,
                "at": "2026-10-27T01:00:00Z",
            },
            {
                "id": "stgold000000002",
                "page": 5,
                "title": "下一步",
                "target": "讲稿",
                "text": "旧版批注乙",
                "quote": "",
                "quoteFrom": "",
                "pin": None,
                "at": "2026-10-27T01:01:00Z",
            },
        ]
        page.evaluate("v => localStorage.setItem('v7viewer.notes.viewer_r2', JSON.stringify(v))", legacy)
        page.reload()
        ok(
            wait_until(
                lambda: page.is_visible("#legacyBtn") and "（2）" in page.inner_text("#legacyBtn"),
                page,
                10,
                condition="发现 2 条旧版批注",
            ),
            "storage：发现旧版对照页的 2 条批注，显示导入按钮",
        )
        page3 = ctx.new_page()
        page3.goto(url)
        go_page(page3, 4)
        add_note(page3, "旧版批注甲")  # 同页、同对象、同正文：与旧版那条去重键相同
        ok(
            wait_until(
                lambda: not page.is_visible("#legacyBtn") or "（1）" in page.inner_text("#legacyBtn"),
                page,
                12,
                condition="storage 事件后旧批注提示更新",
            ),
            "storage：别的标签页写下同内容批注后，本页的旧批注提示更新",
        )
        page3.close()
    finally:
        ctx.close()


def analysis_smoke_checks(browser, tmp: Path):
    """从源批注发起分析、确认和作答、交出、转出草稿并确认的真实页面闭环。"""
    review = tmp / "analysis-smoke"
    build(review, name="合成分析审阅")
    server = start_server(review, free_port())
    port = json.loads((review / ".annotation-server.json").read_text())["port"]
    context = browser.new_context(viewport={"width": 1440, "height": 1000})

    def cli(*args, stdin=None):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), *args], input=stdin, capture_output=True, text=True, timeout=15
        )
        if result.returncode:
            raise RuntimeError(result.stderr + result.stdout)
        return json.loads(result.stdout)

    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server")
        page.wait_for_function("() => analysisSupported")
        add_note(page, "增长主要来自新客，这个结论站得住吗？")
        page.click("#handBtn")
        page.click("#doHand")
        page.wait_for_function("() => hand?.latest?.status==='pending'")
        page.locator('#nlist [data-act="analysis-start"]').click()
        page.wait_for_selector("#analysisMain:not([hidden])")
        ok(page.url.endswith("#analysis"), "从批注发起后切到 #analysis")
        ok("增长主要来自新客" in page.inner_text("#analysisFocus"), "分析顶部保留焦点问题")
        ok(disk_notes(review)[0]["status"] == "held", "源批注搁住，不再属于待改稿")
        page.select_option("#localePick", "en")
        ok(page.inner_text("#handBtn") == "Hand to the agent for analysis", "分析模式主按钮按英文显示")
        selection = page.evaluate("({page:i,line:analysisState.line})")
        card = page.locator("#analysisBody [data-analysis-page]").first
        referenced_page = int(card.get_attribute("data-analysis-page"))
        expected_page = page.evaluate(
            """number=>{const copy=document.createElement('div');
            copy.innerHTML=SECT[P.findIndex(page=>page.n===number)];return copy.innerHTML}""",
            referenced_page,
        )
        card.click()
        page.wait_for_selector("#analysisPageDialog.on")
        preview = page.locator("#analysisPageHost").evaluate(
            "host=>host.shadowRoot.getElementById('ae-stage').innerHTML"
        )
        ok(
            preview == expected_page and page.locator("#analysisPageDialog iframe").count() == 0,
            "引用页浮层复用正确的内嵌报告页，不创建 iframe",
        )
        ok(page.evaluate("({page:i,line:analysisState.line})") == selection, "预览引用页不改变报告当前页或分析线")
        page.keyboard.press("Escape")
        page.wait_for_selector("#analysisPageDialog.on", state="hidden")
        ok(
            page.url.endswith("#analysis") and page.locator("#analysisMain").is_visible(),
            "Esc 只关闭引用页浮层并留在本轮分析",
        )

        opening = cli("claim", str(review), "--events", "analysis", "--round", "1", "--by", "Synthetic")
        proposal = [
            {
                "key": "caliber",
                "text": "采用年度还是季度口径？",
                "short": "核验口径",
                "recommend": "annual",
                "options": [{"id": "annual", "label": "年度"}, {"id": "quarter", "label": "季度"}],
            }
        ]
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            "1",
            "--base-rev",
            str(opening["baseRev"]),
            "--proposals",
            "-",
            "--note",
            "先确认核验口径。",
            stdin=json.dumps(proposal, ensure_ascii=False),
        )
        page.wait_for_selector('#analysisBody [data-key="S:caliber"][data-kind="accept"]')
        page.locator('#analysisBody [data-key="S:caliber"][data-kind="accept"]').click()
        page.wait_for_selector('#analysisBody [data-key^="Q:"][data-kind="accept"]')
        ok("核验口径" in page.inner_text("#analysisTree"), "确认提议后问题进入树")
        page.locator('#analysisBody [data-key^="Q:"][data-kind="accept"]').click()
        page.wait_for_selector("#analysisBody .analysis-answers")
        page.click("#handBtn")
        # POST 先更新当前轮次，随后 GET 才回读队列。等两者对应再核对实际显示。
        page.wait_for_function(
            """() => {
                const round = analysisCurrentRound(analysisState);
                return round?.seq === 2 && round.status === 'submitted' && analysisQueue.submitted === 1;
            }"""
        )
        ok(
            page.is_visible("#analysisQueue") and "waiting 1" in page.inner_text("#analysisQueue"),
            "分析队列独立显示等待轮次",
        )
        claimed = cli("claim", str(review), "--events", "analysis", "--round", "2", "--by", "Synthetic")
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            "2",
            "--base-rev",
            str(claimed["baseRev"]),
            "--proposals",
            "-",
            "--note",
            "经核验采用年度口径。",
            stdin="[]",
        )
        page.wait_for_function("() => analysisState?.rounds?.[1]?.status==='done'")
        page.locator('#analysisBody [data-analysis-act="convert"]').click()
        page.fill("#analysisDraftText", "将增长结论改为经核验的年度口径。")
        page.click("#analysisDraftCreate")
        page.wait_for_selector('#analysisBody [data-analysis-act="confirm"]')
        ok(len(disk_notes(review)) == 1, "草稿确认前不进入批注存储")
        page.locator('#analysisBody [data-analysis-act="confirm"]').click()
        page.wait_for_function("() => analysisState?.sourceState==='resolved'")
        notes_after = disk_notes(review)
        ok(
            len(notes_after) == 2 and notes_after[0]["status"] == "resolved" and notes_after[1]["status"] == "open",
            "确认草稿后新增未处理批注并处理源批注",
        )
        handoff = json.loads((review / "handoff.json").read_text())
        ok(
            len(handoff["items"]) == 1 and handoff["items"][0]["status"] == "void",
            "源批注移出空批后批次作废，转出新批注不自动提交改稿",
        )
        page.reload()
        page.wait_for_selector("#analysisMain:not([hidden])")
        page.wait_for_function("() => analysisState?.sourceState==='resolved'")
        ok(
            page.url.endswith("#analysis") and "Round 2" in page.inner_text("#analysisTimeline"),
            "刷新仍保持分析模式，问答时间线可回看",
        )
        page.click("#annotationMode")
        page.wait_for_function("() => !document.body.classList.contains('analysis-mode')")
        ok(page.inner_text("#handBtn") == "Hand to the agent for revision", "回到批注后主按钮改为改稿")

        # #112：从页发起无源分析，原话草稿跨语言/轮询保留，查证/假设与搁置区接通。
        page.click("#pageAnalysisStart")
        page.fill("#analysisStartText", "本页的合成结论是否可靠？")
        page.click("#analysisStartCreate")
        page.wait_for_function("() => analysisState?.focus==='本页的合成结论是否可靠？'")
        ok(len(disk_notes(review)) == 2, "从页发起分析不伪造或搁住批注")
        opening_seq = page.evaluate("analysisCurrentRound(analysisState).seq")
        opening = cli("claim", str(review), "--events", "analysis", "--round", str(opening_seq), "--by", "Synthetic")
        proposals = [
            {
                "key": key,
                "text": text,
                "short": text,
                "recommend": "a",
                "options": [{"id": "a", "label": "合成推荐"}, {"id": "b", "label": "合成备选"}],
            }
            for key, text in (("text", "采用哪个口径？"), ("park", "是否另查旁支？"), ("verify", "原始材料记载多少？"))
        ]
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            str(opening_seq),
            "--base-rev",
            str(opening["baseRev"]),
            "--proposals",
            "-",
            stdin=json.dumps(proposals, ensure_ascii=False),
        )
        for key in ("text", "park", "verify"):
            page.wait_for_selector(f'#analysisBody [data-key="S:{key}"][data-kind="accept"]')
            page.locator(f'#analysisBody [data-key="S:{key}"][data-kind="accept"]').click()
        text_question = page.locator('[data-analysis-item="Q:n1"]')
        text_question.locator("summary").click()
        text_question.locator("textarea").fill("按月核验，保留异常月份。")
        page.select_option("#localePick", "zh-CN")
        page.evaluate("analysisRenderKey='';renderAnalysis()")
        ok(
            page.input_value('[data-analysis-item="Q:n1"] textarea') == "按月核验，保留异常月份。",
            "自由文本草稿跨语言切换与重绘保留",
        )
        page.locator('[data-key="Q:n1"][data-kind="text"]').click()
        page.wait_for_function("() => !!analysisState?.nodes?.n1?.decision")
        page.locator('[data-key="Q:n2"][data-kind="park"]').click()
        page.wait_for_function("() => analysisState?.nodes?.n2?.status==='parked'")
        ok("是否另查旁支" in page.inner_text("#analysisParkedSide"), "旁支进入侧栏搁置区")
        page.locator('[data-key="Q:n3"][data-kind="verify"]').click()
        page.wait_for_function("() => analysisCurrentRound(analysisState)?.answers?.['Q:n3']?.kind==='verify'")
        ok(
            page.evaluate("analysisCurrentRound(analysisState).answers['Q:n3'].allowExternal===false"),
            "页面查证默认不允许外部资料",
        )
        round_seq = page.evaluate("analysisCurrentRound(analysisState).seq")
        decision_id = page.evaluate("analysisState.nodes.n1.decision")
        page.click("#handBtn")
        page.wait_for_function("() => analysisCurrentRound(analysisState)?.status==='submitted'")
        claimed = cli("claim", str(review), "--events", "analysis", "--round", str(round_seq), "--by", "Synthetic")
        payload = {
            "proposals": [],
            "assumptions": [{"key": "scope", "text": "各月统计范围一致。", "decisions": [decision_id]}],
            "facts": [{"key": "revenue", "text": "合成底稿记载收入为120。", "source": "合成底稿第2页", "node": "n3"}],
        }
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            str(round_seq),
            "--base-rev",
            str(claimed["baseRev"]),
            "--proposals",
            "-",
            stdin=json.dumps(payload, ensure_ascii=False),
        )
        page.wait_for_selector('[data-key="A:a1"][data-kind="accept"]')
        page.locator('[data-key="A:a1"][data-kind="accept"]').click()
        page.wait_for_function("() => analysisState?.assumptions?.a1?.confirmed?.main==='confirmed'")
        page.click('[data-analysis-tab="facts"]')
        ok("收入为120" in page.inner_text("#analysisFacts"), "查证事实与出处在底部页签显示")
        page.click('[data-analysis-tab="assumptions"]')
        ok("各月统计范围一致" in page.inner_text("#analysisAssumptions"), "假设按线确认并可回看")
        page.click('[data-analysis-status="pause"]')
        page.wait_for_function("() => analysisState?.status==='paused'")
        page.click('[data-analysis-status="activate"]')
        page.wait_for_function("() => analysisState?.status==='active'")
    finally:
        context.close()
        stop(server)


def analysis_ui_checks(browser, tmp: Path):
    """两个模式的提交文案、分析标识隐藏与旧服务退化；只用合成内容。"""
    review = tmp / "analysis-ui"
    build(review, name="合成分析界面核对", locale="en")
    server = start_server(review, free_port())
    port = json.loads((review / ".annotation-server.json").read_text())["port"]
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="en-US")

    def cli(*args, stdin=None):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), *args], input=stdin, capture_output=True, text=True, timeout=15
        )
        if result.returncode:
            raise RuntimeError(result.stderr + result.stdout)
        return json.loads(result.stdout)

    def without_analysis(route):
        response = route.fetch()
        data = response.json()
        data["features"] = [feature for feature in data.get("features", []) if feature != "analysis"]
        route.fulfill(response=response, json=data)

    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        wait_mode(page, "server")
        page.wait_for_function("() => analysisSupported")
        add_note(page, "合成待改稿批注，保留在批注模式。")
        for locale, label in (("en", "Hand to the agent for revision"), ("zh-CN", "交给 Agent 改稿")):
            page.select_option("#localePick", locale)
            ok(page.inner_text("#handBtn") == label, f"{locale} 批注模式主按钮明确用于改稿")
            page.click("#handBtn")
            page.wait_for_selector("#hand.on")
            ok(page.inner_text("#doHandLabel") == label, f"{locale} 批注提交窗口保留改稿文案")
            page.keyboard.press("Escape")

        page.click("#pageAnalysisStart")
        page.fill("#analysisStartText", "合成增长判断采用哪个口径？")
        page.click("#analysisStartCreate")
        page.wait_for_function("() => analysisState?.focus==='合成增长判断采用哪个口径？'")
        opening_seq = page.evaluate("analysisCurrentRound(analysisState).seq")
        opening = cli("claim", str(review), "--events", "analysis", "--round", str(opening_seq), "--by", "Synthetic")
        proposal = [
            {
                "key": "private-ui-question",
                "text": "采用年度还是季度口径？",
                "short": "合成口径问题",
                "recommend": "annual",
                "options": [{"id": "annual", "label": "年度"}, {"id": "quarter", "label": "季度"}],
            }
        ]
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            str(opening_seq),
            "--base-rev",
            str(opening["baseRev"]),
            "--proposals",
            "-",
            stdin=json.dumps(proposal, ensure_ascii=False),
        )
        page.wait_for_selector('[data-key="S:private-ui-question"][data-kind="accept"]')
        page.locator('[data-key="S:private-ui-question"][data-kind="accept"]').click()
        question = page.locator('#analysisBody [data-analysis-item^="Q:"]').first
        question.wait_for()
        question_key = question.get_attribute("data-analysis-item")
        node_id = question_key[2:]
        question.locator('[data-kind="accept"]').click()
        page.wait_for_function("id=>!!analysisState?.nodes?.[id]?.decision", arg=node_id)
        round_seq = page.evaluate("analysisCurrentRound(analysisState).seq")
        decision = page.evaluate("id=>analysisState.nodes[id].decision", node_id)
        page.click("#handBtn")
        page.wait_for_function("() => analysisCurrentRound(analysisState)?.status==='submitted'")
        claimed = cli("claim", str(review), "--events", "analysis", "--round", str(round_seq), "--by", "Synthetic")
        payload = {
            "proposals": [],
            "assumptions": [
                {"key": "private-ui-assumption", "text": "合成两期统计范围一致。", "decisions": [decision]}
            ],
        }
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            str(round_seq),
            "--base-rev",
            str(claimed["baseRev"]),
            "--proposals",
            "-",
            stdin=json.dumps(payload, ensure_ascii=False),
        )
        assumption_question = page.locator('#analysisBody [data-analysis-item^="A:"]').first
        assumption_question.wait_for()
        assumption_id = assumption_question.get_attribute("data-analysis-item")[2:]
        assumption_question.locator('[data-kind="accept"]').click()
        page.wait_for_function("id=>analysisState?.assumptions?.[id]?.confirmed?.main==='confirmed'", arg=assumption_id)
        round_seq = page.evaluate("analysisCurrentRound(analysisState).seq")
        page.click("#handBtn")
        page.wait_for_function("() => analysisCurrentRound(analysisState)?.status==='submitted'")
        claimed = cli("claim", str(review), "--events", "analysis", "--round", str(round_seq), "--by", "Synthetic")
        payload = {
            "proposals": [],
            "deadEnds": [
                {
                    "key": "private-ui-dead-end",
                    "kind": "option",
                    "node": node_id,
                    "option": "quarter",
                    "reason": "合成季度口径缺少可比范围。",
                    "assumptions": [assumption_id],
                }
            ],
        }
        cli(
            "analysis-writeback",
            str(review),
            "--round",
            str(round_seq),
            "--base-rev",
            str(claimed["baseRev"]),
            "--proposals",
            "-",
            stdin=json.dumps(payload, ensure_ascii=False),
        )
        page.wait_for_selector('#analysisBody [data-key^="D:"][data-kind="accept"]')
        page.click('[data-analysis-tab="assumptions"]')
        for locale, analysis_label, revision_label in (
            ("en", "Hand to the agent for analysis", "Hand to the agent for revision"),
            ("zh-CN", "交给 Agent 分析", "交给 Agent 改稿"),
        ):
            page.select_option("#localePick", locale)
            ok(page.inner_text("#handBtn") == analysis_label, f"{locale} 分析模式主按钮明确用于分析")
            visible = " ".join(
                page.inner_text(selector) for selector in ("#analysisSidebar", "#analysisMain", "#analysisPanel")
            )
            private_ids = page.evaluate("""() => [analysisState.id,...Object.keys(analysisState.nodes),
                ...Object.keys(analysisState.decisions),...Object.keys(analysisState.assumptions),...Object.keys(analysisState.deadEnds),
                ...analysisState.rounds.flatMap(round=>(round.items||[]).map(item=>item.key)),
                'private-ui-question','private-ui-assumption','private-ui-dead-end']""")
            ok(
                all(identifier not in visible for identifier in private_ids),
                f"{locale} 分析可见内容只显示原话和自然名称",
            )
            page.click("#annotationMode")
            page.wait_for_function("() => !document.body.classList.contains('analysis-mode')")
            ok(page.inner_text("#handBtn") == revision_label, f"{locale} 回到批注恢复改稿文案")
            page.click("#analysisMode")
            page.wait_for_selector("#analysisMain:not([hidden])")

        page.route("**/api/notes", without_analysis)
        page.reload()
        wait_mode(page, "server")
        page.wait_for_function("() => analysisChecked&&!analysisSupported")
        ok(
            page.locator("#modeSwitch").is_hidden()
            and page.locator("#pageAnalysisStart").is_hidden()
            and page.locator("#analysisMain").is_hidden(),
            "旧服务隐藏分析切换与发起入口",
        )
        page.wait_for_function("() => !busy")
        page.evaluate("() => poll()")  # 再完成一轮真实轮询，升级提示仍应可读，不能只捕获瞬时文字。
        upgrade_text, revision_label = page.inner_text("#toast"), page.inner_text("#handBtn")
        ok(
            "本地服务不支持分析" in upgrade_text and revision_label == "交给 Agent 改稿",
            f"旧服务安全退回批注模式并给出可读的升级提示（实际提示 {upgrade_text!r}，按钮 {revision_label!r}）",
        )
        add_note(page, "合成旧服务批注仍可保存。")
        ok(
            wait_dom(page, "() => notes.some(note=>note.text==='合成旧服务批注仍可保存。')&&!pend.get().length", 8)
            and len(disk_notes(review)) == 2,
            "不支持分析时原批注流程仍可使用",
        )
    finally:
        try:
            # 先等拦截响应读完，避免关闭上下文的错误泄漏到下一场景。
            for routed_page in context.pages:
                routed_page.unroute_all(behavior="wait")
        finally:
            context.close()
            stop(server)


def video_cli(script, *args, data=None, expect_success=True):
    """视频场景只经产品 CLI 构建、绑定、领取和交回，保留失败诊断。"""
    result = subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        input=json.dumps(data, ensure_ascii=False) if data is not None else None,
        text=True,
        capture_output=True,
        timeout=30,
    )
    if (result.returncode == 0) != expect_success:
        raise AssertionError(f"{script.name} {args}: exit {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


def video_demo_movies(browser, tmp):
    """用样例的原图和 PCM 编码可在 Chrome 中解码的 H.264/AAC，不依赖 Node 工程的安装状态。"""
    movies = {}
    image_page = browser.new_page(viewport={"width": 640, "height": 360}, device_scale_factor=1)
    try:
        for version, intro in (("V1", 0), ("V2", 12), ("V3", 12)):
            sources = tmp / version
            video_cli(
                ROOT / "fixtures/video/make_demos.py",
                sources,
                "--engine",
                "hyperframes",
                "--version",
                version,
                "--ambiguous",
            )
            project = sources / "hyperframes"
            image_page.goto((project / "scene.svg").as_uri())
            png = sources / "shot.png"
            image_page.screenshot(path=str(png))
            movie = project / "out" / f"{version}.mp4"
            movie.parent.mkdir()
            background = f"color=c=0x152b3c:s=640x360:r=30:d={(180 + intro) / 30:g}"
            if intro:
                background += f",drawbox=color=0x634452:t=fill:enable='lt(n,{intro})'"
            else:
                background += ",drawbox=x=40:y=40:w=120:h=90:color=0xe6566b:t=fill:enable='between(n,30,44)'"
            background += ",drawbox=x=0:y=0:w=32:h=32:color=0x28ed60:t=fill:enable='eq(n,179)'"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    background,
                    "-i",
                    str(png),
                    "-i",
                    str(project / "tone.wav"),
                    "-filter_complex",
                    f"[0:v][1:v]overlay=enable='between(n,{90 + intro},{119 + intro})'[v]",
                    "-map",
                    "[v]",
                    "-map",
                    "2:a:0",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "ultrafast",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                    str(movie),
                ],
                check=True,
                timeout=30,
            )
            movies[version] = movie
    finally:
        image_page.close()
    return movies


@contextmanager
def video_review_page(browser, review):
    identity = ["--harness", "Codex", "--session", f"synthetic-{review.name}"]
    video_cli(SCRIPTS / "wakeup.py", "bind", review, "--adapter", "wait", *identity)
    port = free_port()
    server = start_server(review, port)
    context = browser.new_context(base_url=f"http://127.0.0.1:{port}", viewport={"width": 1440, "height": 1000})
    try:
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(f"http://127.0.0.1:{port}/")
        assert wait_mode(page, "server")
        assert wait_dom(
            page,
            """() => {
            const player = document.querySelector('#host').shadowRoot.querySelector('#videoPlayer');
            return player.readyState >= 2 && player.videoWidth === 640 && !player.muted;
        }""",
            8,
            condition="浏览器成功解码 640×360 首版视频",
        )
        yield page, identity
    finally:
        context.close()
        stop(server)


def video_seek(page, frame):
    field = page.locator("#videoFrame")
    field.fill(str(frame))
    field.press("Tab")
    assert wait_dom(
        page,
        """t => {
        const v = document.querySelector('#host').shadowRoot.querySelector('#videoPlayer');
        return !v.seeking && Math.abs(v.currentTime-t) < 0.000002;
    }""",
        5,
        arg=frame / 30,
        condition=f"解码第 {frame} 帧",
    )


def video_save_note(page, text):
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/notes")) as saved:
        add_note(page, text)
    assert saved.value.ok, saved.value.text()
    return next(n for n in page.request.get("/api/notes").json()["notes"] if n["text"] == text)


def video_mark_and_range(page):
    video_seek(page, 96)
    page.click("#pinBtn")
    box = page.locator("#videoMarkLayer").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.1, box["y"] + box["height"] * 0.8)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.6, box["y"] + box["height"] * 0.9, steps=6)
    page.mouse.up()
    subtitle = video_save_note(page, "Move subtitle above ICON")
    mark = subtitle["video"]["mark"]
    ok(
        subtitle["video"]["frame"] == 96
        and mark["kind"] == "region"
        and all(
            abs(mark[k] - expected) < 0.01 for k, expected in {"x": 0.1, "y": 0.8, "width": 0.5, "height": 0.1}.items()
        ),
        "在第 96 帧拖出字幕框，坐标相对于实际视频画面",
    )
    video_seek(page, 120)
    page.click("#videoSetStart")
    video_seek(page, 179)
    pixel = page.locator("#videoPlayer").evaluate("""v=>{
        const canvas=document.createElement('canvas');canvas.width=640;canvas.height=360;
        const ctx=canvas.getContext('2d');ctx.drawImage(v,0,0);
        return [...ctx.getImageData(15,15,1,1).data];
    }""")
    ok(pixel[1] > pixel[0] + 120, "第 179 帧的微秒定位实际解码出该帧独有的绿色角标")
    page.click("#videoSetEnd")
    audio = video_save_note(page, "Lower music in this range")
    anchor = audio["video"]
    ok(
        (anchor.get("startFrame"), anchor.get("endFrame")) == (120, 180),
        "在最后一帧结束标记，保存完整的 4–6 秒半开区间",
    )
    ok(not any(audio.get(k) for k in ("pin", "region")) and "mark" not in anchor, "字幕框后的声音批注只保存时间区间")
    return subtitle["id"], audio["id"]


def video_click_post(page, selector, path):
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(path)) as response:
        page.click(selector)
    assert response.value.ok, response.value.text()
    return response.value.json()


def video_claim(page, review, identity, seq):
    video_click_post(page, "#doHand", "/api/handoff")
    claim = json.loads(video_cli(SCRIPTS / "notes.py", "claim", review, "--seq", seq, *identity).stdout)
    assert claim["claimed"] and claim["seq"] == seq
    return claim


def video_claim_after_lost_response(page, review, identity):
    """首次提交落盘并被领取后丢弃响应，由页面用同一标识补传。"""
    attempts = []
    claim = {}

    def lose_first_response(route):
        if route.request.method == "POST":
            attempts.append(route.request.post_data_json["submitId"])
            if len(attempts) == 1:
                result = route.fetch()
                assert result.ok, result.text()
                seq = result.json()["seq"]
                claim.update(
                    json.loads(video_cli(SCRIPTS / "notes.py", "claim", review, "--seq", seq, *identity).stdout)
                )
                route.abort("connectionfailed")
                return
        route.continue_()

    page.route("**/api/handoff", lose_first_response)
    try:
        page.click("#doHand")
        ok(
            wait_toast(page, "Batch 1 submitted · in progress", condition="补传显示原批次已领取")
            and len(attempts) == 2
            and attempts[0] == attempts[1]
            and claim.get("claimed")
            and claim["seq"] == 1,
            "提交响应丢失后页面沿用原标识，显示已领取的第 1 批",
        )
    finally:
        page.unroute("**/api/handoff", lose_first_response)
    return claim


def video_deliver(page, review, identity, claim, movie, entries, version):
    result = video_cli(
        SCRIPTS / "notes.py",
        "video-receipt",
        review,
        "--seq",
        claim["seq"],
        "--review-id",
        claim["reviewId"],
        "--receipt-id",
        f"{review.name}-{version}",
        "--movie",
        movie,
        "--receipt",
        "-",
        "--json",
        *identity,
        data={"notes": entries},
    )
    assert json.loads(result.stdout)["version"]["versionId"] == version
    page.locator(f"#videoVersionPick option[value='{version}']").wait_for(state="attached")


def video_compare(page, nid):
    page.click(f"[data-act='video-compare'][data-id='{nid}']")
    page.locator("#videoCompareStage").wait_for()


def video_type_feedback(page, selector, text):
    field = page.locator(selector)
    field.press_sequentially(text + "x")
    field.press("ArrowLeft")
    field.press("Delete")
    assert field.input_value() == text


def video_play_segment(page, side, start, end):
    page.click("#videoComparePlay" + side)
    return wait_dom(
        page,
        """([side, start]) => {
        const root=document.querySelector('#host').shadowRoot;
        const v=root.getElementById('videoCompare'+side);
        const other=root.getElementById('videoCompare'+(side==='Before'?'After':'Before'));
        return !v.paused && !v.muted && v.currentTime>start+.04 && v.webkitAudioDecodedByteCount>0 && other.paused;
    }""",
        4,
        arg=[side, start],
        condition=f"{side} 播放音视频且另一播放器暂停",
    ) and wait_dom(
        page,
        """([side, end]) => {
        const v=document.querySelector('#host').shadowRoot.getElementById('videoCompare'+side);
        return v.paused && Math.abs(v.currentTime-end)<.02;
    }""",
        5,
        arg=[side, end],
        condition=f"{side} 自动停止在区间末端 {end}s",
    )


def video_retry_single_cut(page):
    source = page.locator("#videoPlayer").get_attribute("src")
    route = "**" + source
    page.route(route, lambda request: request.fulfill(status=503, body="Synthetic media outage"))
    retry = page.get_by_role("button", name="Retry playback")
    try:
        page.reload(wait_until="domcontentloaded")
        retry.wait_for()
        assert page.locator("#videoVersionPick").is_hidden()
    finally:
        page.unroute(route)
    retry.click()
    ok(
        wait_dom(
            page,
            """() => {
              const root=document.querySelector('#host').shadowRoot,v=root.getElementById('videoPlayer');
              return v.readyState>=2 && v.videoWidth===640 && !v.error && root.getElementById('videoRetry').hidden;
            }""",
            8,
            condition="同一份 V1 恢复解码",
        ),
        "仅有一版且尚无批注时，服务恢复后可用页面按钮重新加载 V1",
    )


def video_check_endpoint_frame(page, note_id):
    def pause_and_scrub(button, player_id):
        page.click(button)
        assert wait_dom(
            page,
            """id => {
              const v=document.querySelector('#host').shadowRoot.getElementById(id);
              return !v.paused && !v.seeking && v.currentTime>4.02 && v.currentTime<5.9;
            }""",
            5,
            arg=player_id,
            condition=f"{player_id} 正在播放区间",
        )
        page.locator("#" + player_id).evaluate("""v=>{
          delete v.dataset.scrubbed;
          v.addEventListener('seeked',()=>v.dataset.scrubbed='yes',{once:true});
          v.pause();v.currentTime=5.99;
        }""")
        ok(
            wait_dom(
                page,
                """id=>{
                  const v=document.querySelector('#host').shadowRoot.getElementById(id);
                  return v.dataset.scrubbed==='yes' && v.paused && !v.seeking && Math.abs(v.currentTime-5.99)<.000002;
                }""",
                5,
                arg=player_id,
                condition=f"{player_id} 保持拖动后的 5.99 秒",
            ),
            f"{player_id} 暂停后可拖过原区间终点",
        )

    def stopped_on_marker(player_id, readout_id):
        return wait_dom(
            page,
            """([playerId,readoutId]) => {
              const root=document.querySelector('#host').shadowRoot,video=root.getElementById(playerId);
              const field=root.getElementById(readoutId);
              // V1 最后一帧也是 179，直接播到片尾时角标与截断后的读数仍可能都正确。
              const endpoint=Math.ceil(179*1e6/30)/1e6;
              if(!video.paused || video.seeking || video.readyState<2 ||
                 Math.abs(video.currentTime-endpoint)>=.000002 ||
                 (field.value ?? field.textContent.replace('Current frame ',''))!=='179')return false;
              const canvas=document.createElement('canvas');canvas.width=1;canvas.height=1;
              const ctx=canvas.getContext('2d');ctx.drawImage(video,15,15,1,1,0,0,1,1);
              const [r,g]=ctx.getImageData(0,0,1,1).data;
              return g>r+120;
            }""",
            6,
            arg=[player_id, readout_id],
            condition=f"{player_id} 在 5.966667 秒呈现第 179 帧的绿色角标，读数同为 179",
        )

    jump = f"[data-act='video-jump-orig'][data-id='{note_id}']"
    pause_and_scrub(jump, "videoPlayer")
    page.click(jump)
    assert stopped_on_marker("videoPlayer", "videoFrame")
    frame = video_save_note(page, "The endpoint shows the green corner")["video"]
    ok((frame["versionId"], frame["frame"]) == ("V1", 179), "区间停止后新建的帧批注与角标及读数一致")
    # 同一事件循环内开、播、关、重开，再让真实媒体元数据到达。
    waiting = page.locator(f"[data-act='video-compare'][data-id='{note_id}']").evaluate("""button=>{
        const root=document.querySelector('#host').shadowRoot,players=['Before','After'].map(s=>root.getElementById('videoCompare'+s));
        for(const v of players){
          v.dataset.playsWhileClosed='0';
          v.addEventListener('play',()=>{
            if(root.getElementById('videoCompareStage').hidden)v.dataset.playsWhileClosed='1';
          });
          v.addEventListener('loadedmetadata',()=>v.dataset.firstMetadata='ready',{once:true});
        }
        let waiting=true;
        for(const side of ['Before','After']){
          button.click();waiting=waiting && root.getElementById('videoCompare'+side).readyState===0;
          root.getElementById('videoComparePlay'+side).click();root.getElementById('videoCompareClose').click();
        }
        return waiting;
    }""")
    assert waiting and wait_dom(
        page,
        """()=>['Before','After'].every(side=>document.querySelector('#host').shadowRoot
            .getElementById('videoCompare'+side).dataset.firstMetadata==='ready')""",
        8,
        condition="对照关闭后两份成片的元数据都已到达",
    )
    ok(
        all(
            page.locator("#videoCompare" + side).evaluate("v=>v.paused && v.dataset.playsWhileClosed==='0'")
            for side in ("Before", "After")
        ),
        "关闭并重新打开过的对照播放器收到媒体就绪事件后保持暂停",
    )
    video_compare(page, note_id)
    for side in ("Before", "After"):
        pause_and_scrub("#videoComparePlay" + side, "videoCompare" + side)
        page.click("#videoComparePlay" + side)
        ok(stopped_on_marker("videoCompare" + side, "videoCompare" + side + "Frame"), f"{side} 区间停止画面与帧号一致")
    page.click("#videoCompareToggleRelocate")
    page.select_option("#videoRelocateKind", "frame")
    page.click("#videoRelocateUseFrame")
    ok(page.input_value("#videoRelocateFrame") == "179", "对照中的重定位也取已解码的第 179 帧")
    page.click("#videoCompareClose")


def video_cut_and_relocate(page, review, identity, movies):
    video_seek(page, 35)
    cut = video_save_note(page, "Remove the pink insert")["id"]
    video_seek(page, 55)
    relocate = video_save_note(page, "Find the retimed shot")["id"]
    video_seek(page, 120)
    page.click("#videoSetStart")
    video_seek(page, 178)
    page.click("#videoSetEnd")
    endpoint = video_save_note(page, "Check the green endpoint frame")["id"]
    page.click("#handBtn")
    claim = video_claim(page, review, identity, 1)
    cut_target = {"kind": "cut", "frame": 42, "contextStart": 30, "contextEnd": 60}
    video_deliver(
        page,
        review,
        identity,
        claim,
        movies["V2"],
        [
            {"noteId": cut, "outcome": "deleted", "summary": "Removed the pink insert", "target": cut_target},
            {"noteId": relocate, "outcome": "needs_relocate", "relocateReason": "The intro shifted this shot"},
            {
                "noteId": endpoint,
                "outcome": "fixed",
                "summary": "Kept the endpoint marker",
                "target": {"kind": "range", "startFrame": 120, "endFrame": 179},
            },
        ],
        "V2",
    )
    video_check_endpoint_frame(page, endpoint)
    video_compare(page, cut)
    cut_readout = page.inner_text("#videoCompareAfterTime")
    ok(
        all(s in cut_readout for s in ("42", "30", "60")) and video_play_segment(page, "After", 1, 2),
        "删镜显示 V2 剪口及 30–60 帧上下文，可带声播放并按区间停止",
    )
    page.click("#videoCompareToggleRelocate")
    page.fill("#videoRelocateContextEnd", "42")
    page.click("#videoRelocateSave")
    page.locator("#videoRelocateErr").wait_for()
    page.click("#videoRelocateCancel")
    for frame, start, end in ((0, 0, 30), (192, 162, 192)):
        page.click("#videoCompareToggleRelocate")
        page.fill("#videoRelocateFrame", str(frame))
        page.fill("#videoRelocateContextStart", str(start))
        page.fill("#videoRelocateContextEnd", str(end))
        receipt = video_click_post(page, "#videoRelocateSave", f"/api/notes/{cut}/video-relocate")
        page.locator("#videoCompareRelocate").wait_for(state="hidden")
        target = receipt["note"]["videoReview"]["target"]
        ok(
            (target["frame"], target["contextStart"], target["contextEnd"]) == (frame, start, end)
            and video_play_segment(page, "After", start / 30, end / 30),
            f"第 {frame} 帧剪口播放片内的 [{start}, {end}) 帧上下文",
        )
    page.click("#videoCompareClose")
    video_compare(page, relocate)
    ok(not page.locator("#videoCompareApprove").is_visible(), "待定位的镜头没有通过入口")
    kind = page.locator("#videoRelocateKind")
    kind.evaluate(
        "el => { window.__aeSelectKeys = []; el.addEventListener('keydown', e => window.__aeSelectKeys.push([e.key, e.defaultPrevented])); }"
    )
    kind.press("p")
    kind.press("ArrowDown")
    kind.press("ArrowLeft")
    kind.press("ArrowRight")
    assert page.locator("#videoCompareStage").is_visible() and not page.locator("#pinBtn.on").is_visible()
    assert page.evaluate("window.__aeSelectKeys") == [
        ["p", False],
        ["ArrowDown", False],
        ["ArrowLeft", False],
        ["ArrowRight", False],
    ]
    kind.evaluate("el => { el.blur(); el.focus(); }")
    kind.press("c")
    assert kind.input_value() == "cut"
    kind.evaluate("el => { el.blur(); el.focus(); }")
    kind.press("f")
    assert kind.input_value() == "frame" and page.locator("#videoCompareStage").is_visible()
    page.fill("#videoRelocateFrame", "67")
    summary = "Found original frame 55 after intro 片头"
    reason = "Matched the first shot after the cut 剪口"
    video_type_feedback(page, "#videoRelocateSummary", summary)
    video_type_feedback(page, "#videoRelocateReason", reason)
    result = video_click_post(page, "#videoRelocateSave", f"/api/notes/{relocate}/video-relocate")
    assert result["note"]["id"] == relocate
    note = next(n for n in page.request.get("/api/notes").json()["notes"] if n["id"] == relocate)
    ok(
        note["video"]["frame"] == 55
        and note["videoReview"]["target"]["frame"] == 67
        and note["videoReview"]["summary"] == summary
        and note["videoReview"]["relocatedReason"] == reason
        and note["videoReview"]["state"] == "pending_review"
        and page.locator("#videoCompareApprove").is_visible()
        and page.locator("#videoCompareApprove").is_enabled()
        and not page.locator("#videoCompareEvidenceNotice").is_visible(),
        "人工重定位保留 V1 第 55 帧，并将 V2 第 67 帧送回复核",
    )
    page.locator("#videoCompareClose").press("p")
    ok(
        page.locator("#pinBtn.on").is_visible() and not page.locator("#videoCompareStage").is_visible(),
        "焦点离开输入控件后，P 仍可进入标注模式",
    )


def video_artifact(page, review, name, *, data=None):
    location = os.environ.get("AE_DELIVERY_ARTIFACTS")
    if location:
        out = Path(location) / "video-review" / review.name
        out.mkdir(parents=True, exist_ok=True)
        capture_screenshot(page, out / f"{name}.png")
        if data is not None:
            (out / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def video_check_frame_pair(page):
    assert wait_dom(
        page,
        """() => {
        const root=document.querySelector('#host').shadowRoot;
        const ready=(id,t)=>{const v=root.getElementById(id);return v.readyState>=2 && !v.seeking && Math.abs(v.currentTime-t)<.002};
        return ready('videoCompareBefore',3.2) && ready('videoCompareAfter',3.6);
    }""",
        5,
        condition="两侧独立解码 V1 第 96 帧与 V2 第 108 帧",
    )
    colors = page.evaluate("""() => ['Before','After'].map(side=>{
        const v=document.querySelector('#host').shadowRoot.getElementById('videoCompare'+side);
        const canvas=document.createElement('canvas');canvas.width=640;canvas.height=360;
        const ctx=canvas.getContext('2d');ctx.drawImage(v,0,0);
        return [...ctx.getImageData(275,293,1,1).data];
    })""")
    ok(
        colors[0][2] > colors[0][0] + 35 and colors[1][0] > colors[1][2] + 90,
        "原版第 96 帧有字幕覆盖，新版第 108 帧同一点露出 ICON",
    )
    ok(
        all(not page.locator("#videoCompare" + side).evaluate("v=>v.controls") for side in ("Before", "After")),
        "单帧的两侧暂停画面均完整露出字幕区域，播放与暂停位于画面外",
    )


def video_mp4_rework(page, review, identity, movies):
    subtitle, audio = video_mark_and_range(page)
    video_seek(page, 16)
    question = video_save_note(page, "Which opening title?")["id"]
    fresh = []
    for frame, text in ((65, "Review the palette later"), (155, "Check end credits later")):
        video_seek(page, frame)
        fresh.append(video_save_note(page, text)["id"])
    page.click("#videoSourceBtn")
    page.select_option("#vsrcEngine", "hyperframes")
    page.fill("#vsrcRoot", str(movies["V1"].parent.parent))
    page.fill("#vsrcEntry", "index.html")
    linked = video_click_post(page, "#vsrcLink", "/api/video/source-project")
    ok(linked["sourceProject"]["status"] == "pending", "先批 MP4 可保留五条批注，补关联时展示待确认状态")
    state = page.locator("#vsrcState")
    state.get_by_text("Reviewed cut V1", exact=False).wait_for()
    main_label = state.locator("label").filter(has_text="index.html").inner_text()
    alternate_label = state.locator("label").filter(has_text="compositions/alternate.html").inner_text()
    ok(
        "Project cut out/V1.mp4" in state.inner_text()
        and "640 × 360 px · 30 fps · 180 frames" in main_label
        and "320 × 180 px · 30 fps · 30 frames" in alternate_label,
        "确认前可在弹窗核对原片、工程现存成片和每个候选的媒体参数",
    )
    entries = linked["sourceProject"]["candidates"]
    selected = next(c for c in entries if c["entry"]["id"] == "index.html")
    page.check(f'#vsrc input[name="vsrcChoice"][value="{selected["id"]}"]')
    linked = video_click_post(page, "#vsrcConfirm", "/api/video/source-project/confirm")
    ok(
        linked["sourceProject"]["status"] == "linked" and len(page.request.get("/api/notes").json()["notes"]) == 5,
        "审阅人确认工程，原有五条批注都保留",
    )
    page.click("#vsrc [data-close]")
    page.click("#handBtn")
    ok(page.locator("#handPick input:checked").count() == 5, "首次提交的五条批注可独立勾选")
    page.click("[data-pick='none']")
    chosen = [subtitle, audio, question]
    for nid in chosen:
        page.check(f"#handPick input[data-noteid='{nid}']")
    claim = video_claim_after_lost_response(page, review, identity)
    material = {item["noteId"]: item for item in claim["materials"]}
    ok(
        set(claim["noteIds"]) == set(chosen) == set(material)
        and material[subtitle]["video"]["frame"] == 96
        and material[audio]["video"]["endFrame"] == 180
        and material[question]["video"]["frame"] == 16
        and claim["sourceProject"]["engine"] == "hyperframes",
        "接收会话只领取三条原话和帧、区间、媒体及已确认的源工程",
    )
    target = {"kind": "range", "startFrame": 132, "endFrame": 192}
    video_deliver(
        page,
        review,
        identity,
        claim,
        movies["V2"],
        [
            {
                "noteId": subtitle,
                "outcome": "fixed",
                "summary": "Moved the subtitle up",
                "target": {"kind": "frame", "frame": 108},
            },
            {"noteId": audio, "outcome": "fixed", "summary": "Reduced gain", "target": target},
            {"noteId": question, "outcome": "question", "question": "Keep the short opening title?"},
        ],
        "V2",
    )
    video_compare(page, fresh[0])
    ok(
        page.locator("#videoCompareToggleRelocate").is_hidden()
        and all(not page.locator(f"[data-act='video-relocate'][data-id='{nid}']").count() for nid in fresh),
        "本批已有 V2 时，两条未提交批注的卡片和对照视图仍不提供重定位",
    )
    page.click("#videoCompareClose")
    video_compare(page, subtitle)
    video_check_frame_pair(page)
    video_artifact(page, review, "subtitle-v1-v2", data=claim)
    page.click("#videoCompareClose")
    video_compare(page, audio)
    old_readout, new_readout = [page.inner_text("#videoCompare" + side + "Time") for side in ("Before", "After")]
    ok(
        "4.000" in old_readout and "6.000" in old_readout and "4.400" in new_readout and "6.400" in new_readout,
        "前后播放器显示原段 4–6 秒与改后 4.4–6.4 秒",
    )
    ok(
        video_play_segment(page, "Before", 4, 6) and video_play_segment(page, "After", 4.4, 6.4),
        "两个播放器各自解码 AAC、带声播放指定区间，另一侧保持暂停",
    )
    video_artifact(page, review, "audio-v1-v2")
    reason = "Please soften the music another step 再轻一点"
    page.click("#videoCompareReturnBtn")
    video_type_feedback(page, "#videoCompareReturnReason", reason)
    returned = video_click_post(page, "#videoCompareReturnSave", f"/api/notes/{audio}/video-decision")
    ok(returned["note"]["videoReview"]["returnReason"] == reason, "退回理由保存在原音量批注")
    page.click("#videoCompareClose")
    video_compare(page, question)
    reply = "Keep the first title 保留片头"
    video_type_feedback(page, "#videoCompareReplyInput", reply)
    replied = video_click_post(page, "#videoCompareReplySave", f"/api/notes/{question}/video-decision")
    page.locator("#videoCompareState").filter(has_text="Replied").wait_for()
    page.locator("#stat").filter(has_text="Needs reply 0 · Replied 1").wait_for(state="attached")
    ok(page.locator("#videoCompareReplyBox").is_hidden(), "保存答复后对照视图显示已答复并收起输入框")
    saved = {
        n["id"]: n["videoReview"]
        for n in page.request.get("/api/notes").json()["notes"]
        if n["id"] in (audio, question)
    }
    ok(
        replied["note"]["videoReview"]["reply"] == saved[question]["reply"] == reply
        and saved[audio]["returnReason"] == reason
        and page.request.get("/api/handoff").json()["latest"]["seq"] == 1,
        "保存答复和退回只更新原批注，批次仍是第一批",
    )
    page.click("#videoCompareClose")
    ok(
        not page.locator(f"[data-act='video-batch-pick'][data-id='{question}']").count()
        and not page.locator(f"[data-act='video-batch-pick'][data-id='{audio}']").count()
        and page.locator(f"#nlist [data-note='{question}'] .vr-chip").inner_text().startswith("Replied"),
        "已答复卡片和已退回条目均不可在批量通过中勾选",
    )
    # 模拟另一标签页仍持有旧的勾选快照；服务须按提交时的证据重新检查。
    stale = page.request.post(
        "/api/handoff/finalize-all",
        headers={"Origin": page.url.rstrip("/")},
        data={"reviewId": claim["reviewId"], "batches": [{"seq": 1, "ids": [audio, question]}]},
    )
    assert stale.ok, stale.text()
    skipped = {item["id"]: item.get("detail") for item in stale.json()["skipped"]}
    ok(
        stale.json()["finalizedCount"] == 0 and skipped.get(audio) == "returned" and skipped.get(question) == "replied",
        "服务拒绝陈旧的批量通过范围，分别指出已退回与已答复状态",
    )
    page.check(f"[data-act='video-batch-pick'][data-id='{subtitle}']")
    ok(
        wait_dom(
            page,
            r"""([audio,question])=>{
              const rows=document.getElementById('videoBatchBlocked').textContent.split('\n');
              return rows.some(row=>row.includes(audio)&&row.includes('Returned'))
                &&rows.some(row=>row.includes(question)&&row.includes('Replied'));
            }""",
            6,
            [audio, question],
            condition="批量通过面板按原批注更新跳过原因",
        ),
        "批量通过面板逐条显示已退回和已答复的批注",
    )
    confirmations = []
    page.once("dialog", lambda dialog: (confirmations.append(dialog.message), dialog.accept()))
    approved = video_click_post(page, "#finalizeAllBtn", "/api/handoff/finalize-all")
    ok(approved["finalizedIds"] == [subtitle], "实际批量通过只定稿有证据且已选中的字幕批注")
    ok("cannot be undone" in confirmations[0], "确认视频批量通过前明确显示通过后不可撤销")
    page.click("#handBtn")
    ok(
        page.locator("#handPick input:checked").count() == 0
        and not page.locator(f"#handPick input[data-noteid='{subtitle}']").count()
        and "Replied" in page.locator("#handPick .hp-item").filter(has_text=reply).inner_text(),
        "重交窗口展示已答复及原文，初始空选，已通过字幕离开候选",
    )
    page.click("#handPick [data-pick='returned']")
    claim = video_claim(page, review, identity, 2)
    ok(
        claim["noteIds"] == [audio]
        and [x["noteId"] for x in claim["materials"]] == [audio]
        and claim["materials"][0]["videoReview"]["returnReason"] == reason,
        "第二批只领取退回的音量批注及其理由",
    )
    video_deliver(
        page,
        review,
        identity,
        claim,
        movies["V3"],
        [
            {"noteId": audio, "outcome": "fixed", "summary": "Reduced gain again", "target": target},
        ],
        "V3",
    )
    video_compare(page, audio)
    hist = page.inner_text("#videoCompareHistory")
    ok(
        "V1" in page.inner_text("#videoCompareBeforeInfo")
        and "V3" in page.inner_text("#videoCompareAfterInfo")
        and all(item in hist for item in ("V2", reason, "V3", "Reduced gain again")),
        "原音量批注显示 V1、V2 回执、退回理由及 V3 返工回执",
    )
    ok(video_play_segment(page, "After", 4.4, 6.4), "V3 返工成片可带声播放相同目标区间")
    approved = video_click_post(page, "#videoCompareApprove", f"/api/notes/{audio}/video-decision")
    ok(
        approved["note"]["id"] == audio
        and approved["note"]["status"] == "resolved"
        and len(page.request.get("/api/notes").json()["notes"]) == 5,
        "复核 V3 后通过原音量批注，批注总数仍为五条",
    )
    video_artifact(page, review, "audio-v1-v2-v3", data={"claim": claim, "note": approved["note"]})


def video_browser_decode_repair(page, review, identity, movies):
    """用未编码样本模拟中断的导出，浏览器识别后让原会话在同一批更换成片。"""
    page.click("#videoCompareClose")
    notes = page.request.get("/api/notes").json()["notes"]
    nid = next(n["id"] for n in notes if n["text"] == "Review the palette later")
    page.click("#handBtn")
    page.click("[data-pick='none']")
    page.check(f"#handPick input[data-noteid='{nid}']")
    claim = video_claim(page, review, identity, 3)
    entries = [
        {"noteId": nid, "outcome": "fixed", "summary": "Updated palette", "target": {"kind": "frame", "frame": 65}}
    ]
    data = bytearray(movies["V3"].read_bytes())
    start = data.index(b"mdat")
    size = int.from_bytes(data[start - 4 : start], "big")
    data[start + 4 : start - 4 + size] = bytes(size - 8)
    broken = review.parent / "unencoded-samples.mp4"
    broken.write_bytes(data)

    def deliver_broken(batch, note_id, outcomes, version):
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/api/video/playback-failure")
        ) as failed:
            video_deliver(page, review, identity, batch, broken, outcomes, version)
            if (
                next(n for n in page.request.get("/api/notes").json()["notes"] if n["id"] == note_id)["videoReview"][
                    "state"
                ]
                == "pending_review"
            ):
                video_compare(page, note_id)
        assert failed.value.ok, failed.value.text()
        return failed.value.json()

    data = deliver_broken(claim, nid, entries, "V4")
    ok(
        data["handoff"]["latest"]["status"] == "claimed" and data["doc"]["video"]["currentVersionId"] == "V3",
        "Chrome 解码失败后保留上一有效成片，原接收会话可在同批继续",
    )
    video_compare(page, nid)
    video_deliver(page, review, identity, claim, movies["V3"], entries, "V5")
    note = next(n for n in page.request.get("/api/notes").json()["notes"] if n["id"] == nid)
    ok(
        note["videoReview"]["versionId"] == "V5" and note["videoReview"]["state"] == "pending_review",
        "同批补交 V5 后原条目恢复待人工复核",
    )
    page.locator("#videoCompareEvidenceNotice").wait_for()
    assert page.inner_text("#videoCompareAfterInfo") == "V5"
    ok(
        page.locator("#videoCompareApprove").is_disabled()
        and not page.locator(f"[data-act='video-approve'][data-id='{nid}']").count()
        and not page.locator(f"[data-act='video-batch-pick'][data-id='{nid}']").count(),
        "对照打开期间收到替换证据，确认前各处通过入口都受限",
    )
    page.click("#videoCompareAcknowledge")
    path = f"/api/notes/{nid}/video-decision"
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(path)) as decision:
        approved = video_click_post(page, "#videoCompareApprove", path)
    ok(
        decision.value.post_data_json["expectedEvidence"] == note["videoReview"]["evidenceRevision"]
        and approved["note"]["status"] == "resolved",
        "查看并确认 V5 后，以该修订通过原批注",
    )

    page.click("#videoCompareClose")
    credits = next(n["id"] for n in notes if n["text"] == "Check end credits later")
    page.click("#handBtn")
    page.check(f"#handPick input[data-noteid='{credits}']")
    fourth = video_claim(page, review, identity, 4)
    deliver_broken(
        fourth,
        credits,
        [{"noteId": credits, "outcome": "fixed", "summary": "Credits adjusted", "target": {"frame": 155}}],
        "V6",
    )
    if page.locator("#videoCompareStage").is_visible():
        page.click("#videoCompareClose")
    page.click("#batchesTab")
    release = "[data-release-repair='4']"
    page.once("dialog", lambda dialog: dialog.accept())
    released = video_click_post(page, release, "/api/video/release-repair")["handoff"]
    ok(
        released["latest"]["videoRepairRelease"]["ids"] == [credits] and released["inFlightIds"] == [],
        "审阅人在处理记录明确放弃第四批补交，失败项离开在途范围",
    )
    page.get_by_text("Reviewer ended the repair for V6", exact=False).wait_for()
    page.click("#batches [data-close]")
    page.click("#handBtn")
    pick = page.locator(f"#handPick input[data-noteid='{credits}']")
    pick.wait_for()
    ok(not pick.is_checked(), "失败项可重新勾选，释放后没有自动提交")
    pick.check()
    following = video_claim(page, review, identity, 5)
    ok(
        following["noteIds"] == [credits] and following["materials"][0]["videoReview"]["state"] == "failed",
        "重新提交后接收会话只领取勾选的失败项，并能检查前一批的处理历史",
    )


def video_recover_pending_record(page, review):
    journal = review / ".video-note-commit.json"
    original = b"unfinished synthetic JSON"
    journal.write_bytes(original)
    journal.chmod(0o600)
    button = page.get_by_role("button", name="Recover video review")
    button.wait_for(state="visible")
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/video/recover") and r.ok
    ) as response:
        button.click()
    button.wait_for(state="hidden")
    preserved = review / response.value.json()["preserved"]
    ok(preserved.read_bytes() == original and not journal.exists(), "审阅人确认后保留原始记录并继续视频审阅")


def video_review_checks(browser, tmp: Path):
    movies = video_demo_movies(browser, tmp / "video-fixtures")
    project = movies["V1"].parent.parent
    direct = tmp / "video-project-review"
    build_args = ("--report", project, "--out", direct, "--no-scan-skills", "--locale", "en")
    builder = SCRIPTS / "build_viewer.py"
    ambiguous = video_cli(builder, *build_args, expect_success=False)
    ok(
        all(name in ambiguous.stderr for name in ("index.html", "compositions/alternate.html")),
        "直接打开工程先显示两个合成候选",
    )
    pending = video_cli(builder, *build_args, "--video-composition", "index.html", expect_success=False)
    ok("V1.mp4" in pending.stderr and not (direct / "review.json").exists(), "只有帧率依据时等待确认复用哪份成片")
    video_cli(builder, *build_args, "--video-composition", "index.html", "--reuse-movie", movies["V1"])
    with video_review_page(browser, direct) as (page, identity):
        ok(page.locator("#videoPlayer").is_visible(), "指定合成与成片后，浏览器可以直接审阅 V1")
        video_retry_single_cut(page)
        video_recover_pending_record(page, direct)
        video_cut_and_relocate(page, direct, identity, movies)
    review = tmp / "video-mp4-review"
    video_cli(builder, "--report", movies["V1"], "--out", review, "--no-scan-skills", "--locale", "en")
    with video_review_page(browser, review) as (page, identity):
        video_mp4_rework(page, review, identity, movies)
        video_browser_decode_repair(page, review, identity, movies)


SCENARIO_RUNNERS = {
    "console-layout": console_layout_checks,
    "update-notice": update_notice_checks,
    "focus-mode": focus_mode_checks,
    "inline-handoff": inline_handoff_checks,
    "analysis-smoke": analysis_smoke_checks,
    "analysis-ui": analysis_ui_checks,
    "receiver-binding": receiver_binding_checks,
    "generated-draft-loop": generated_draft_checks,
    "report-verdict-loop": report_verdict_checks,
    "revision-update-loop": revision_update_checks,
    "legacy-report-compat": legacy_report_checks,
    "external-method-loop": external_method_checks,
    "alignment-navigation-loop": alignment_navigation_checks,
    "installed-delivery": installed_delivery_checks,
    "locale-live-controls": locale_live_controls_checks,
    "skill-search": skill_search_checks,
    "skill-recommendations": skill_recommendation_checks,
    "skill-i18n": skill_i18n_checks,
    "full-check": full_check_checks,
    "locale-loop": locale_checks,
    "english-script": english_script_checks,
    "handoff-i18n": handoff_i18n_checks,
    "finalize-all": finalize_all_checks,
    "current-task-controls": current_task_controls_checks,
    "export-import": export_import_checks,
    "file-mode": file_mode_checks,
    "review-overview": review_overview_checks,
    "review-overview-stop": review_overview_stop_checks,
    "review-overview-stop-scope": review_overview_stop_scope_checks,
    "review-stop-after-restart": review_stop_after_restart_checks,
    "css-fidelity": css_fidelity_checks,
    "pptx-review": pptx_review_checks,
    "word-pane-launch": word_pane_launch_checks,
    "docx-review": docx_review_checks,
    "video-review": video_review_checks,
    "server-mode": server_mode_checks,
    "poll-repaint": poll_repaint_checks,
    "overview-home": overview_home_checks,
    "vault-overview": vault_overview_checks,
    "vault-private-review": vault_private_review_checks,
    "vault-move": vault_move_checks,
}

SCENARIO_STATUS_LABELS = {
    "passed": "通过",
    "failed": "失败",
    "error": "错误",
    "interrupted": "中断",
    "not_run": "未运行",
}


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def run_parallel_browser(request):
    """整组持有原 host-state 锁；每个场景独享进程、浏览器和全部合成用户目录。"""
    import verify_parallel
    import verify

    # 首先启动实测最长的场景；最终清单仍保持注册顺序，局部入口仍按序执行。
    priority = {
        "server-mode": 0,
        "receiver-binding": 1,
        "current-task-controls": 2,
        "full-check": 3,
        "handoff-i18n": 4,
        "installed-delivery": 5,
    }
    ordered = sorted(request.plan, key=lambda sid: priority.get(sid, 6))

    def worker(sid, _output):
        # fork 不得继承父进程登记的目录所有权，更不能清理其他场景的用户目录。
        CLEANUP._dirs = []
        CLEANUP._procs = []
        CLEANUP.add_dir(Path(os.environ["HOME"]))
        CLEANUP.add_dir(Path(os.environ["AE_HOME"]))
        try:
            return main(["--only", sid], allow_parallel=False)
        finally:
            CLEANUP.stop_all()

    records, environments = {}, []
    interrupted, failed, interrupted_signal = False, False, signal.SIGINT
    with tempfile.TemporaryDirectory(prefix="ae-browser-workers-") as temp:
        try:
            results = verify_parallel.run_tasks([(sid, sid) for sid in ordered], worker, Path(temp))
        except verify_parallel.InterruptedRun as exc:
            results, interrupted, interrupted_signal = exc.results, True, exc.signum
        for sid in request.plan:
            item = results.get(sid)
            if item is None:
                records[sid] = {
                    "id": sid,
                    "status": "not_run",
                    "checks": {"total": 0, "passed": 0, "failed": 0},
                    "started_at": None,
                    "ended_at": None,
                    "seconds": None,
                }
                failed = True
                continue
            log = item["log"].read_text(encoding="utf-8", errors="replace")
            print("=== 独立浏览器进程 %s（退出码 %s）===" % (sid, item["exit_status"]), flush=True)
            print(log, end="", flush=True)
            summary = verify.parse_scenario_summary(log)
            environment = verify.parse_browser_environment(log)
            environments.append(environment)
            if (
                summary
                and summary.get("plan") == [sid]
                and len(summary["scenarios"]) == 1
                and summary["scenarios"][0].get("id") == sid
            ):
                record = dict(summary["scenarios"][0])
                if item["exit_status"] != 0 and record["status"] == "passed":
                    record.update(status="error", message="场景进程未正常退出")
            else:
                record = {
                    "id": sid,
                    "status": "error",
                    "checks": {"total": 0, "passed": 0, "failed": 0},
                    "started_at": None,
                    "ended_at": None,
                    "seconds": item["seconds"],
                    "message": "场景进程没有留下完整且匹配的执行清单",
                }
            records[sid] = record
            failed = failed or item["exit_status"] != 0 or record["status"] != "passed"
    if environments and environments[0] and all(env == environments[0] for env in environments):
        environment = environments[0]
    else:
        environment = {"schema": "ae-browser-environment/1", "unavailable": "worker-version-mismatch-or-missing"}
    print("AE-BROWSER-ENV: " + json.dumps(environment, ensure_ascii=False), flush=True)
    total = sum(record["checks"]["total"] for record in records.values())
    passed = sum(record["checks"]["passed"] for record in records.values())
    print("%d/%d 通过" % (passed, total), flush=True)
    print(
        "AE-SCENARIOS: "
        + json.dumps(
            {
                "mode": request.mode,
                "source": request.source,
                "requested": list(request.requested),
                "plan": list(request.plan),
                "scenarios": [records[sid] for sid in request.plan],
                "execution": {"mode": "isolated-processes/1", "jobs": 3},
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 128 + interrupted_signal if interrupted else 1 if failed else 0


def main(argv=None, *, allow_parallel=True) -> int:
    # 参数解析、选择与注册表一致性检查都发生在启动浏览器之前
    try:
        request = scenarios.resolve_request(sys.argv[1:] if argv is None else argv)
    except scenarios.UsageError as exc:
        print("浏览器场景参数错误：%s" % exc, file=sys.stderr)
        return 2
    problem = scenarios.ensure_runners(SCENARIO_RUNNERS)
    if problem is not None:
        # 一致性检查先于 --list 返回：注册表漏挂执行函数时清单也不许照常展示
        print("场景注册表与执行函数不一致：%s" % problem, file=sys.stderr)
        return 2
    if request.listing:
        print(scenarios.format_listing())
        return 0
    print(scenarios.format_plan(request) + "\n", flush=True)

    if (
        allow_parallel
        and hasattr(os, "fork")
        and request.mode == "full"
        and os.environ.get("AE_VERIFY_SERIAL") != "1"
        and all(scenarios.scenario_by_id(sid).parallel_safe for sid in request.plan)
    ):
        return run_parallel_browser(request)

    tmp = Path(tempfile.mkdtemp(prefix="ae-e2e-"))
    CLEANUP.add_dir(tmp)
    records: list[dict] = []
    ran: set[str] = set()
    interrupted = False
    startup_error = None

    def record_sigint(signum, frame):
        nonlocal interrupted
        interrupted = True
        signal.default_int_handler(signum, frame)

    channel = os.environ.get("AE_E2E_BROWSER_CHANNEL", "chrome").strip() or "chrome"
    previous_sigint = signal.signal(signal.SIGINT, record_sigint)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=channel, headless=True)
            try:
                import importlib.metadata

                browser_environment = {
                    "schema": "ae-browser-environment/1",
                    "browser": "chromium",
                    "channel": channel,
                    "version": browser.version,
                    "playwright": importlib.metadata.version("playwright"),
                }
            except Exception as exc:
                # 采集不改变场景行为；无法确认版本时保留缺口，不用于性能比较。
                browser_environment = {"schema": "ae-browser-environment/1", "unavailable": type(exc).__name__}
            print("AE-BROWSER-ENV: " + json.dumps(browser_environment, ensure_ascii=False), flush=True)
            try:
                for sid in request.plan:
                    scenario = scenarios.scenario_by_id(sid)
                    base = len(RESULTS)
                    started = time.monotonic()
                    started_wall = iso_now()
                    print("=== 场景 %s：%s ===" % (sid, scenario.title), flush=True)
                    status, message = "passed", None
                    e2e_waits.set_scenario(sid)  # 等待超时的诊断要能报出场景 ID
                    try:
                        SCENARIO_RUNNERS[sid](browser, tmp)
                    except KeyboardInterrupt:
                        status, interrupted = "interrupted", True
                    except Exception as exc:  # 场景互相隔离：记下错误继续后面的场景
                        if interrupted:
                            # Ctrl-C 的 SIGINT 同时到达本进程与浏览器驱动，驱动先死时
                            # TargetClosedError 会先于 KeyboardInterrupt 抛出：按中断处理，
                            # 只有实际收到 SIGINT 才算取消；浏览器意外断线仍是错误
                            status, interrupted = "interrupted", True
                        else:
                            status = "error"
                            message = "%s: %s" % (type(exc).__name__, exc)
                            traceback.print_exc()
                    finally:
                        e2e_waits.set_scenario(None)
                    done = RESULTS[base:]
                    failed = sum(1 for good, _ in done if not good)
                    if status == "passed" and failed:
                        status = "failed"
                    if status == "passed" and not done:
                        status, message = "error", "场景没有执行任何检查"
                    records.append(
                        {
                            "id": sid,
                            "status": status,
                            "checks": {"total": len(done), "passed": len(done) - failed, "failed": failed},
                            "started_at": started_wall,
                            "ended_at": iso_now(),
                            "seconds": round(time.monotonic() - started, 6),
                        }
                    )
                    if message:
                        records[-1]["message"] = message
                    if status == "error":
                        # 错误场景遗留的服务器立即停掉，不留到进程退出；目录仍由退出清理统一收
                        CLEANUP.stop_procs()
                    ran.add(sid)
                    print(
                        "--- 场景 %s 结束：%s（检查 %d/%d，%.1f 秒）---\n"
                        % (sid, SCENARIO_STATUS_LABELS[status], len(done) - failed, len(done), records[-1]["seconds"]),
                        flush=True,
                    )
                    if interrupted or not browser.is_connected():
                        break
            finally:
                try:
                    browser.close()
                except Exception:
                    pass  # 中断后驱动连接可能已断：尽力关闭，结果以场景记录与摘要为准
    except KeyboardInterrupt:
        interrupted = True
    except Exception as exc:
        startup_error = "%s: %s" % (type(exc).__name__, exc)
        traceback.print_exc()
    finally:
        signal.signal(signal.SIGINT, previous_sigint)

    for sid in request.plan:  # 提前停止时，没跑到的场景记为未运行，不冒充通过
        if sid not in ran:
            records.append(
                {
                    "id": sid,
                    "status": "not_run",
                    "checks": {"total": 0, "passed": 0, "failed": 0},
                    "started_at": None,
                    "ended_at": None,
                    "seconds": None,
                }
            )

    failed = sum(not good for good, _ in RESULTS)
    print("场景执行清单（%s）：" % ("全部注册场景" if request.mode == "full" else "部分场景"))
    for record in records:
        print(
            "  %-22s %-4s 检查 %d/%d"
            % (
                record["id"],
                SCENARIO_STATUS_LABELS[record["status"]],
                record["checks"]["passed"],
                record["checks"]["total"],
            )
        )
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} 通过")
    print(
        "AE-SCENARIOS: "
        + json.dumps(
            {
                "mode": request.mode,
                "source": request.source,
                "requested": list(request.requested),
                "plan": list(request.plan),
                "scenarios": records,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if interrupted:
        return 130
    bad = any(record["status"] != "passed" for record in records)
    return 1 if (failed or bad or startup_error) else 0


if __name__ == "__main__":
    sys.exit(main())

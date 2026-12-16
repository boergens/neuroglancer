# SPDX-License-Identifier: Apache-2.0
"""Local fullscreen section window. The server supplies a single trusted pack."""

import asyncio
import json
import random
import sys
import time
from contextlib import ExitStack
from dataclasses import asdict, replace
from pathlib import Path

import glfw
import moderngl

from .benchmark import RamReplay, distribution, target_camera, timed_frame
from .blind import PAIRS, Comparison, stage
from .layout import AXES
from .live import LiveJumps, display_estimates
from .overlay import Overlay
from .reader import Reader
from .render import SectionRenderer, color_target
from .sections import Camera, panels, pick_position
from .stress import peak_camera

TITLE = "Neuroglancer | Local sections"
HELP = [
    "Neuroglancer   /   Local sections",
    "J              Jump to X Y Z [voxels per pixel]",
    "Ctrl+C / V     Copy or jump to coordinates and zoom",
    "R / Alt+J      Random position / random zoom too",
    "Right click    Center all views on this voxel",
    "Drag           Pan the section",
    "Wheel / +/-    Zoom around pointer / view center",
    "Shift+wheel    Move along the section normal",
    "[ / ]          Previous / next slice under pointer",
    "Arrows         Pan the active view",
    "1  2  3  4     XY, XZ, YZ, all packed sections",
    "Home / 0       Center volume / 1 voxel per pixel",
    "T / Shift+T    Time 48 mixed jumps / peak reads near a scale change",
    "Ctrl+T         Peak reads on both sides of every scale change",
    "B              Blind comparison with RAM at the current zoom",
    "L              Start or stop timing live jumps with screen markers",
    "Tab / H        Toggle readout / hide help",
    "Esc            Return position and zoom to browser",
]


def parse_jump(text, camera, layout):
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    values = text.replace(",", " ").split()
    if len(values) not in (3, 4):
        raise ValueError("Enter X Y Z and optional voxels per pixel")
    # Match the viewer's convention of centering integer voxel indices.
    position = [float(v) + (0.5 if v.isdecimal() else 0.0) for v in values[:3]]
    zoom = float(values[3]) if len(values) == 4 else camera.zoom
    return Camera.parse(dict(position=position, zoom=zoom, views=camera.views), layout)


def format_jump(camera):
    # Preserve exact integer-valued positions (e.g. 4.0) on paste. A bare
    # integer in the jump prompt would otherwise select a voxel center.
    return json.dumps([*map(float, camera.position), float(camera.zoom)])


class Navigation:
    def __init__(self, window, index, camera, target_ms=30):
        self.window = window
        self.index = index
        self.layout = index.layout
        self.camera = camera
        self.target_ms = target_ms
        self.live = None
        self.blind = False
        self.choice = None
        self.drag = None
        self.input = None
        self.error = ""
        self.help = False
        self.readout = True
        self.dirty = True
        self.testing = False
        self.max_reads = False
        self.sweep = False
        self.message = None
        self.timing = None
        glfw.set_key_callback(window, self.key)
        glfw.set_char_callback(window, self.character)
        glfw.set_mouse_button_callback(window, self.button)
        glfw.set_cursor_pos_callback(window, self.motion)
        glfw.set_scroll_callback(window, self.scroll)
        glfw.set_framebuffer_size_callback(window, self.refresh)
        glfw.set_window_refresh_callback(window, self.refresh)

    def refresh(self, *_):
        self.dirty = True

    def cursor(self):
        w, h = glfw.get_window_size(self.window)
        width, height = glfw.get_framebuffer_size(self.window)
        x, y = glfw.get_cursor_pos(self.window)
        x *= width / max(w, 1)
        y *= height / max(h, 1)
        sections = panels(self.camera.views, width, height)
        active = next((p for p in sections if p.contains(x, y)), sections[0])
        return x, y, active

    def move(self, position, zoom=None):
        position = tuple(
            max(0.5, min(n - 0.5, v)) for v, n in zip(position, self.layout.size)
        )
        self.camera = Camera(
            position, self.camera.zoom if zoom is None else zoom, self.camera.views
        )
        self.message = None
        self.dirty = True

    def pan(self, origin, panel, dx, dy):
        pos = list(origin.position)
        u, v, _ = AXES[panel.view]
        pos[u] += dx * panel.direction * origin.zoom
        pos[v] += dy * origin.zoom
        self.move(pos)

    def section(self, delta):
        _, _, p = self.cursor()
        pos = list(self.camera.position)
        pos[AXES[p.view][2]] += delta
        self.move(pos)

    def resize(self, delta, anchor=False):
        old = self.camera.zoom
        zoom = max(2**-24, min(2**24, old * 2 ** max(-24, min(24, -delta / 4))))
        pos = list(self.camera.position)
        if anchor:
            x, y, p = self.cursor()
            if p.contains(x, y):
                u, v, _ = AXES[p.view]
                pos[u] += (x - p.left - p.width / 2) * p.direction * (old - zoom)
                pos[v] += (y - p.top - p.height / 2) * (old - zoom)
        self.move(pos, zoom)

    def button(self, window, button, action, mods):
        if self.testing or self.blind or self.input is not None:
            return
        if button == glfw.MOUSE_BUTTON_RIGHT and action == glfw.PRESS:
            start = time.perf_counter()
            self.drag = None
            x, y, p = self.cursor()
            position = pick_position(self.camera, p, x, y, self.layout.size)
            if position is not None:
                before = self.camera
                self.camera = replace(self.camera, position=position)
                if self.live and self.camera != before:
                    self.live.request(self.camera, start)
                self.message = None
                self.help = False
                self.dirty = True
            return
        if button != glfw.MOUSE_BUTTON_LEFT:
            return
        self.drag = None
        if action == glfw.PRESS:
            x, y, p = self.cursor()
            if p.contains(x, y):
                self.drag = (self.camera, x, y, p)

    def motion(self, window, x, y):
        if self.drag:
            origin, ox, oy, p = self.drag
            x, y, _ = self.cursor()
            self.pan(origin, p, ox - x, oy - y)

    def scroll(self, window, x, y):
        if self.testing or self.blind or self.input is not None or self.drag:
            return
        if any(
            glfw.get_key(window, key) == glfw.PRESS
            for key in (glfw.KEY_LEFT_SHIFT, glfw.KEY_RIGHT_SHIFT)
        ):
            self.section(round(y))
        else:
            self.resize(y, True)

    def character(self, window, code):
        if self.input is not None and chr(code) in "0123456789eE., +-[]":
            self.input = (self.input + chr(code))[:120]
            self.error = ""
            self.dirty = True

    def edit(self, key, mods):
        self.error = ""
        if key == glfw.KEY_ESCAPE:
            self.input = None
        elif key == glfw.KEY_BACKSPACE:
            self.input = self.input[:-1]
        elif key == glfw.KEY_V and mods & (glfw.MOD_CONTROL | glfw.MOD_SUPER):
            value = (glfw.get_clipboard_string(None) or b"").strip()
            if value.isascii() and 0 < len(value) <= 120:
                self.input = value.decode("ascii")
            else:
                self.error = "Paste X Y Z and optional zoom."
        elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
            try:
                self.camera = parse_jump(self.input, self.camera, self.layout)
                self.input = None
            except ValueError:
                self.error = "Check X Y Z and optional zoom against the volume bounds."

    def key(self, window, key, scancode, action, mods):
        if self.blind:
            if action == glfw.PRESS and (key == glfw.KEY_ESCAPE or self.choice is None):
                if key in (glfw.KEY_ESCAPE, glfw.KEY_SPACE, glfw.KEY_1, glfw.KEY_2):
                    self.choice = key, time.perf_counter()
            return
        before = self.camera
        timed = (
            self.live
            and action == glfw.PRESS
            and key
            in (glfw.KEY_J, glfw.KEY_R, glfw.KEY_ENTER, glfw.KEY_KP_ENTER, glfw.KEY_V)
        )
        if timed:
            start = time.perf_counter()
        self.handle_key(window, key, action, mods)
        if timed and self.camera != before:
            self.live.request(self.camera, start)

    def handle_key(self, window, key, action, mods):
        if action not in (glfw.PRESS, glfw.REPEAT):
            return
        self.dirty = True
        if self.testing:
            if key == glfw.KEY_ESCAPE:
                self.testing = False
            return
        if self.input is not None:
            self.edit(key, mods)
            return
        if key == glfw.KEY_ESCAPE:
            if self.help:
                self.help = False
            elif self.message:
                self.message = None
            else:
                glfw.set_window_should_close(window, True)
            return
        self.message = None
        if key == glfw.KEY_C and mods & (glfw.MOD_CONTROL | glfw.MOD_SUPER):
            glfw.set_clipboard_string(None, format_jump(self.camera))
        elif key == glfw.KEY_V and mods & (glfw.MOD_CONTROL | glfw.MOD_SUPER):
            self.drag = None
            self.input = ""
            self.help = False
            self.edit(key, mods)
            if not self.error:
                self.edit(glfw.KEY_ENTER, 0)
        elif key == glfw.KEY_L and action == glfw.PRESS:
            self.drag = None
            self.help = False
            if self.live:
                self.message = self.live.report(self.target_ms)
                caption = f"{len(self.live.samples)} live jumps"
                self.live = None
            else:
                self.live = LiveJumps()
                caption = "Live markers on"
                self.message = [
                    "Live timing   /   L to stop",
                    "Use J, R, Alt+J, paste or right click.",
                    "Record input and both right corners by camera.",
                    "The squares switch on each displayed jump.",
                ]
            glfw.set_window_title(window, f"{TITLE} | {caption}")
        elif key == glfw.KEY_B and action == glfw.PRESS:
            self.drag = None
            self.help = False
            if self.live:
                self.message = ["Press L to finish live timing first."]
            else:
                self.blind = True
                self.choice = None
        elif key == glfw.KEY_T and action == glfw.PRESS:
            self.drag = None
            self.help = False
            self.sweep = bool(mods & (glfw.MOD_CONTROL | glfw.MOD_SUPER))
            self.max_reads = self.sweep or bool(mods & glfw.MOD_SHIFT)
            self.testing = True
            self.timing = None
        elif key == glfw.KEY_J and not mods & glfw.MOD_ALT:
            self.drag = None
            self.input = ""
            self.help = False
        elif key in (glfw.KEY_H, glfw.KEY_F1):
            self.help = not self.help
        elif key == glfw.KEY_TAB:
            self.readout = not self.readout
        elif key in (glfw.KEY_R, glfw.KEY_J):
            self.drag = None
            self.help = False
            pos = tuple(random.randrange(n) + 0.5 for n in self.layout.size)
            zoom = (
                2 ** random.uniform(-2, len(self.index.sizes) - 1)
                if key == glfw.KEY_J or mods & glfw.MOD_SHIFT
                else self.camera.zoom
            )
            self.move(pos, zoom)
        elif key == glfw.KEY_HOME:
            self.move([n // 2 + 0.5 for n in self.layout.size])
        elif key == glfw.KEY_0:
            self.camera = replace(self.camera, zoom=1)
        elif glfw.KEY_1 <= key <= glfw.KEY_4:
            views = (("xy",), ("xz",), ("yz",), tuple(self.layout.views))[
                key - glfw.KEY_1
            ]
            if views[0] in self.layout.views:
                self.camera = replace(self.camera, views=views)
        elif key in (glfw.KEY_MINUS, glfw.KEY_KP_SUBTRACT):
            self.resize(-1)
        elif key in (glfw.KEY_EQUAL, glfw.KEY_KP_ADD):
            self.resize(1)
        elif key in (glfw.KEY_LEFT_BRACKET, glfw.KEY_RIGHT_BRACKET):
            self.section(1 if key == glfw.KEY_RIGHT_BRACKET else -1)
        elif key in (glfw.KEY_UP, glfw.KEY_DOWN, glfw.KEY_LEFT, glfw.KEY_RIGHT):
            dx = int(key == glfw.KEY_RIGHT) - int(key == glfw.KEY_LEFT)
            dy = int(key == glfw.KEY_DOWN) - int(key == glfw.KEY_UP)
            self.pan(self.camera, self.cursor()[2], dx * 64, dy * 64)

    def caption(self, overlay, screen):
        if self.blind:
            overlay.draw(screen, ["Preparing blind comparison", "Esc  Cancel"], 14, 14)
        elif self.testing:
            overlay.draw(screen, ["Timing 48 offscreen jumps", "Esc  Stop"], 14, 14)
        elif self.message:
            overlay.draw(screen, self.message, 14, 14)
        elif self.help:
            overlay.draw(screen, HELP, 14, 14)
        elif self.input is not None:
            lines = ["Jump to X Y Z   /   optional voxels per pixel", self.input + "|"]
            if self.error:
                lines.append(self.error)
            overlay.draw(screen, lines, 14, 14)
        elif self.readout:
            overlay.readout(screen, self.camera, self.layout.voxel_nm)


async def blind_jumps(nav, renderer, overlay, anchor, screen, target_ms):
    """Compare two user-triggered jumps. Keep the source and timing hidden."""
    window, size = nav.window, anchor.size
    ctx, reader = renderer.ctx, renderer.reader
    test = Comparison(reader.index, nav.camera)

    class Cancelled(Exception):
        pass

    def check():
        if (
            glfw.window_should_close(window)
            or glfw.get_framebuffer_size(window) != size
            or (nav.choice and nav.choice[0] == glfw.KEY_ESCAPE)
        ):
            raise Cancelled

    async def complete(operation):
        # Do not abandon in-flight reads when the user cancels the test.
        task = asyncio.create_task(operation)
        while not task.done():
            await asyncio.wait([task], timeout=0.03)
            if not task.done():
                glfw.poll_events()
        result = task.result()
        check()
        return result

    def prompt(surface, lines, caption, keys):
        def show():
            screen.use()
            ctx.viewport = 0, 0, *size
            ctx.copy_framebuffer(screen, surface)
            overlay.draw(size, lines, 14, 14)
            glfw.swap_buffers(window)
            return time.perf_counter()

        end = show()
        # A key pressed during preparation or drawing must never start or
        # answer the next trial. Always honor Escape, including here.
        glfw.poll_events()
        check()
        nav.choice = None
        nav.dirty = False
        glfw.set_window_title(window, f"{TITLE} | {caption}")
        while True:
            glfw.wait_events()
            check()
            if nav.choice:
                key, start = nav.choice
                nav.choice = None
                if key in keys:
                    return key, start, end
            if nav.dirty:
                nav.dirty = False
                show()

    try:
        with ExitStack() as stack:
            target = color_target(ctx, size)
            stack.callback(target.release)
            replay = RamReplay(reader.index)
            ram = SectionRenderer(ctx, replay)
            stack.callback(ram.release)
            # Finish setup on the original image only. Never render a test
            # destination in advance or read the storage interval to stage it.
            captured = {}
            await complete(renderer.frame(nav.camera, target, capture=captured))
            replay.stage(captured)
            captured.clear()
            await complete(ram.frame(nav.camera, target))
            await complete(reader.finish_io())
            errors = reader.stats()["read_errors"]
            for i, pair in enumerate(test.pairs, 1):
                await complete(stage(reader, replay, pair.ram, size))
                times = []
                label = f"Pair {i}/{PAIRS}"
                for j, camera in enumerate(pair.cameras):
                    interval = f"{label} - Jump {j + 1}"
                    _, start, _ = prompt(
                        anchor,
                        [
                            interval,
                            "Space  Jump now    Esc  Cancel",
                            "Which jump feels slower? Guess if unsure.",
                            "Mask drive sounds and hide activity lights.",
                        ],
                        interval + " ready",
                        (glfw.KEY_SPACE,),
                    )
                    source = renderer if j == pair.disk else ram
                    row = await complete(
                        source.frame(camera, target, finish=False, reuse=False)
                    )
                    if row["reused"] or not row["reads"]:
                        raise RuntimeError("Blind jumps must read new regions")
                    question = (
                        "1 / 2  Which jump felt slower?"
                        if j
                        else "Space  Return to start"
                    )
                    key, _, end = prompt(
                        target,
                        [interval, question, "Esc  Cancel"],
                        label + " - Choose slower" if j else interval + " shown",
                        (glfw.KEY_1, glfw.KEY_2) if j else (glfw.KEY_SPACE,),
                    )
                    times.append((end - start) * 1000)
                test.answer(0 if key == glfw.KEY_1 else 1, times)
            await complete(reader.finish_io())
            nav.message = test.report(reader, target_ms)
            failures = reader.stats()["read_errors"] - errors
            if failures:
                nav.message.insert(3, f"Warning! {failures} storage read errors.")
            glfw.set_window_title(
                window, f"{TITLE} | Blind score {test.correct}/{PAIRS}"
            )
    except Cancelled:
        return


async def time_jumps(
    nav, renderer, overlay, size, target_ms, refresh_hz, display_intervals, monitor_hz
):
    """Leave the displayed camera intact and measure hidden frames, including the HUD."""
    reader = renderer.reader
    ctx = renderer.ctx
    rng = random.Random(42)
    views = nav.camera.views
    samples = []
    with ExitStack() as stack:
        target = color_target(ctx, size)
        stack.callback(target.release)
        output = color_target(ctx, size)
        stack.callback(output.release)
        replay = RamReplay(reader.index)
        ram_renderer = SectionRenderer(ctx, replay)
        stack.callback(ram_renderer.release)
        ctx.finish()
        if reader.copies == 2:
            await reader.finish_io()
            initial_errors = reader.stats()["read_errors"]
        for i in range(48):
            glfw.poll_events()
            if (
                not nav.testing
                or glfw.window_should_close(nav.window)
                or glfw.get_framebuffer_size(nav.window) != size
            ):
                return
            if nav.max_reads:
                base_camera = (
                    target_camera(reader.index, views, rng, i, "sweep")
                    if nav.sweep
                    else replace(nav.camera, zoom=1.3635)
                )
                camera = peak_camera(reader.index, base_camera, size, rng)
            else:
                camera = target_camera(reader.index, views, rng, i, "mixed")
            before = [d.service_ms for d in reader.disks]
            prev = reader.stats()
            captured = {}
            task = asyncio.create_task(
                timed_frame(renderer, camera, target, output, overlay, captured)
            )
            while not task.done():
                await asyncio.wait([task], timeout=0.03)
                if not task.done():
                    glfw.poll_events()
            row = task.result()
            current = reader.stats()
            ram_ms = await replay.compare(
                captured, row, ram_renderer, camera, target, output, overlay
            )
            samples.append(
                dict(
                    elapsed=row["ms"],
                    mapped=row["mapped"] if renderer.pool else None,
                    ramMs=ram_ms,
                    guardReads=current["guard_reads"] - prev["guard_reads"],
                    splitReads=current["split_reads"] - prev["split_reads"],
                    service=max(d.service_ms - t for d, t in zip(reader.disks, before)),
                    serial=row["serial"],
                    reads=row["reads"],
                    mirrorWins=current["mirror_wins"] - prev["mirror_wins"],
                    readErrors=current["read_errors"] - prev["read_errors"],
                    partial=False,
                )
            )
        if not nav.testing:
            return
        if reader.copies == 2:
            # A losing copy can fail after the winner has been drawn.
            # Count late errors without charging the wait to a timed frame.
            await reader.finish_io()
            errors = reader.stats()["read_errors"] - initial_errors
            samples[-1]["readErrors"] += errors - sum(s["readErrors"] for s in samples)
    nav.timing = dict(
        screen=size,
        views=views,
        samples=samples,
        maxReads=nav.max_reads,
        sweep=nav.sweep,
        monitorHz=monitor_hz,
    )
    elapsed = [s["elapsed"] for s in samples]
    elapsed_stats = distribution(elapsed)
    ram = distribution(s["ramMs"] for s in samples)
    delta = distribution(s["elapsed"] - s["ramMs"] for s in samples)
    misses = sum(t >= target_ms for t in elapsed)
    peak = max(s["serial"] for s in samples)
    mode = "direct" if reader.direct else "buffered"
    delay = (
        f"simulated {reader.simulation_label}"
        if reader.simulation != "none"
        else "no simulation"
    )
    nav.message = [
        f"48 jumps   /   {size[0]} x {size[1]}   /   {', '.join(views).upper()}",
        "Peak reads across scale changes"
        if nav.sweep
        else "Peak reads at 1.3635 voxels/px"
        if nav.max_reads
        else "Mixed zooms and positions",
        f"GPU completion   Median {elapsed_stats['median']:.1f}   p95 {elapsed_stats['p95']:.1f}   Max {elapsed_stats['max']:.1f} ms",
        f"RAM median {ram['median']:.1f}   p95 {ram['p95']:.1f}   Paired gap {delta['median']:+.1f} ms",
        f"{misses}/48 missed {target_ms:g} ms before display.",
        *display_estimates(
            elapsed, target_ms, refresh_hz, display_intervals, monitor_hz
        ),
        f"Peak {peak} read(s) per stripe, {mode} I/O, {delay}",
        "Esc  Dismiss    Esc again  Return results to browser",
    ]
    if reader.copies == 2:
        second = sum(s["mirrorWins"] for s in samples)
        reads = sum(s["reads"] for s in samples)
        errors = sum(s["readErrors"] for s in samples)
        nav.message.insert(
            4, f"Second copy served {second}/{reads} reads. {errors} I/O errors."
        )
    if renderer.pool:
        mapped = sum(s["mapped"] for s in samples)
        nav.message.insert(4, f"{mapped}/48 jumps read directly into OpenGL buffers.")
    glfw.set_window_title(
        nav.window, f"{TITLE} | 48 jumps, p95 {elapsed_stats['p95']:.1f} ms"
    )


async def present(
    reader,
    camera,
    fullscreen,
    target_ms=30,
    *,
    refresh_hz=240,
    display_intervals=2,
    mapped=False,
    overview=None,
):
    if not glfw.init():
        raise RuntimeError("GLFW could not access a local desktop")
    with ExitStack() as stack:
        stack.callback(glfw.terminate)
        glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)
        glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 3)
        glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)
        glfw.window_hint(glfw.OPENGL_FORWARD_COMPAT, True)
        monitor = glfw.get_primary_monitor()
        display = glfw.get_video_mode(monitor).size
        w, h = display.width, display.height
        if not fullscreen:
            w, h = min(1440, int(w * 0.9)), min(920, int(h * 0.9))
        window = glfw.create_window(
            w,
            h,
            "Neuroglancer | Loading sections",
            monitor if fullscreen else None,
            None,
        )
        if not window:
            raise RuntimeError("Could not create an OpenGL 3.3 window")
        stack.callback(glfw.destroy_window, window)
        # Ask after the mode switch. Windowed sessions can move across monitors.
        monitor_hz = None
        if fullscreen:
            mode = glfw.get_video_mode(monitor)
            if mode and mode.refresh_rate > 0:
                monitor_hz = mode.refresh_rate
        glfw.make_context_current(window)
        glfw.swap_interval(1)
        ctx = moderngl.create_context()
        stack.callback(ctx.release)
        screen = ctx.screen
        print(
            "Fullscreen renderer", ctx.info["GL_RENDERER"], file=sys.stderr, flush=True
        )
        section = SectionRenderer(ctx, reader, mapped=mapped)
        stack.callback(section.release)
        cached = None
        if overview and overview.size:
            cached = SectionRenderer(ctx, overview)
            stack.callback(cached.release)
        overlay = Overlay(ctx, max(1, min(2, h / 1200)))
        stack.callback(overlay.release)
        nav = Navigation(window, reader.index, camera, target_ms)
        update_title = True
        image = None
        rendered = None
        try:
            while not glfw.window_should_close(window):
                size = glfw.get_framebuffer_size(window)
                if not nav.dirty or min(size) < 2:
                    glfw.wait_events()
                    continue
                nav.dirty = False
                if image is None or image.size != size:
                    if image is not None:
                        image.release()
                    image = color_target(ctx, size)
                    if screen.size != size:
                        # GLFW can resize the default framebuffer without
                        # updating ModernGL's cached dimensions.
                        ctx.viewport = 0, 0, *size
                        screen = ctx.detect_framebuffer(0)
                    rendered = None
                row = None
                if rendered != nav.camera:
                    rendered = nav.camera
                    renderer = (
                        cached
                        if cached and rendered.level(reader.index) >= overview.first
                        else section
                    )
                    # Do not swap a partial image. Poll occasionally while
                    # waiting on slow media so closing the window stays responsive.
                    task = asyncio.create_task(
                        renderer.frame(rendered, image, finish=False, reuse=True)
                    )
                    while not task.done():
                        await asyncio.wait([task], timeout=0.03)
                        if not task.done():
                            glfw.poll_events()
                            if glfw.window_should_close(window):
                                task.cancel()
                                await asyncio.gather(task, return_exceptions=True)
                                return rendered, nav.timing
                    row = task.result()
                    if renderer is cached:
                        # Live timing counts actual disk reads. The T tests
                        # always use the disk renderer, even for these levels.
                        row["reads"] = 0
                    if rendered != nav.camera or size != glfw.get_framebuffer_size(
                        window
                    ):
                        continue
                screen.use()
                ctx.viewport = 0, 0, *size
                ctx.copy_framebuffer(screen, image)
                nav.caption(overlay, size)
                live = nav.live
                ticket = live.mark(screen, size, rendered, row) if live else None
                glfw.swap_buffers(window)
                if ticket:
                    live.swapped(ticket, time.perf_counter())
                if update_title and not nav.message:
                    glfw.set_window_title(window, TITLE)
                    update_title = False
                if nav.blind:
                    await blind_jumps(nav, section, overlay, image, screen, target_ms)
                    nav.blind = False
                    nav.dirty = True
                    update_title = True
                elif nav.testing:
                    await time_jumps(
                        nav,
                        section,
                        overlay,
                        size,
                        target_ms,
                        refresh_hz,
                        display_intervals,
                        monitor_hz,
                    )
                    update_title = True
                    nav.testing = False
                    nav.dirty = True
                glfw.poll_events()
        finally:
            if image is not None:
                image.release()
        return nav.camera, nav.timing


def main():
    # Only the server constructs this private stdin payload. No file names or
    # command-line arguments are accepted from the browser.
    config = json.load(sys.stdin)
    reader = Reader(
        Path(config["folder"]),
        direct=config["direct"],
        simulation=config["simulation"],
        stroke_percent=config.get("stroke_percent"),
        read_from=config.get("read_from"),
    )
    try:
        reader.enable_batches("aio" if config.get("mapped") else "auto")
        camera = Camera.parse(config["camera"], reader.index.layout)
        overview = None
        if config.get("overview_mib"):
            from .overview import Overview

            fd = config.get("overview_fd")
            if fd is not None and reader.dataset_id != config.get("overview_id"):
                raise RuntimeError("The pack changed after preloading")
            overview = Overview(
                reader,
                config["overview_mib"] << 20,
                shared_fd=fd,
                attach=fd is not None,
            )
            print(
                "Attached shared overview levels"
                if fd is not None
                else "Preloaded overview levels",
                list(range(overview.first, len(reader.index.sizes))),
                f"({overview.size:,} bytes in {overview.load_ms:.1f} ms)",
                file=sys.stderr,
                flush=True,
            )
        final, timing = asyncio.run(
            present(
                reader,
                camera,
                config["fullscreen"],
                config.get("target_ms", 30),
                refresh_hz=config.get("refresh_hz", 240),
                display_intervals=config.get("display_intervals", 2),
                mapped=config.get("mapped", False),
                overview=overview,
            )
        )
        result = asdict(final)
        if timing:
            result["timing"] = timing
        print(json.dumps(result))
    finally:
        reader.close()


if __name__ == "__main__":
    main()

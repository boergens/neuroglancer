# SPDX-License-Identifier: Apache-2.0
"""Serve the viewer, Precomputed metadata, and multiplexed reads on loopback."""

import asyncio
import json
import logging
import re
import struct
import sys
import urllib.parse
from collections import defaultdict
from dataclasses import asdict
from functools import cache
from pathlib import Path

import tornado.httpserver
import tornado.netutil
import tornado.web
import tornado.websocket

from .hardware import io_bytes
from .layout import FORMAT, MAX_PENDING
from .overview import overview_levels, server_overview
from .reader import Reader
from .sections import Camera

LOG = logging.getLogger(__name__)
# Cancel count, cancelled IDs, then records of (id, level, view, x, y, z).
READ = struct.Struct("<IBBIII")


class LocalOnly:
    def prepare(self):
        if self.request.host != self.settings["local_host"]:
            raise tornado.web.HTTPError(403)
        origin = self.request.headers.get("Origin")
        if origin and origin != "http://" + self.request.host:
            raise tornado.web.HTTPError(403)
        self.set_header("Cross-Origin-Resource-Policy", "same-origin")
        self.set_header("X-Content-Type-Options", "nosniff")

    @property
    def reader(self) -> Reader:
        return self.settings["reader"]

    async def read_tiles(self, block, tiles):
        overview = self.settings["overview"]
        if overview:
            cached = overview.tiles(block, tiles)
            if cached is not None:
                return cached
        return await self.reader.read(block, tiles)


class Viewer(LocalOnly, tornado.web.StaticFileHandler):
    pass


class Favicon(LocalOnly, tornado.web.RequestHandler):
    def get(self):
        self.set_status(204)


class Start(LocalOnly, tornado.web.RequestHandler):
    def get(self):
        layout = self.reader.index.layout
        state = {
            "layers": [
                {
                    "name": "image",
                    "type": "image",
                    "opacity": 1,
                    "source": f"precomputed://http://{self.request.host}/volume/{self.reader.dataset_id}",
                },
            ],
            "layout": "4panel" if len(layout.views) == 3 else layout.views[0],
            "dimensions": {axis: [layout.voxel_nm * 1e-9, "m"] for axis in "xyz"},
            "position": [x // 2 + 0.5 for x in layout.size],
            "crossSectionScale": 1,
            "crossSectionBackgroundColor": "#000000",
            "showDefaultAnnotations": False,
            "concurrentDownloads": layout.batch_limit,
        }
        self.redirect("/viewer/index.html#!" + urllib.parse.quote(json.dumps(state)))


class Info(LocalOnly, tornado.web.RequestHandler):
    def get(self, mode):
        layout = self.reader.index.layout
        info = layout.info()
        if mode == "volume":
            info[FORMAT] = {
                "grid": layout.grid,
                "blockSize": layout.block_size,
                "views": layout.views,
                "io": "direct" if self.reader.direct else "buffered",
                "simulation": self.reader.simulation_label,
                "devices": self.reader.devices,
                "copies": self.reader.copies,
                "topology": self.reader.topology,
                "placement": self.reader.placement,
                "native": self.settings["native"],
                "diskBytes": self.reader.index.lengths,
            }
            if self.reader.stroke_percent is not None:
                info[FORMAT]["strokePercent"] = self.reader.stroke_percent
            if self.settings["overview_mib"]:
                budget = self.settings["overview_mib"]
                first, size = overview_levels(self.reader.index, budget << 20)
                info[FORMAT]["overview"] = {
                    "budgetMiB": budget,
                    "first": first,
                    "bytes": size,
                    "browser": self.settings["overview"] is not None,
                }
        self.set_header("Cache-Control", "no-store")
        self.write(info)


class Stats(LocalOnly, tornado.web.RequestHandler):
    def get(self):
        self.set_header("Cache-Control", "no-store")
        overview = self.settings["overview"]
        self.write(
            dict(
                self.reader.stats(),
                kernel_read_bytes=io_bytes(),
                overview_tiles=overview.tiles_served if overview else 0,
            )
        )


class NativeWindow(LocalOnly, tornado.web.RequestHandler):
    """One local viewer at a time. Accept camera state and a timing target only."""

    child = None
    disconnected = False

    def on_connection_close(self):
        self.disconnected = True
        if self.child and self.child.returncode is None:
            self.child.terminate()

    async def post(self):
        if not self.settings["native"]:
            raise tornado.web.HTTPError(404)
        if (
            self.request.headers.get("Origin") != "http://" + self.request.host
            or self.request.headers.get("Content-Type", "").split(";")[0]
            != "application/json"
        ):
            raise tornado.web.HTTPError(403)
        if self.settings.get("presenting"):
            raise tornado.web.HTTPError(409, reason="The local viewer is already open")
        layout = self.reader.index.layout
        try:
            state = json.loads(self.request.body)
            camera = Camera.parse(state, layout)
            target_ms = state.get("targetMs", 30)
            if type(target_ms) not in (float, int) or not 0 < target_ms <= 1e9:
                raise ValueError("Invalid timing target")
            refresh_hz = state.get("refreshHz", 240)
            display_intervals = state.get("displayIntervals", 2)
            if type(refresh_hz) not in (float, int) or not 0 < refresh_hz <= 1e9:
                raise ValueError("Invalid refresh rate")
            if type(display_intervals) is not int or display_intervals not in (1, 2):
                raise ValueError("Invalid display allowance")
        except (TypeError, ValueError, RecursionError) as error:
            raise tornado.web.HTTPError(
                400, reason="Invalid camera or timing settings"
            ) from error
        options = dict(
            camera=asdict(camera),
            target_ms=target_ms,
            refresh_hz=refresh_hz,
            display_intervals=display_intervals,
            folder=self.settings["pack_folder"],
            direct=self.reader.direct,
            mapped=self.settings["mapped"],
            overview_mib=self.settings["overview_mib"],
            read_from=self.reader.read_from,
            simulation=self.reader.simulation,
            stroke_percent=self.reader.stroke_percent,
            fullscreen=self.settings["native"] == "fullscreen",
        )
        self.settings["presenting"] = self
        self.set_header("Content-Type", "application/json")
        sent = False
        try:
            # The descriptor is selected by the server, never from the POST.
            share = {}
            overview = self.settings["overview"]
            if overview and overview.shared_fd is not None:
                options.update(
                    overview_fd=overview.shared_fd, overview_id=self.reader.dataset_id
                )
                share["pass_fds"] = (overview.shared_fd,)
            self.child = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "hdd.native",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                **share,
            )
            if self.disconnected:
                self.child.terminate()
            transfer = asyncio.create_task(
                self.child.communicate(json.dumps(options).encode())
            )
            while not transfer.done():
                await asyncio.wait([transfer], timeout=20)
                if not transfer.done() and not self.disconnected:
                    # A long viewing session can exceed an HTTP header
                    # timeout. JSON permits leading whitespace.
                    sent = True
                    self.write(" ")
                    await self.flush()
            output, _ = transfer.result()
            if self.disconnected:
                return
            if self.child.returncode != 0:
                if sent:
                    self.write({"error": "The local section window terminated."})
                    return
                raise tornado.web.HTTPError(
                    503, reason="Could not run the local section window"
                )
            result = json.loads(output)
            final = asdict(Camera.parse(result, layout))
            if "timing" in result:
                final["timing"] = result["timing"]
            self.write(final)
        finally:
            if self.child and self.child.returncode is None:
                self.child.terminate()
                await self.child.wait()
            self.settings["presenting"] = None


class PrecomputedTile(LocalOnly, tornado.web.RequestHandler):
    """Also allow ordinary untuned Precomputed clients to open the same data."""

    async def get(self, level, key):
        index = self.reader.index
        level = int(level)
        if level >= len(index.sizes):
            raise tornado.web.HTTPError(404)
        bounds = [tuple(map(int, pair.split("-"))) for pair in key.split("_")]
        for i, view in enumerate(index.layout.views):
            shape = index.layout.chunk_shape(view)
            if all(
                start % step == 0 and start < end == min(start + step, size)
                for (start, end), step, size in zip(bounds, shape, index.sizes[level])
            ):
                position = tuple(a // t for (a, _), t in zip(bounds, shape))
                tile = index.tile(level, i, position)
                (data,) = await self.read_tiles(tile.block, [tile])
                self.set_header("Cache-Control", "no-store")
                self.set_header("Content-Type", "application/octet-stream")
                self.finish(bytes(data))
                return
        raise tornado.web.HTTPError(404)


def binary_requests(message):
    if len(message) < 4:
        raise ValueError("Missing cancellation count")
    n = struct.unpack_from("<I", message)[0]
    offset = 4 + n * 4
    size = len(message) - offset
    if (
        n > MAX_PENDING
        or size < 0
        or size > MAX_PENDING * READ.size
        or size % READ.size
    ):
        raise ValueError("Invalid tile request length")
    return struct.unpack_from(f"<{n}I", message, 4), list(
        READ.iter_unpack(memoryview(message)[offset:])
    )


def requests(index, entries):
    """Group tiles into at most one read per physical plane block."""
    groups = defaultdict(list)
    if not isinstance(entries, list) or len(entries) > index.layout.batch_limit:
        raise ValueError("Invalid batch size")
    seen = set()
    # Hundreds of tiles may share just a handful of blocks. Discard the
    # address cache after this message, even if the connection stays open.
    lookup = cache(index.block)
    for entry in entries:
        # Only the fixed-width binary decoder can supply tuples.
        if not isinstance(entry, tuple) and (
            not isinstance(entry, list)
            or len(entry) != 6
            or not all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in entry)
        ):
            raise ValueError("Invalid request")
        key, level, view, x, y, z = entry
        if key in seen:
            raise ValueError("Repeated id")
        seen.add(key)
        tile = index.tile(level, view, (x, y, z), lookup)
        groups[tile.block].append((key, tile))
    return groups


class Tiles(LocalOnly, tornado.websocket.WebSocketHandler):
    def open(self):
        self.set_nodelay(True)
        self.pending = {}

    def on_message(self, message):
        try:
            if isinstance(message, bytes):
                cancel, entries = binary_requests(message)
            else:
                # Older clients use the original JSON request format.
                msg = json.loads(message)
                if not isinstance(msg, dict):
                    raise ValueError("Expected an object")
                cancel = msg.get("cancel", [])
                if (
                    not isinstance(cancel, list)
                    or len(cancel) > MAX_PENDING
                    or any(
                        type(k) is not int or not 0 <= k <= 0xFFFFFFFF for k in cancel
                    )
                ):
                    raise ValueError("Invalid cancellation")
                entries = msg.get("read", [])
            for key in cancel:
                job = self.pending.pop(key, None)
                if job is not None:
                    task, keys = job
                    keys.remove(key)
                    if not keys:
                        task.cancel()
            groups = requests(self.reader.index, entries)
            if len(self.pending) + len(
                entries
            ) > self.reader.index.layout.batch_limit or any(
                entry[0] in self.pending for entry in entries
            ):
                raise ValueError("Too many outstanding requests or duplicate ids")
            for block, tiles in groups.items():
                keys = {key for key, _ in tiles}
                job = (asyncio.create_task(self.reply(block, tiles, keys)), keys)
                for key in keys:
                    self.pending[key] = job
        except (TypeError, ValueError, RecursionError):
            self.close(code=1008, reason="Invalid tile request")

    async def reply(self, block, entries, keys):
        try:
            chunks = await self.read_tiles(block, [tile for _, tile in entries])
            # Each spindle can reply immediately, independently of all others.
            parts = []
            for (key, _), data in zip(entries, chunks):
                if key in keys:
                    parts.extend((struct.pack("<II", key, len(data)), data))
            if parts:
                await self.write_message(b"".join(parts), binary=True)
        except tornado.websocket.WebSocketClosedError:
            pass
        except OSError:
            LOG.exception("Disk read failed")
            self.close(code=1011, reason="Disk read failed")
        finally:
            for key in keys:
                self.pending.pop(key, None)

    def on_close(self):
        for task, _ in getattr(self, "pending", {}).values():
            task.cancel()


def listen(
    reader: Reader,
    viewer_dir: Path,
    port=0,
    *,
    native=None,
    mapped=False,
    overview_mib=0,
):
    if not (viewer_dir / "index.html").is_file():
        raise FileNotFoundError("Viewer missing. Run npm run build first.")
    overview = server_overview(reader, overview_mib << 20, native)
    if overview and overview.size:
        print(
            "Preloaded shared overview" if native else "Preloaded browser overview",
            f"from level {overview.first} ({overview.size:,} bytes in {overview.load_ms:.1f} ms)",
            file=sys.stderr,
            flush=True,
        )
    sockets = tornado.netutil.bind_sockets(port, address="127.0.0.1")
    host = f"127.0.0.1:{sockets[0].getsockname()[1]}"
    token = re.escape(reader.dataset_id)
    app = tornado.web.Application(
        [
            (r"/", Start),
            (r"/favicon\.ico", Favicon),
            (r"/viewer/(.*)", Viewer, {"path": str(viewer_dir.resolve())}),
            (rf"/(volume|stock)/{token}/info", Info),
            (rf"/volume/{token}/tiles", Tiles),
            (rf"/volume/{token}/stats", Stats),
            (rf"/volume/{token}/present", NativeWindow),
            (
                rf"/(?:volume|stock)/{token}/([0-9]{{1,3}})/([0-9]{{1,10}}-[0-9]{{1,10}}_[0-9]{{1,10}}-[0-9]{{1,10}}_[0-9]{{1,10}}-[0-9]{{1,10}})",
                PrecomputedTile,
            ),
        ],
        reader=reader,
        local_host=host,
        native=native,
        mapped=mapped,
        overview=overview,
        overview_mib=overview_mib,
        pack_folder=str(reader.folder),
        websocket_max_message_size=256 << 10,
        log_function=lambda handler: None,
    )
    server = tornado.httpserver.HTTPServer(app, max_body_size=256 << 10)
    server.add_sockets(sockets)
    return server, f"http://{host}/"


async def serve(
    folder,
    viewer_dir,
    port,
    direct,
    simulation,
    native=None,
    read_from=None,
    stroke_percent=None,
    mapped=False,
    overview_mib=0,
):
    if native:
        from importlib.util import find_spec

        if not all(find_spec(x) for x in ("moderngl", "glfw", "PIL")):
            raise RuntimeError(
                "Install hdd/requirements-native.txt to enable the local section window."
            )
    reader = Reader(
        folder,
        direct=direct,
        simulation=simulation,
        read_from=read_from,
        stroke_percent=stroke_percent,
    )
    try:
        print("Reported storage", json.dumps(reader.topology), file=sys.stderr)
        if reader.devices < len(reader.physical):
            print(
                f"Only {reader.devices} filesystem device(s) for {len(reader.physical)} pack files. "
                "Use independent drives to get parallel seeks.",
                file=sys.stderr,
            )
        if simulation != "none":
            print(
                f"Modeling {reader.simulation_label} HDDs with a minimum service time per real read.",
                file=sys.stderr,
            )
        server, url = listen(
            reader,
            viewer_dir,
            port,
            native=native,
            mapped=mapped,
            overview_mib=overview_mib,
        )
        print(url, flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            server.stop()
    finally:
        reader.close()

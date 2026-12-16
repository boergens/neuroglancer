# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote, urlsplit

import numpy as np
from tornado.httpclient import AsyncHTTPClient, HTTPRequest
from tornado.websocket import websocket_connect

from hdd.layout import FORMAT, MAX_PENDING, Layout
from hdd.pack import pack
from hdd.reader import Reader
from hdd.server import listen, requests


def parse(data):
    result = {}
    offset = 0
    while offset < len(data):
        key, count = struct.unpack_from("<II", data, offset)
        offset += 8
        result[key] = data[offset : offset + count]
        offset += count
    return result


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.volume = np.random.default_rng(42).integers(
            256, size=(5, 139, 295), dtype=np.uint8
        )
        self.layout = Layout((295, 139, 5), grid=(2, 1), block_size=128, tile_size=64)
        self.manifest = pack(self.volume, self.root, self.layout)
        (self.root / "viewer").mkdir()
        (self.root / "viewer/index.html").write_text("hello")
        self.reader = Reader(self.root, simulation="15k-worst")
        self.addCleanup(self.reader.close)
        self.server, self.url = listen(self.reader, self.root / "viewer")
        self.addAsyncCleanup(self.server.close_all_connections)
        self.addCleanup(self.server.stop)
        self.base = self.url + "volume/" + self.reader.dataset_id + "/"
        self.http = AsyncHTTPClient(force_instance=True)
        self.addCleanup(self.http.close)

    async def test_limit_simulated_head_travel(self):
        for bad in (0, -1, 101, float("nan")):
            with self.assertRaisesRegex(ValueError, "stroke-percent"):
                Reader(self.root, simulation="7200", stroke_percent=bad)
        with self.assertRaisesRegex(ValueError, "simulate"):
            Reader(self.root, stroke_percent=2)
        reader = Reader(self.root, simulation="7200-worst", stroke_percent=4)
        self.addCleanup(reader.close)
        expected = (1 + 17 * 0.2) + 60000 / 7200 + 4096 / 108000
        self.assertAlmostEqual(
            reader.disks[0].modeled_time(4096, 4096) * 1000, expected
        )
        self.assertEqual(reader.stats()["simulation"], "7200-worst (4% stroke)")
        server, url = listen(reader, self.root / "viewer")
        self.addAsyncCleanup(server.close_all_connections)
        self.addCleanup(server.stop)
        response = await self.http.fetch(f"{url}volume/{reader.dataset_id}/info")
        self.assertEqual(json.loads(response.body)[FORMAT]["strokePercent"], 4)
        self.assertFalse(reader.independent_hdds)

    async def connect(self):
        conn = await websocket_connect(
            HTTPRequest(
                self.base.replace("http://", "ws://") + "tiles",
                headers={"Origin": self.url[:-1]},
            )
        )
        self.addCleanup(conn.close)
        return conn

    async def test_viewer_and_metadata(self):
        root = await self.http.fetch(
            self.url, follow_redirects=False, raise_error=False
        )
        location = urlsplit(root.headers["Location"])
        state = json.loads(unquote(location.fragment[1:]))
        self.assertEqual(
            state["layers"][0]["source"], "precomputed://" + self.base[:-1]
        )
        self.assertEqual(state["dimensions"]["x"], [20e-9, "m"])
        self.assertEqual(state["layout"], "4panel")
        self.assertEqual(state["concurrentDownloads"], self.layout.batch_limit)
        self.assertEqual(
            (await self.http.fetch(self.url[:-1] + location.path)).body, b"hello"
        )
        info = json.loads((await self.http.fetch(self.base + "info")).body)
        self.assertEqual(info[FORMAT]["grid"], [2, 1])
        self.assertEqual(info[FORMAT]["diskBytes"], self.reader.index.lengths)
        self.assertEqual(info[FORMAT]["simulation"], "15k-worst")
        self.assertNotIn("strokePercent", info[FORMAT])
        self.assertNotIn("overview", info[FORMAT])
        self.assertNotIn("files", info[FORMAT])
        stock = self.base.replace("/volume/", "/stock/")
        self.assertNotIn(
            FORMAT, json.loads((await self.http.fetch(stock + "info")).body)
        )
        response = await self.http.fetch(stock + "0/256-295_128-139_2-3")
        self.assertEqual(response.body, self.volume[2, 128:, 256:].tobytes())
        for path in ["0/256-300_128-139_2-3", "0/0-64_0-64_1-3", "99/0-1_0-1_0-1"]:
            error = await self.http.fetch(self.base + path, raise_error=False)
            self.assertEqual(error.code, 404)

    async def test_overview_browser_websocket_and_http(self):
        server, base = listen(self.reader, self.root / "viewer", overview_mib=16)
        self.addAsyncCleanup(server.close_all_connections)
        self.addCleanup(server.stop)
        self.url = base
        self.base = base + "volume/" + self.reader.dataset_id + "/"
        info = json.loads((await self.http.fetch(self.base + "info")).body)
        self.assertTrue(info[FORMAT]["overview"]["browser"])
        self.assertNotIn("overview_fd", info[FORMAT])
        conn = await self.connect()
        detail = self.reader.index.tile(1, 0, (1, 0, 1))
        expected = bytes((await self.reader.read(detail.block, [detail]))[0])
        before = self.reader.stats()["reads"]
        with patch.object(
            self.reader, "read", side_effect=AssertionError("Unexpected read")
        ):
            conn.write_message({"read": [[3, 1, 0, 1, 0, 1], [4, 1, 0, 0, 0, 1]]})
            response = parse(await asyncio.wait_for(conn.read_message(), 3))
            self.assertEqual(response[3], expected)
            tile = await self.http.fetch(self.base + "1/64-128_0-64_1-2")
            self.assertEqual(tile.body, expected)
        stats = json.loads((await self.http.fetch(self.base + "stats")).body)
        self.assertEqual(stats["overview_tiles"], 3)
        self.assertEqual(stats["reads"], before)
        full = await self.http.fetch(self.base + "0/64-128_0-64_1-2")
        self.assertEqual(full.body, self.volume[1, :64, 64:128].tobytes())
        self.assertEqual(sum(self.reader.stats()["reads"]), sum(before) + 1)

    async def test_local_access(self):
        for headers in [
            {"Origin": "http://other.test"},
            {"Host": "other.test"},
            {"Origin": "null"},
        ]:
            result = await self.http.fetch(
                self.base + "info", headers=headers, raise_error=False
            )
            self.assertEqual(result.code, 403)
        for path in ["manifest.json", "viewer/../manifest.json", "volume/unknown/info"]:
            result = await self.http.fetch(self.url + path, raise_error=False)
            self.assertIn(result.code, (403, 404))

    async def test_native_camera_only(self):
        camera = dict(position=[17.5, 8.5, 3.5], zoom=1.25, views=["xy"])

        async def request(url, body, origin=None):
            result = await self.http.fetch(
                url,
                method="POST",
                body=json.dumps(body),
                headers={
                    "Content-Type": "application/json",
                    "Origin": origin or self.url[:-1],
                },
                raise_error=False,
            )
            return result

        self.assertEqual((await request(self.base + "present", camera)).code, 404)
        server, base = listen(
            self.reader, self.root / "viewer", native="window", overview_mib=32
        )
        self.addAsyncCleanup(server.close_all_connections)
        self.addCleanup(server.stop)
        url = base + "volume/" + self.reader.dataset_id + "/present"
        info = json.loads(
            (await self.http.fetch(url.removesuffix("present") + "info")).body
        )
        self.assertEqual(info[FORMAT]["overview"]["budgetMiB"], 32)
        self.assertEqual(info[FORMAT]["overview"]["first"], 1)
        self.assertGreater(info[FORMAT]["overview"]["bytes"], 0)
        with patch("hdd.server.asyncio.create_subprocess_exec") as launch:
            launch.return_value.returncode = 0
            launch.return_value.communicate = AsyncMock(
                return_value=(json.dumps(camera).encode(), None)
            )
            self.assertEqual(
                (await request(url, camera, "http://other.test")).code, 403
            )
            self.assertEqual(
                (
                    await request(url, {**camera, "position": [-1, 2, 0]}, base[:-1])
                ).code,
                400,
            )
            for bad in (0, True, "28", float("inf")):
                for key in ("targetMs", "refreshHz"):
                    response = await request(url, {**camera, key: bad}, base[:-1])
                    self.assertEqual(response.code, 400)
            for bad in (0, True, 1.5, 3, "2"):
                response = await request(
                    url, {**camera, "displayIntervals": bad}, base[:-1]
                )
                self.assertEqual(response.code, 400)
            launch.assert_not_awaited()
            response = await request(
                url,
                {
                    **camera,
                    "folder": "unexpected",
                    "fullscreen": True,
                    "overview_mib": 8000,
                    "overview_fd": -100,
                    "overview_id": "other",
                },
                base[:-1],
            )
            self.assertEqual(response.code, 200)
            self.assertEqual(camera, json.loads(response.body))
            launch.assert_awaited_once()
            options = json.loads(launch.return_value.communicate.await_args.args[0])
            self.assertEqual(options["camera"], camera)
            self.assertEqual(options["folder"], str(self.root.resolve()))
            self.assertEqual(options["overview_mib"], 32)
            if info[FORMAT]["overview"]["browser"]:
                self.assertEqual(
                    launch.await_args.kwargs["pass_fds"], (options["overview_fd"],)
                )
                self.assertEqual(
                    os.fstat(options["overview_fd"]).st_size,
                    info[FORMAT]["overview"]["bytes"],
                )
                self.assertEqual(options["overview_id"], self.reader.dataset_id)
            else:
                self.assertNotIn("overview_fd", options)
            self.assertFalse(options["fullscreen"])
            self.assertEqual(options["target_ms"], 30)
            self.assertEqual(options["refresh_hz"], 240)
            self.assertEqual(options["display_intervals"], 2)
            timing = dict(screen=[1920, 1080], views=["xy"], samples=[])
            launch.return_value.communicate.return_value = (
                json.dumps({**camera, "timing": timing, "folder": "private"}).encode(),
                None,
            )
            response = await request(
                url,
                {
                    **camera,
                    "targetMs": 25.5,
                    "refreshHz": 119.88,
                    "displayIntervals": 1,
                },
                base[:-1],
            )
            self.assertEqual(json.loads(response.body), {**camera, "timing": timing})
            options = json.loads(launch.return_value.communicate.await_args.args[0])
            self.assertEqual(options["target_ms"], 25.5)
            self.assertEqual(options["refresh_hz"], 119.88)
            self.assertEqual(options["display_intervals"], 1)

    async def test_coalesces_and_measures(self):
        conn = await self.connect()
        conn.write_message(
            {"read": [[17, 0, 0, 0, 0, 2], [18, 0, 0, 1, 1, 2], [19, 0, 0, 2, 0, 2]]}
        )
        tiles = {}
        for _ in range(2):
            tiles.update(parse(await asyncio.wait_for(conn.read_message(), 3)))
        self.assertEqual(tiles[17], self.volume[2, :64, :64].tobytes())
        self.assertEqual(tiles[18], self.volume[2, 64:128, 64:128].tobytes())
        self.assertEqual(tiles[19], self.volume[2, :64, 128:192].tobytes())
        stats = json.loads((await self.http.fetch(self.base + "stats")).body)
        self.assertEqual(stats["reads"], [1, 1, 0, 0, 0, 0])
        self.assertEqual(stats["bytes"], [16384, 4096, 0, 0, 0, 0])
        for i in [0, 1]:
            self.assertGreater(stats["modeled_ms"][i], 11)
            self.assertGreaterEqual(stats["service_ms"][i], stats["modeled_ms"][i])

    async def test_binary_tiles_share_blocks(self):
        conn = await self.connect()
        idx = self.reader.index
        with patch.object(idx, "block", wraps=idx.block) as lookup:
            await conn.write_message(
                struct.pack("<I", 0)
                + struct.pack("<IBBIII", 1, 0, 0, 0, 0, 2)
                + struct.pack("<IBBIII", 0xFFFFFFFF, 0, 0, 1, 1, 2),
                binary=True,
            )
            data = parse(await asyncio.wait_for(conn.read_message(), 3))
            self.assertEqual(data[1], self.volume[2, :64, :64].tobytes())
            self.assertEqual(data[0xFFFFFFFF], self.volume[2, 64:128, 64:128].tobytes())
            self.assertEqual(lookup.call_count, 1)
            await conn.write_message(
                struct.pack("<IIBBIII", 0, 1, 0, 0, 0, 1, 2), binary=True
            )
            data = parse(await asyncio.wait_for(conn.read_message(), 3))
            self.assertEqual(data[1], self.volume[2, 64:128, :64].tobytes())
            self.assertEqual(lookup.call_count, 2)

    async def test_reject_invalid_binary_before_io(self):
        valid = struct.pack("<IBBIII", 17, 0, 0, 0, 1, 2)
        header = struct.pack("<I", 0)
        for invalid in (
            b"",
            header[:3],
            struct.pack("<I", 1),
            struct.pack("<I", 0xFFFFFFFF),
            header + valid[:-1],
            header + valid * 2,
            header + valid * (MAX_PENDING + 1),
            header + struct.pack("<IBBIII", 12, 0, 0, 0, 0, 1 << 24),
            header + struct.pack("<IBBIII", 12, 0, 3, 0, 0, 2),
        ):
            conn = await self.connect()
            await conn.write_message(invalid, binary=True)
            self.assertIsNone(await asyncio.wait_for(conn.read_message(), 3))
            self.assertEqual(conn.close_code, 1008)
        self.assertEqual(sum(self.reader.stats()["reads"]), 0)

    async def test_cancel_part_and_all_of_block(self):
        conn = await self.connect()
        started = asyncio.Event()
        finish = asyncio.Event()
        original = self.reader.read

        async def hold(block, tiles):
            started.set()
            await finish.wait()
            return await original(block, tiles)

        self.reader.read = hold
        conn.write_message(
            {"read": [[1, 0, 0, 0, 0, 1], [2, 0, 0, 1, 0, 1], [3, 0, 0, 2, 0, 1]]}
        )
        await asyncio.wait_for(started.wait(), 3)
        conn.write_message(
            struct.pack("<III", 2, 1, 3) + struct.pack("<IBBIII", 4, 0, 0, 2, 0, 2),
            binary=True,
        )
        # The new batch reached the server before we release the I/O.
        started.clear()
        await asyncio.wait_for(started.wait(), 3)
        finish.set()
        tiles = {}
        for _ in range(2):
            tiles.update(parse(await asyncio.wait_for(conn.read_message(), 3)))
        self.assertEqual(set(tiles), {2, 4})
        self.assertEqual(tiles[2], self.volume[1, :64, 64:128].tobytes())
        self.assertEqual(self.reader.stats()["reads"][:2], [1, 1])

    async def test_invalid_messages(self):
        tile = [1, 0, 0, 0, 0, 0]
        for msg in [
            "[",
            {"cancel": {}},
            {"cancel": [False]},
            {"read": [tile, tile]},
            {"read": [[True, 0, 0, 0, 0, 0]]},
            {"read": [[1, 0, 0, 100, 0, 0]]},
        ]:
            conn = await self.connect()
            conn.write_message(msg)
            self.assertIsNone(await asyncio.wait_for(conn.read_message(), 3))
            self.assertEqual(conn.close_code, 1008)
        with self.assertRaises(ValueError):
            requests(self.reader.index, [tile] * (self.layout.batch_limit + 1))
        self.assertEqual(sum(self.reader.stats()["reads"]), 0)

    @unittest.skipUnless(hasattr(os, "O_DIRECT"), "O_DIRECT unavailable")
    async def test_direct(self):
        try:
            reader = Reader(self.root, direct=True)
        except OSError as e:
            import errno

            if e.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("This filesystem does not support aligned O_DIRECT")
            raise
        self.addCleanup(reader.close)
        tile = reader.index.tile(0, 0, (4, 2, 4))
        (result,) = await reader.read(tile.block, [tile])
        self.assertEqual(bytes(result), self.volume[4, 128:, 256:].tobytes())

    def test_rejects_swapped_or_truncated_files(self):
        file = self.root / "manifest.json"
        self.manifest["files"].reverse()
        file.write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(ValueError, "Wrong dataset or spindle"):
            Reader(self.root)
        self.manifest["files"].reverse()
        file.write_text(json.dumps(self.manifest))
        with (self.root / self.manifest["files"][0]).open("r+b") as f:
            f.truncate(4096)
        with self.assertRaisesRegex(ValueError, "Unexpected file size"):
            Reader(self.root)

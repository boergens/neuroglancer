# SPDX-License-Identifier: Apache-2.0
"""Compare WebGL and native frames with the original, small ZYX uint8 image.

Use the optional third argument of tests/hdd/frames.mjs to export digests.
This independent check computes the pyramid from the source instead of
using the pack indices to establish the expected color of any pixel.
"""

import argparse
import asyncio
import hashlib
import json
from contextlib import ExitStack
from pathlib import Path

import moderngl
import numpy as np
from test_render import next_level, reference

from hdd.reader import Reader
from hdd.render import SectionRenderer, color_target
from hdd.sections import Camera, panels


async def compare(args):
    spec = json.loads(args.frames.read_bytes())
    frames = spec["frames"]
    size = tuple(spec["size"])
    levels = [np.load(args.input, mmap_mode="r")]
    if levels[0].dtype != np.uint8 or levels[0].shape != size[::-1]:
        raise ValueError("Expected the matching ZYX uint8 source")
    w, h = (frames[0]["panels"][0][key] for key in ("width", "height"))
    screen = (2 * w, 2 * h)
    with ExitStack() as stack:
        ctx = moderngl.create_standalone_context(
            **({"backend": "egl"} if args.egl else {})
        )
        stack.callback(ctx.release)
        reader = Reader(args.pack, direct=args.mapped)
        stack.callback(reader.close)
        if args.mapped:
            reader.enable_batches("aio")
        if tuple(reader.index.layout.size) != size:
            raise ValueError("The pack size differs from the served volume")
        while len(levels) < len(reader.index.sizes):
            levels.append(next_level(levels[-1]))
        renderer = SectionRenderer(ctx, reader, mapped=args.mapped)
        stack.callback(renderer.release)
        target = color_target(ctx, screen)
        stack.callback(target.release)
        total = 0
        for number, frame in enumerate(frames, 1):
            camera = Camera(tuple(frame["position"]), frame["zoom"], ("xy", "xz", "yz"))
            await renderer.frame(camera, target, reuse=True)
            native = np.frombuffer(
                target.read(components=1, alignment=1), np.uint8
            ).reshape(screen[::-1])[::-1]
            expected = reference(size, levels, camera, *screen)
            np.testing.assert_array_equal(
                native, expected, err_msg=f"Native jump {number}"
            )
            for panel, record in zip(
                panels(camera.views, *screen), frame["panels"], strict=True
            ):
                if (record["width"], record["height"]) != (w, h):
                    raise ValueError("The WebGL panel size changed")
                rows = expected[panel.top : panel.top + h, panel.left : panel.left + w]
                # WebGL readPixels returns the bottom row first.
                if hashlib.sha256(rows[::-1].tobytes()).digest() != bytes(
                    record["grayscale"]
                ):
                    raise ValueError(
                        f"WebGL jump {number}, {panel.view} differs from source"
                    )
                total += rows.size
        print(ctx.info["GL_RENDERER"])
        print(f"WebGL and native viewers matched all {total:,} section pixels.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack", type=Path)
    parser.add_argument("input", type=Path, help="Unpacked ZYX .npy file")
    parser.add_argument("frames", type=Path, help="Digests from frames.mjs")
    parser.add_argument("--egl", action="store_true", help="Use a headless EGL context")
    parser.add_argument(
        "--mapped",
        action="store_true",
        help="Use direct Linux AIO into mapped GL buffers",
    )
    asyncio.run(compare(parser.parse_args()))

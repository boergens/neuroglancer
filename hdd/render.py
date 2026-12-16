# SPDX-License-Identifier: Apache-2.0
"""Upload packed sections without reformatting them on the CPU."""

import math
import time
from collections import Counter
from contextlib import aclosing

import numpy as np

from .layout import ALIGNMENT
from .sections import Camera, Region, visible_regions

VERTEX = """#version 330
void main() {
  vec2 point = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  gl_Position = vec4(2.0 * point - 1.0, 0.0, 1.0);
}
"""

# Resolve the on-disk tile layout in the fragment shader. Coordinates are
# relative to this block so precision at the far end of a large volume is
# independent of absolute position.
FRAGMENT = """#version 330
uniform usampler2D pixels;
uniform int tileSize;
uniform ivec2 blockSize;
uniform int skip;
uniform isampler2D addresses;
uniform int axisRow;
uniform bool transposed;
out vec4 color;
void main() {
  ivec2 screen = ivec2(gl_FragCoord.xy);
  ivec2 point = ivec2(texelFetch(addresses, ivec2(screen.x, axisRow), 0).r,
                      texelFetch(addresses, ivec2(screen.y, axisRow+1), 0).r);
  ivec2 origin = (point / tileSize) * tileSize;
  ivec2 size = min(ivec2(tileSize), blockSize - origin);
  ivec2 delta = point - origin;
  int offset = origin.y * blockSize.x + origin.x * size.y - skip;
  offset += transposed ? delta.x * size.y + delta.y : delta.y * size.x + delta.x;
  uint value = texelFetch(pixels, ivec2(offset & 4095, offset >> 12), 0).r;
  color = vec4(vec3(float(value) / 255.0), 1.0);
}
"""


class SectionRenderer:
    """The same renderer targets a window back buffer or a benchmark FBO."""

    def __init__(self, ctx, reader):
        self.ctx = ctx
        self.reader = reader
        self.index = reader.index
        self.program = ctx.program(vertex_shader=VERTEX, fragment_shader=FRAGMENT)
        self.vao = ctx.vertex_array(self.program, [])
        self.program["pixels"].value = 0
        self.program["addresses"].value = 1
        self.addresses = None
        self.axes = None
        self.program["tileSize"].value = self.index.layout.tile_size
        # Reuse texture storage across jumps. Each row holds one aligned page.
        self.rows = math.ceil(self.index.layout.block_size**2 / ALIGNMENT)
        self.textures = []

    def release(self):
        if self.axes is not None:
            self.axes.release()
        for tex in self.textures:
            tex.release()
        self.vao.release()
        self.program.release()

    def draw_region(self, i, region: Region, data):
        ctx = self.ctx
        # Bound resident storage even on a large display with tiny blocks.
        i %= 32
        if i >= len(self.textures):
            tex = ctx.texture((ALIGNMENT, self.rows), 1, dtype="u1")
            tex.filter = ctx.NEAREST, ctx.NEAREST
            self.textures.append(tex)
        texture = self.textures[i]
        texture.write(
            data, viewport=(0, 0, ALIGNMENT, len(data) // ALIGNMENT), alignment=1
        )
        texture.use(0)
        ctx.scissor = region.scissor
        uniforms = self.program
        uniforms["blockSize"].value = region.block.width, region.block.height
        uniforms["axisRow"].value = region.axis_row
        uniforms["transposed"].value = region.panel.view == "yz"
        uniforms["skip"].value = region.start
        self.vao.render(vertices=3)

    async def frame(self, camera: Camera, target, *, finish=True, capture=None):
        start = time.perf_counter()
        width, height = target.size
        ctx = self.ctx
        length, rows = max(width, height), 2 * len(camera.views)
        if self.axes is None or self.axes.size != (length, rows):
            if self.axes is not None:
                self.axes.release()
            self.axes = ctx.texture((length, rows), 1, dtype="i4")
            self.axes.filter = ctx.NEAREST, ctx.NEAREST
            self.addresses = np.zeros((rows, length), dtype=np.int32)
        regions = list(
            visible_regions(self.index, camera, width, height, self.addresses)
        )
        counts = Counter(r.block.disk for r in regions)
        self.axes.write(self.addresses)
        self.axes.use(1)
        target.use()
        ctx.viewport = 0, 0, width, height
        ctx.scissor = None
        ctx.disable(ctx.BLEND | ctx.DEPTH_TEST)
        target.clear(0, 0, 0, 1)
        delivered = start
        try:
            i = 0
            async with aclosing(self.reader.read_regions(regions)) as reads:
                async for region, data in reads:
                    delivered = time.perf_counter()
                    if capture is not None:
                        raw = data.obj if isinstance(data, memoryview) else data
                        capture[region.block] = region.start, raw, region.count
                    self.draw_region(i, region, data)
                    i += 1
        finally:
            ctx.scissor = None
        submitted = time.perf_counter()
        if finish:
            ctx.finish()
        end = time.perf_counter()
        return dict(
            ms=(end - start) * 1000,
            submit_ms=(submitted - start) * 1000,
            last_read_ms=(delivered - start) * 1000,
            reads=len(regions),
            serial=max(counts.values(), default=0),
            bytes=sum(r.count for r in regions),
            level=camera.level(self.index),
        )

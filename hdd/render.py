# SPDX-License-Identifier: Apache-2.0
"""Upload packed sections without reformatting them on the CPU."""

import math
import time
from collections import Counter
from contextlib import aclosing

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
uniform vec2 center;
uniform vec2 extent;
uniform vec2 panelCenter;
uniform vec2 stepSize;
uniform bool transposed;
out vec4 color;
void main() {
  vec2 p = center + (gl_FragCoord.xy - panelCenter) * stepSize;
  if (any(lessThan(p, vec2(0))) || any(greaterThanEqual(p, extent))) discard;
  ivec2 point = ivec2(floor(p));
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
        self.program["tileSize"].value = self.index.layout.tile_size
        # Reuse texture storage across jumps. Each row holds one aligned page.
        self.rows = math.ceil(self.index.layout.block_size**2 / ALIGNMENT)
        self.textures = []

    def release(self):
        for tex in self.textures:
            tex.release()
        self.vao.release()
        self.program.release()

    def draw_region(self, i, region: Region, data, height):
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
        p, b, _, _, center, clip, step = region
        bottom = height - p.top - p.height
        middle = (p.left + p.width / 2, bottom + p.height / 2)
        # Limit the shader to the covered rectangle. The exact fractional
        # clip is tested in the shader at the fragment center.
        sx = p.direction * step
        x0 = middle[0] - center[0] / sx
        x1 = x0 + clip[0] / sx
        y1 = middle[1] + center[1] / step
        y0 = y1 - clip[1] / step
        left = max(p.left, math.floor(min(x0, x1)))
        right = min(p.left + p.width, math.ceil(max(x0, x1)))
        lo = max(bottom, math.floor(y0))
        hi = min(bottom + p.height, math.ceil(y1))
        if left >= right or lo >= hi:
            return
        ctx.scissor = left, lo, right - left, hi - lo
        uniforms = self.program
        uniforms["blockSize"].value = b.width, b.height
        uniforms["center"].value = center
        uniforms["extent"].value = clip
        uniforms["panelCenter"].value = middle
        uniforms["stepSize"].value = sx, -step
        uniforms["transposed"].value = p.view == "yz"
        uniforms["skip"].value = region.start
        self.vao.render(vertices=3)

    async def frame(self, camera: Camera, target, *, finish=True, capture=None):
        start = time.perf_counter()
        width, height = target.size
        regions = list(visible_regions(self.index, camera, width, height))
        counts = Counter(r.block.disk for r in regions)
        target.use()
        ctx = self.ctx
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
                    self.draw_region(i, region, data, height)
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

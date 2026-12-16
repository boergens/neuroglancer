# SPDX-License-Identifier: Apache-2.0
"""Upload packed sections without reformatting them on the CPU."""

import struct
import time
from collections import Counter
from contextlib import aclosing

import numpy as np

from .layout import ALIGNMENT, Block
from .sections import Camera, Region, visible_regions

MAX_TEXTURES = 32


def color_target(ctx, size):
    """All regions have non-overlapping scissors. No depth plane is needed."""
    return ctx.framebuffer(ctx.renderbuffer(size, components=4))


VERTEX = """#version 330
void main() {
  vec2 point = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  gl_Position = vec4(2.0 * point - 1.0, 0.0, 1.0);
}
"""

# Nonoverlapping rectangles, with edges at integer framebuffer coordinates.
# The uniform array uses 3 ivec4s per rectangle, or 768 components.
BATCH_SIZE = 64
BATCH_VERTEX = (
    f"#version 330\n#define BATCH_SIZE {BATCH_SIZE}\n"
    + """
uniform ivec4 regions[3 * BATCH_SIZE];
uniform vec2 screenSize;
flat out ivec2 blockSize;
flat out int skip;
flat out int firstColumn;
flat out int axisRow;
flat out int transposed;
void main() {
  int i = gl_InstanceID * 3;
  ivec4 bounds = regions[i];
  ivec2 corner = ivec2(gl_VertexID & 1, gl_VertexID >> 1);
  vec2 pixel = vec2(bounds.xy + corner * bounds.zw);
  gl_Position = vec4(2.0 * pixel / screenSize - 1.0, 0.0, 1.0);
  ivec4 block = regions[i+1];
  blockSize = block.xy;
  skip = block.z;
  firstColumn = block.w;
  axisRow = regions[i+2].x;
  transposed = regions[i+2].y;
}
"""
)

# Resolve the on-disk tile layout in the fragment shader. Coordinates are
# relative to this block so precision at the far end of a large volume is
# independent of absolute position.
FRAGMENT = """
#ifdef MAPPED
uniform usamplerBuffer pixels;
#else
uniform usampler2D pixels;
#endif
#ifdef BATCH
#define REGION flat in
#else
#define REGION uniform
#endif
uniform ivec2 tileSize;
REGION ivec2 blockSize;
REGION int skip;
REGION int firstColumn;
uniform isampler2D addresses;
REGION int axisRow;
REGION int transposed;
out vec4 color;
void main() {
  ivec2 screen = ivec2(gl_FragCoord.xy);
  ivec2 point = ivec2(texelFetch(addresses, ivec2(screen.x, axisRow), 0).r,
                      texelFetch(addresses, ivec2(screen.y, axisRow+1), 0).r);
  ivec2 origin = (point / tileSize) * tileSize;
  ivec2 size = min(tileSize, blockSize - origin);
  ivec2 delta = point - origin;
  int offset = firstColumn < 0
     ? origin.y * blockSize.x + origin.x * size.y
     : (origin.x - firstColumn) * blockSize.y;
  offset -= skip;
  offset += transposed != 0 ? delta.x * size.y + delta.y : delta.y * size.x + delta.x;
#ifdef MAPPED
  uint value = texelFetch(pixels, offset).r;
#else
  uint value = texelFetch(pixels, ivec2(offset & 4095, offset >> 12), 0).r;
#endif
  color = vec4(vec3(float(value) / 255.0), 1.0);
}
"""


class RegionBatch:
    """Draw completed reads together when they share a mapped texture."""

    record = struct.Struct("=10i8x")

    def __init__(self, ctx, layout):
        self.ctx = ctx
        self.data = bytearray(self.record.size * BATCH_SIZE)
        self.program = ctx.program(
            vertex_shader=BATCH_VERTEX,
            fragment_shader="#version 330\n#define MAPPED\n#define BATCH\n" + FRAGMENT,
        )
        self.program["pixels"].value = 0
        self.program["addresses"].value = 1
        self.program["tileSize"].value = layout.tile_size, layout.tile_height
        self.vao = ctx.vertex_array(self.program, [])

    def begin(self, texture, screen):
        self.count = 0
        texture.use()
        self.program["screenSize"].value = screen

    def add(self, region, skip, first):
        self.record.pack_into(
            self.data,
            self.count * self.record.size,
            *region.scissor,
            region.block.width,
            region.block.height,
            skip,
            first,
            region.axis_row,
            region.panel.view == "yz",
        )
        self.count += 1
        if self.count == BATCH_SIZE:
            self.flush()

    def flush(self):
        if self.count:
            self.program["regions"].write(self.data)
            self.vao.render(
                mode=self.ctx.TRIANGLE_STRIP, vertices=4, instances=self.count
            )
            self.count = 0

    def release(self):
        self.vao.release()
        self.program.release()


class SectionRenderer:
    """The same renderer targets a window back buffer or a benchmark FBO."""

    def __init__(self, ctx, reader, *, mapped=False):
        self.ctx = ctx
        self.reader = reader
        self.index = reader.index
        self.pool = None
        self.mapped = False
        self.region_batch = None
        if mapped:
            from .mapped import MappedPool

            if not reader.batch:
                raise ValueError("Mapped reads require --direct and Linux AIO")
            self.pool = MappedPool(ctx, reader)
            if reader.batch.capacity > MAX_TEXTURES:
                self.region_batch = RegionBatch(ctx, self.index.layout)
        self.programs = {}
        for use_buffer in [False, True] if mapped else [False]:
            prefix = "#version 330\n" + ("#define MAPPED\n" if use_buffer else "")
            program = ctx.program(
                vertex_shader=VERTEX, fragment_shader=prefix + FRAGMENT
            )
            self.programs[use_buffer] = program, ctx.vertex_array(program, [])
            program["pixels"].value = 0
            program["addresses"].value = 1
            program["tileSize"].value = (
                self.index.layout.tile_size,
                self.index.layout.tile_height,
            )
            program["firstColumn"].value = -1
        self.addresses = None
        self.axes = None
        # Reuse texture storage across jumps. Each row holds one aligned page.
        self.rows = self.index.layout.max_block_bytes // ALIGNMENT
        self.textures = []
        # Keep only the previous frame's mapping into the texture pool.
        self.resident: dict[Block, tuple[int, int, int]] = {}

    def release(self):
        if self.axes is not None:
            self.axes.release()
        for tex in self.textures:
            tex.release()
        if self.pool:
            self.pool.release()
        if self.region_batch:
            self.region_batch.release()
        for program, vao in self.programs.values():
            vao.release()
            program.release()

    def draw_region(self, slot, region: Region, skip, batch):
        first = -1
        if self.index.layout.bands:
            # Band offsets can exceed 32 bits. Address the window relative
            # to the tile column containing its first aligned byte.
            tile = self.index.layout.tile_size
            first = skip // region.block.height // tile * tile
            skip -= first * region.block.height
        if self.mapped:
            skip -= self.pool.slots[slot].padding
            if batch:
                batch.add(region, skip, first)
                return
            self.pool.slots[slot].use()
        else:
            self.textures[slot].use(0)
        self.ctx.scissor = region.scissor
        uniforms, vao = self.programs[self.mapped]
        uniforms["blockSize"].value = region.block.width, region.block.height
        uniforms["axisRow"].value = region.axis_row
        uniforms["transposed"].value = region.panel.view == "yz"
        if first >= 0:
            uniforms["firstColumn"].value = first
        uniforms["skip"].value = skip
        vao.render(vertices=3)

    async def frame(
        self, camera: Camera, target, *, finish=True, capture=None, reuse=False
    ):
        start = time.perf_counter()
        width, height = target.size
        ctx = self.ctx
        length, rows = max(width, height), 2 * len(camera.views)
        resize = self.axes is None or self.axes.size != (length, rows)
        if resize:
            self.addresses = np.zeros((rows, length), dtype=np.int32)
        regions = list(
            visible_regions(self.index, camera, width, height, self.addresses)
        )
        fits_textures = len(regions) <= MAX_TEXTURES
        if self.pool:
            if self.pool.key != (camera.views, target.size):
                # Changing the display geometry can replace the mapped pool.
                self.resident.clear()
            self.pool.prepare(
                self.index, camera.views, target.size, group_above=MAX_TEXTURES
            )
        cached, missing = [], []
        next_frame = {}
        # When a large frame follows an ordinary upload, start it afresh.
        # Its pieces cannot mix mapped and ordinary textures.
        reuse = reuse and (self.mapped or fits_textures)
        for r in regions:
            hit = self.resident.get(r.block) if reuse else None
            if hit and hit[1] <= r.start and r.start + r.count <= hit[2]:
                cached.append((r, hit))
                next_frame[r.block] = hit
            else:
                missing.append(r)
        self.resident.clear()
        slots = None
        if self.pool:
            available = self.pool.available()
            # A cached winner needs only its original slot. Its peer may
            # still be in flight, or may already be free for a new read.
            if missing and (self.mapped or not cached):
                self.mapped = (
                    len(missing) * self.reader.copies + len(cached) <= len(available)
                    and self.reader.can_batch(missing)
                    and all(r.count <= len(self.pool.slots[0].data) for r in missing)
                )
                if not self.mapped and cached:
                    # A frame uses one shader and one storage type.
                    cached.clear()
                    next_frame.clear()
                    missing = regions
            if self.mapped:
                slots = available
        if slots is None:
            slots = list(range(MAX_TEXTURES))
        keep = self.mapped or fits_textures
        batch = (
            self.region_batch
            if self.mapped and not fits_textures and self.pool.shared
            else None
        )
        counts = Counter(r.block.disk for r in missing)
        for _, (slot, _, _) in cached:
            slots.remove(slot)
        options = {}
        if self.mapped and missing:
            # With AIO, the destination must be chosen before submission.
            # With two copies only the winner's destination is drawn.
            assigned = slots[: len(missing) * self.reader.copies]
            buffers = [self.pool.slots[slot].data for slot in assigned]
            destinations = {id(buf): slot for buf, slot in zip(buffers, assigned)}
            options["buffers"] = buffers
        dispatched = delivered = start

        def prepare():
            nonlocal dispatched
            dispatched = time.perf_counter()
            if resize:
                if self.axes is not None:
                    self.axes.release()
                self.axes = ctx.texture((length, rows), 1, dtype="i4")
                self.axes.filter = ctx.NEAREST, ctx.NEAREST
            # A band can be many GB wide. Only grow textures for the
            # visible byte range. Never replace a slot held by a cache hit.
            texture_rows = self.rows
            if self.index.layout.bands and missing:
                pages = max(r.count for r in missing) // ALIGNMENT
                texture_rows = min(self.rows, 1 << (pages - 1).bit_length())
            for slot in [] if self.mapped else slots[: len(missing)]:
                if (
                    slot < len(self.textures)
                    and self.textures[slot].height >= texture_rows
                ):
                    continue
                tex = ctx.texture((ALIGNMENT, texture_rows), 1, dtype="u1")
                tex.filter = ctx.NEAREST, ctx.NEAREST
                if slot < len(self.textures):
                    self.textures[slot].release()
                    self.textures[slot] = tex
                else:
                    self.textures.append(tex)
            self.axes.write(self.addresses)
            self.axes.use(1)
            target.use()
            ctx.viewport = 0, 0, width, height
            ctx.scissor = None
            ctx.disable(ctx.BLEND | ctx.DEPTH_TEST)
            target.clear(0, 0, 0, 1)
            if batch:
                batch.begin(self.pool.shared, target.size)
            for r, (slot, begin, _) in cached:
                self.draw_region(slot, r, begin, batch)

        try:
            i = 0
            async with aclosing(
                self.reader.read_regions(missing, prepare, **options)
            ) as reads:
                async for region, data in reads:
                    delivered = time.perf_counter()
                    if capture is not None:
                        raw = data.obj if isinstance(data, memoryview) else data
                        capture[region.block] = region.start, raw, region.count
                    if self.mapped:
                        slot = destinations[id(data.obj)]
                    else:
                        slot = slots[i % MAX_TEXTURES]
                        self.textures[slot].write(
                            data,
                            viewport=(0, 0, ALIGNMENT, len(data) // ALIGNMENT),
                            alignment=1,
                        )
                    self.draw_region(slot, region, region.start, batch)
                    if keep:
                        next_frame[region.block] = (
                            slot,
                            region.start,
                            region.start + region.count,
                        )
                    i += 1
                if batch:
                    batch.flush()
        finally:
            if self.mapped:
                # A failed or cancelled frame can also have pending draws.
                self.pool.sampled()
            ctx.scissor = None
        self.resident = next_frame
        submitted = time.perf_counter()
        if finish:
            ctx.finish()
        end = time.perf_counter()
        return dict(
            ms=(end - start) * 1000,
            submit_ms=(submitted - start) * 1000,
            dispatch_ms=(dispatched - start) * 1000,
            last_read_ms=(delivered - start) * 1000,
            reads=len(missing),
            mapped=self.mapped,
            reused=len(cached),
            serial=max(counts.values(), default=0),
            bytes=sum(r.count for r in missing),
            level=camera.level(self.index),
        )

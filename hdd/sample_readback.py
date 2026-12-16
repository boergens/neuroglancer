# SPDX-License-Identifier: Apache-2.0
"""Read back the same verification samples without downloading a whole frame."""

import numpy as np

from .render import VERTEX, color_target

# At most three panels of (29 + 2) × (17 + 1) samples including center pixels.
CAPACITY = 2048

FRAGMENT = """#version 330
uniform sampler2D image;
uniform isampler2D positions;
out vec4 color;
void main() {
  ivec2 addr = texelFetch(positions, ivec2(int(gl_FragCoord.x), 0), 0).xy;
  color = texelFetch(image, addr, 0);
}
"""


class SampleReadback:
    """Gather pixels into a short strip, outside the measured render."""

    def __init__(self, ctx, stack, size):
        def own(obj):
            stack.callback(obj.release)
            return obj

        self.ctx = ctx
        self.image = own(ctx.texture(size, 4))
        self.copy = own(ctx.framebuffer(self.image))
        self.positions = own(ctx.texture((CAPACITY, 1), 2, dtype="i4"))
        self.positions.filter = (ctx.NEAREST, ctx.NEAREST)
        self.strip = own(color_target(ctx, (CAPACITY, 1)))
        program = own(ctx.program(vertex_shader=VERTEX, fragment_shader=FRAGMENT))
        program["image"] = 0
        program["positions"] = 1
        self.vao = own(ctx.vertex_array(program, []))
        self.grid = None

    def read(self, target, grid):
        ctx = self.ctx
        if grid != self.grid:
            height = target.size[1]
            coords = np.array(
                [
                    (p.left + x, height - 1 - p.top - y)
                    for p, xs, ys in grid
                    for y in ys
                    for x in xs
                ],
                dtype=np.int32,
            )
            self.count = len(coords)
            if not 0 < self.count <= CAPACITY:
                raise ValueError("Unexpected verification sample count")
            self.positions.write(coords, viewport=(0, 0, self.count, 1))
            self.grid = grid
        ctx.scissor = None
        ctx.copy_framebuffer(self.copy, target)
        self.strip.use()
        ctx.viewport = 0, 0, self.count, 1
        ctx.disable(ctx.BLEND | ctx.DEPTH_TEST)
        self.image.use(0)
        self.positions.use(1)
        self.vao.render(vertices=3)
        pixels = self.strip.read(
            viewport=(0, 0, self.count, 1), components=4, alignment=1
        )
        if ctx.error != "GL_NO_ERROR":
            raise RuntimeError("OpenGL error during sample readback")
        return pixels

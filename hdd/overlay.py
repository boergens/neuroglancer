# SPDX-License-Identifier: Apache-2.0
"""Draw the optional coordinate readout using one pre-rendered glyph atlas."""

import math

from PIL import Image, ImageDraw, ImageFont

from .render import VERTEX

CAPTION = """#version 330
uniform sampler2D atlas;
uniform usampler2D caption;
uniform ivec2 origin;
uniform ivec2 cellSize;
uniform ivec2 textSize;
out vec4 color;
void main() {
  ivec2 point = ivec2(gl_FragCoord.xy);
  ivec2 p = ivec2(point.x - origin.x, origin.y - point.y) - ivec2(12, 8);
  color = vec4(0.038, 0.056, 0.067, 0.91);
  if (any(lessThan(p, ivec2(0))) || any(greaterThanEqual(p, textSize*cellSize))) return;
  ivec2 cell = p / cellSize;
  int ch = int(texelFetch(caption, cell, 0).r);
  ivec2 pixel = ivec2(ch % 16, ch / 16) * cellSize + p % cellSize;
  float alpha = texelFetch(atlas, pixel, 0).r;
  vec3 ink = cell.y == 0 ? vec3(0.54, 0.91, 0.86) : vec3(0.87, 0.9, 0.92);
  color = mix(color, vec4(ink, 1), alpha);
}
"""


class Overlay:
    def __init__(self, ctx, scale=1):
        self.ctx = ctx
        size = round(15 * scale)
        try:
            font = ImageFont.truetype("DejaVuSansMono.ttf", size=size)
        except OSError:
            font = ImageFont.load_default(size=size)
        glyphs = [chr(i) for i in range(32, 127)]
        w = max(round(font.getlength(c)) for c in glyphs)
        h = round(size * 1.5)
        self.cell = (w, h)
        image = Image.new("L", (16 * w, 8 * h))
        draw = ImageDraw.Draw(image)
        for c in glyphs:
            x = ord(c) % 16 * w + (w - font.getlength(c)) / 2
            y = ord(c) // 16 * h + round(size * 0.12)
            draw.text((x, y), c, font=font, fill=255)
        self.atlas = ctx.texture(image.size, 1, image.tobytes(), alignment=1)
        self.text = ctx.texture((160, 32), 1, dtype="u1")
        self.text.filter = ctx.NEAREST, ctx.NEAREST
        self.program = ctx.program(vertex_shader=VERTEX, fragment_shader=CAPTION)
        self.program["cellSize"].value = self.cell
        self.program["atlas"].value = 0
        self.program["caption"].value = 1
        self.vao = ctx.vertex_array(self.program, [])

    def readout(self, screen, camera, voxel_nm):
        x, y, z = map(math.floor, camera.position)
        spacing = voxel_nm * camera.zoom
        plane = "  ".join(p.upper() for p in camera.views)
        lines = [
            f"{plane}    X {x}   Y {y}   Z {z}    {spacing:.4g} nm/px",
            "J Jump   R Random   T Time   B Blind test   H Help   Esc Return",
        ]
        top = 14 if len(camera.views) < 3 else screen[1] // 2 + 14
        self.draw(screen, lines, 14, top)

    def draw(self, screen, lines, x, y):
        w, h = self.cell
        width, height = screen
        cols = min(160, max(1, (width - x - 24) // w), max(map(len, lines)))
        rows = min(32, max(1, (height - y - 16) // h), len(lines))
        data = "".join(line[:cols].ljust(cols) for line in lines[:rows]).encode(
            "ascii", "replace"
        )
        self.text.write(data, (0, 0, cols, rows), alignment=1)
        self.atlas.use(0)
        self.text.use(1)
        self.program["origin"].value = x, height - y - 1
        self.program["textSize"].value = cols, rows
        ctx = self.ctx
        ctx.viewport = x, height - y - rows * h - 16, cols * w + 24, rows * h + 16
        ctx.enable(ctx.BLEND)
        ctx.blend_func = ctx.SRC_ALPHA, ctx.ONE_MINUS_SRC_ALPHA
        self.vao.render(vertices=3)
        ctx.disable(ctx.BLEND)
        ctx.viewport = 0, 0, width, height

    def release(self):
        self.vao.release()
        self.atlas.release()
        self.text.release()
        self.program.release()

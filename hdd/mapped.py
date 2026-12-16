# SPDX-License-Identifier: Apache-2.0
"""Linux direct reads into persistent OpenGL texture buffers.

The same bytes are writable by the storage driver and sampled by the
fragment shader. The buffers are private to one section renderer. A frame
must complete before a slot is reused, and all AIO must drain before unmap.
"""

import ctypes as c
import sys

from .layout import ALIGNMENT
from .sections import panels

# GL_ARB_buffer_storage and GL_ARB_texture_buffer_object.
TEXTURE_BUFFER = 0x8C2A
TEXTURE0 = 0x84C0
R8UI = 0x8232
CLIENT_STORAGE = 0x0200
# READ allows verification and RAM replay. WRITE, PERSISTENT and COHERENT
# make host writes visible to subsequent GL commands without an unmap.
ACCESS = 0x0001 | 0x0002 | 0x0040 | 0x0080
POOL_BYTES = 128 << 20


def functions(ctx):
    if sys.platform != "linux" or (
        ctx.version_code < 440 and "GL_ARB_buffer_storage" not in ctx.extensions
    ):
        raise RuntimeError("Mapped reads need Linux and GL_ARB_buffer_storage")
    gl = c.CDLL("libGL.so.1")
    u, n, p = c.c_uint, c.c_ssize_t, c.c_void_p
    for name, result, *params in [
        ("glGenBuffers", None, c.c_int, c.POINTER(u)),
        ("glGenTextures", None, c.c_int, c.POINTER(u)),
        ("glDeleteBuffers", None, c.c_int, c.POINTER(u)),
        ("glDeleteTextures", None, c.c_int, c.POINTER(u)),
        ("glActiveTexture", None, u),
        ("glBindBuffer", None, u, u),
        ("glBindTexture", None, u, u),
        ("glTexBuffer", None, u, u, u),
        ("glBufferStorage", None, u, n, p, u),
        ("glMapBufferRange", p, u, n, n, u),
        ("glUnmapBuffer", c.c_ubyte, u),
    ]:
        function = getattr(gl, name)
        function.argtypes = params
        function.restype = result
    return gl


class Slot:
    def __init__(self, ctx, gl, size):
        self.gl = gl
        self.handle = c.c_uint()
        self.texture = c.c_uint()
        self.data = None
        try:
            gl.glGenBuffers(1, c.byref(self.handle))
            gl.glBindBuffer(TEXTURE_BUFFER, self.handle)
            # GL does not promise page alignment. Reserve enough slack to
            # align the direct read and include this offset in the shader.
            capacity = size + ALIGNMENT
            gl.glBufferStorage(TEXTURE_BUFFER, capacity, None, ACCESS | CLIENT_STORAGE)
            ptr = gl.glMapBufferRange(TEXTURE_BUFFER, 0, capacity, ACCESS)
            if not ptr or ctx.error != "GL_NO_ERROR":
                raise RuntimeError("Driver could not map a persistent GPU buffer")
            self.padding = -ptr % ALIGNMENT
            self.data = (c.c_ubyte * size).from_address(ptr + self.padding)
            gl.glGenTextures(1, c.byref(self.texture))
            self.use()
            gl.glTexBuffer(TEXTURE_BUFFER, R8UI, self.handle)
            if ctx.error != "GL_NO_ERROR":
                raise RuntimeError("Driver could not bind an R8UI texture buffer")
        except BaseException:
            self.release()
            raise
        finally:
            gl.glBindBuffer(TEXTURE_BUFFER, 0)

    def use(self):
        self.gl.glActiveTexture(TEXTURE0)
        self.gl.glBindTexture(TEXTURE_BUFFER, self.texture)

    def release(self):
        gl = self.gl
        if self.data is not None:
            self.data = None
            gl.glBindBuffer(TEXTURE_BUFFER, self.handle)
            gl.glUnmapBuffer(TEXTURE_BUFFER)
            gl.glBindBuffer(TEXTURE_BUFFER, 0)
        gl.glDeleteTextures(1, c.byref(self.texture))
        gl.glDeleteBuffers(1, c.byref(self.handle))


class MappedPool:
    """Allocate per visible region, independent of the number of spindles."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.gl = functions(ctx)
        self.slots = []
        self.key = None

    def prepare(self, index, views, screen, limit):
        # The previous frame may have been swapped without a finish. Never
        # allow an I/O completion to change bytes still being sampled.
        if self.slots:
            self.ctx.finish()
        if self.key == (views, screen):
            return
        self.release()
        bounds = [index.bounds(p.width, p.height) for p in panels(views, *screen)]
        size = max(b["max_bytes_per_read"] for b in bounds)
        count = min(
            limit,
            index.layout.disks,
            sum(b["max_blocks_per_panel"] for b in bounds),
            POOL_BYTES // (size + ALIGNMENT),
        )
        if size + ALIGNMENT <= self.ctx.info["GL_MAX_TEXTURE_BUFFER_SIZE"]:
            try:
                for _ in range(count):
                    self.slots.append(Slot(self.ctx, self.gl, size))
            except BaseException:
                self.release()
                raise
        self.key = (views, screen)

    def release(self):
        if self.slots:
            self.ctx.finish()
        while self.slots:
            self.slots.pop().release()
        self.key = None

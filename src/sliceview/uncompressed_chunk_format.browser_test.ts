/**
 * @license
 * Copyright 2016 Google Inc.
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { describe, expect, it } from "vitest";
import { ChunkState } from "#src/chunk_manager/base.js";
import { chunkFormatTest } from "#src/sliceview/chunk_format_testing.js";
import {
  ChunkFormat,
  UncompressedChunkFormatHandler,
} from "#src/sliceview/uncompressed_chunk_format.js";
import { makeVolumeChunkSpecification } from "#src/sliceview/volume/base.js";
import type { VolumeChunkSource } from "#src/sliceview/volume/frontend.js";
import type {
  TypedNumberArray,
  TypedNumberArrayConstructor,
} from "#src/util/array.js";
import { DataType } from "#src/util/data_type.js";
import { prod4 } from "#src/util/geom.js";
import { getRandomValues } from "#src/util/random.js";
import { initializeWebGL } from "#src/webgl/context.js";

function fillSequential(array: TypedNumberArray) {
  const length = array.length;
  for (let i = 0; i < length; ++i) {
    array[i] = i;
  }
}

describe("sliceview/uncompressed_chunk_format", () => {
  it.each([32, 128])(
    "compacts a shared section texture with a %i pixel limit",
    async (limit) => {
      const gl = initializeWebGL(document.createElement("canvas"));
      // Exercise both a 16 × 4 texture and a flattened 64 × 1 texture.
      gl.maxTextureSize = limit;
      const spec = makeVolumeChunkSpecification({
        rank: 3,
        chunkDataSize: Uint32Array.of(16, 1, 4),
        upperVoxelBound: Float32Array.of(66, 1, 4),
        dataType: DataType.UINT8,
      });
      const diskSpec = { ...spec, singleScale: true };
      const format = new UncompressedChunkFormatHandler(gl, diskSpec);
      const source = {
        spec: diskSpec,
        chunkFormatHandler: format,
        chunkFormat: format.chunkFormat,
      } as unknown as VolumeChunkSource;
      const fb = gl.createFramebuffer();
      const tiles = Array.from({ length: 5 }, (_, i) =>
        format.getChunk(source, {
          chunkGridPosition: Float32Array.of(i, 0, 0),
          chunkDataSize: i === 4 ? Uint32Array.of(2, 1, 4) : undefined,
          data: new Uint8Array(i === 4 ? 8 : 64).fill(i + 1),
        }),
      );
      const read = (i: number) => {
        const tile = tiles[i];
        expect(tile.state).toBe(ChunkState.GPU_MEMORY);
        gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
        gl.framebufferTexture2D(
          gl.FRAMEBUFFER,
          gl.COLOR_ATTACHMENT0,
          gl.TEXTURE_2D,
          tile.texture,
          0,
        );
        expect(gl.checkFramebufferStatus(gl.FRAMEBUFFER)).toBe(
          gl.FRAMEBUFFER_COMPLETE,
        );
        const data = new Uint32Array(4);
        const { textureShape, row } = tile.textureLayout!;
        gl.readPixels(
          textureShape[0] - 1,
          row + textureShape[1] - 1,
          1,
          1,
          gl.RGBA_INTEGER,
          gl.UNSIGNED_INT,
          data,
        );
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        expect(gl.getError()).toBe(gl.NO_ERROR);
        return data[0];
      };
      try {
        format.copyChunksToGPU(gl, tiles);
        const shared = tiles[0].texture;
        const group = format.chunkFormat.getSliceBatch!;
        expect(group(tiles[3]).key).toBe(group(tiles[0]).key);
        expect(group(tiles[4]).key).not.toBe(group(tiles[0]).key);
        expect(group(tiles[3]).row).toBe(
          3 * format.textureLayout.textureShape[1],
        );
        expect(tiles[3].texture).toBe(shared);
        expect(tiles[4].texture).not.toBe(shared);
        expect(tiles.map((_, i) => read(i))).toEqual([1, 2, 3, 4, 5]);
        tiles[0].freeGPUMemory(gl);
        tiles[2].freeGPUMemory(gl);
        await Promise.resolve();
        expect(tiles[1].textureLayout!.row).toBe(0);
        expect(group(tiles[1]).row).toBe(0);
        expect(group(tiles[3]).row).toBe(format.textureLayout.textureShape[1]);
        expect(tiles[3].textureLayout!.row).toBe(
          format.textureLayout.textureShape[1],
        );
        expect(read(1)).toBe(2);
        expect(read(3)).toBe(4);
        (tiles[3].data as Uint8Array).fill(23);
        tiles[3].updateFromCpuData(gl);
        expect(read(1)).toBe(2);
        expect(read(3)).toBe(23);
        format.copyChunksToGPU(gl, [tiles[0], tiles[2]]);
        expect(tiles[2].texture).not.toBe(shared);
        expect(tiles[0].texture).toBe(tiles[2].texture);
        tiles[3].freeGPUMemory(gl);
        tiles[1].freeGPUMemory(gl);
        await Promise.resolve();
        expect(gl.isTexture(shared)).toBe(false);
        expect(read(0)).toBe(1);
        expect(read(2)).toBe(3);
      } finally {
        for (const tile of tiles)
          if (tile.state === ChunkState.GPU_MEMORY) tile.freeGPUMemory(gl);
        gl.deleteFramebuffer(fb);
        format.dispose();
        gl.getExtension("WEBGL_lose_context")?.loseContext();
      }
    },
  );

  describe("data access", () => {
    for (const volumeSize of [
      Uint32Array.of(64, 64, 64, 1),
      Uint32Array.of(36, 36, 36, 1),
    ]) {
      const numElements = prod4(volumeSize);
      const data = new Float32Array(numElements);
      fillSequential(data);
      const dataType = DataType.FLOAT32;
      chunkFormatTest(
        dataType,
        volumeSize,
        (gl) => {
          const chunkFormat = ChunkFormat.get(gl, dataType, 3);
          const textureLayout = chunkFormat.getTextureLayout(gl, volumeSize);
          return [chunkFormat, textureLayout];
        },
        data,
        data,
      );
    }

    for (const volumeSize of [
      //
      Uint32Array.of(13, 17, 23, 1),
      Uint32Array.of(13, 17, 23, 2),
    ]) {
      const numElements = prod4(volumeSize);
      for (const [dataType, arrayConstructor] of <
        [DataType, TypedNumberArrayConstructor<ArrayBuffer>][]
      >[
        [DataType.UINT8, Uint8Array],
        [DataType.UINT16, Uint16Array],
        [DataType.UINT32, Uint32Array],
        [DataType.UINT64, BigUint64Array],
      ]) {
        const data = new arrayConstructor(numElements);
        getRandomValues(data);
        chunkFormatTest(
          dataType,
          volumeSize,
          (gl) => {
            const chunkFormat = ChunkFormat.get(gl, dataType, 3);
            const textureLayout = chunkFormat.getTextureLayout(gl, volumeSize);
            return [chunkFormat, textureLayout];
          },
          data,
          data,
        );
      }
    }
  });
});

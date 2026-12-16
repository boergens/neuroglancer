// SPDX-License-Identifier: Apache-2.0

import type { Size } from "../../src/sliceview/spindle_plan.js";

interface Volume {
  size: Size;
  format: string;
  voxelNm?: number;
  input?: "precomputed" | "zarr-array";
}

function dimensions(size: unknown, zyx = false): Size {
  if (
    !Array.isArray(size) ||
    size.length !== 3 ||
    !size.every((n) => Number.isInteger(n) && n > 0 && n <= 2 ** 24)
  )
    throw new Error("Expected three dimensions between 1 and 16,777,216.");
  const [x, y, z] = size;
  return zyx ? [z, y, x] : [x, y, z];
}

function spacing(n: unknown) {
  if (typeof n !== "number" || !Number.isFinite(n) || n <= 0)
    throw new Error("Invalid voxel spacing.");
  return n;
}

const dtype = "Choose a single-channel uint8 image.";
const numpy = "Expected a 3D uint8 NumPy array in ZYX order.";

// NPY starts with magic, version and a little-endian header length.
// Only accept the three fields written by np.save for a plain uint8 array.
// The header is a Python literal. Never execute it or read the voxel payload.
async function readNpy(file: File, prefix: DataView): Promise<Volume> {
  const version = prefix.getUint8(6);
  if (version < 1 || version > 3 || prefix.getUint8(7) !== 0)
    throw new Error("Unsupported NPY version.");
  const start = version === 1 ? 10 : 12;
  if (file.size < start) throw new Error("Incomplete NPY header.");
  const length =
    version === 1
      ? prefix.getUint16(8, true)
      : new DataView(await file.slice(8, 12).arrayBuffer()).getUint32(0, true);
  const end = start + length;
  if (length > 65536 || end > file.size)
    throw new Error("Invalid or oversized NPY header.");
  const header = (await file.slice(start, end).text()).trim();
  if (!header.startsWith("{") || !header.endsWith("}")) throw new Error(numpy);
  const fields = header
    .slice(1, -1)
    .replace(/\s/g, "")
    .replace(/,$/, "")
    .split(/,(?=['"])/);
  const shape = fields
    .map((item) => /^['"]shape['"]:\((\d+),(\d+),(\d+),?\)$/.exec(item))
    .find(Boolean);
  if (
    fields.length !== 3 ||
    !shape ||
    !fields.some((key) => /^['"]descr['"]:['"][|<>=]?u1['"]$/.test(key)) ||
    !fields.some((key) => /^['"]fortran_order['"]:(?:True|False)$/.test(key))
  )
    throw new Error(numpy);
  const size = dimensions(shape.slice(1).map(Number), true);
  if (
    file.size <
    Number(size.reduce((bytes, n) => bytes * BigInt(n), 1n) + BigInt(end))
  )
    throw new Error("This NPY file is shorter than its header indicates.");
  return { size, format: "NumPy · ZYX" };
}

export async function readVolumeHeader(file: File): Promise<Volume> {
  const prefix = new DataView(await file.slice(0, 10).arrayBuffer());
  if (
    prefix.byteLength >= 10 &&
    prefix.getUint32(0) === 0x934e554d &&
    prefix.getUint16(4) === 0x5059
  )
    return readNpy(file, prefix);
  if (file.size > 1024 * 1024)
    throw new Error("Choose a .npy file or JSON metadata up to 1 MiB.");
  let data;
  try {
    data = JSON.parse(await file.text());
  } catch {
    throw new Error("Expected a NumPy file or JSON metadata.");
  }
  if (data?.format === "neuroglancer-hdd-v1") {
    return {
      size: dimensions(data.layout?.size),
      voxelNm: spacing(data.layout.voxel_nm),
      format: "HDD pack · XYZ",
    };
  }
  if (Array.isArray(data?.scales)) {
    if (
      data.type !== "image" ||
      data.data_type !== "uint8" ||
      data.num_channels !== 1
    )
      throw new Error(dtype);
    const scale = data.scales[0];
    const nm = scale?.resolution;
    if (
      !Array.isArray(nm) ||
      nm.length !== 3 ||
      nm[0] !== nm[1] ||
      nm[0] !== nm[2]
    )
      throw new Error("Precomputed scale zero must have isotropic resolution.");
    return {
      size: dimensions(scale.size),
      voxelNm: spacing(nm[0]),
      format: "Precomputed · scale 0 · XYZ",
      input: "precomputed",
    };
  }
  if (data?.zarr_format === 2 || data?.zarr_format === 3) {
    const v2 = data.zarr_format === 2;
    if (!data.shape || (!v2 && data.node_type !== "array"))
      throw new Error("Choose the metadata for a Zarr array within the group.");
    if (
      v2
        ? typeof data.dtype !== "string" || !/^[|<>=]?u1$/.test(data.dtype)
        : data.data_type !== "uint8"
    )
      throw new Error(dtype);
    const names = data.dimension_names;
    if (
      names != null &&
      (!Array.isArray(names) ||
        names.length !== 3 ||
        !names.every(
          (name, i) => name === null || String(name).toLowerCase() === "zyx"[i],
        ))
    )
      throw new Error("Expected Zarr dimensions in ZYX order.");
    return {
      size: dimensions(data.shape, true),
      format: "Zarr " + data.zarr_format + " · ZYX",
      input: "zarr-array",
    };
  }
  throw new Error("Unrecognized volume metadata.");
}

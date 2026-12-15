# SPDX-License-Identifier: Apache-2.0
"""Create a 20 nm test image from the public Janelia FlyEM FIB-25 volume.

Data from Takemura et al., https://doi.org/10.1073/pnas.1509820112
https://www.janelia.org/project-team/flyem/data-and-software-release
Open Data Commons Attribution License, https://opendatacommons.org/licenses/by/1-0/
This example crops the 16 nm level and averages it onto a 20 nm grid.
"""

import argparse
from pathlib import Path

import numpy as np
import tensorstore as ts


def resample(source, axis):
    # Five input voxels span exactly four output voxels. Compute the
    # separable overlap-weighted mean without quantizing between axes.
    a = np.moveaxis(source, axis, -1)
    assert a.shape[-1] % 5 == 0
    n = a.shape[-1] // 5
    out = np.empty(a.shape[:-1] + (n * 4,), dtype=np.uint16)
    for j in range(4):
        first = a[..., j::5].astype(np.uint16)
        second = a[..., j + 1 :: 5].astype(np.uint16)
        out[..., j::4] = first * (4 - j) + second * (j + 1)
    return np.moveaxis(out, -1, axis)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    print(__doc__, flush=True)
    d = ts.open(
        {
            "driver": "neuroglancer_precomputed",
            "kvstore": {
                "driver": "http",
                "base_url": "https://storage.googleapis.com/neuroglancer-public-data/flyem_fib-25/image/",
            },
            "scale_index": 1,
        },
        open=True,
    ).result(timeout=45)
    image = d[1280:1920, 1344:1984, 1856:2176, 0].read().result(timeout=300).T
    if image.dtype != np.uint8 or not np.any(image):
        raise ValueError("Invalid FlyEM crop")
    for axis in range(3):
        image = resample(image, axis)
    with args.output.open("xb") as f:
        np.save(f, ((image + 62) // 125).astype(np.uint8))


if __name__ == "__main__":
    main()

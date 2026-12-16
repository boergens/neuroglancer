# SPDX-License-Identifier: Apache-2.0
"""Best-effort Linux storage topology. Never expose system paths to the page."""

import os
import stat
from pathlib import Path


def check_data_file(fd, span, seen, *, reservation=None):
    """Reject repeated, undersized or visibly sparse files before a load test."""
    info = os.fstat(fd)
    identity = info.st_dev, info.st_ino
    if not stat.S_ISREG(info.st_mode) or identity in seen:
        raise ValueError("Use distinct regular files")
    seen.add(identity)
    if info.st_size < span:
        raise ValueError(f"Need at least {span} bytes, found {info.st_size}")
    if reservation is not None:
        # Only private, newly allocated files can leave untested pages
        # unwritten. Check the identity and every planned window instead.
        reservation.check(fd, span)
    elif hasattr(os, "SEEK_HOLE"):
        try:
            hole = os.lseek(fd, 0, os.SEEK_HOLE)
        except OSError:
            # Some filesystems do not support SEEK_HOLE. Read counters still
            # have to confirm storage I/O for the hardware check to pass.
            hole = None
        if hole is not None and hole < span:
            raise ValueError("Use fully written files without holes in the tested span")
    return info


def _leaves(device, parents):
    """Return the underlying whole block devices of a partition, md or dm node."""
    node = device.resolve(strict=True)
    if (node / "partition").exists():
        node = node.parent
    if node in parents or len(parents) >= 32:
        raise ValueError("Cyclic or too-deep block device hierarchy")
    members = list((node / "slaves").iterdir())
    if not members:
        rotational = int((node / "queue/rotational").read_text().strip())
        if rotational not in (0, 1):
            raise ValueError("Unknown rotation flag")
        return {node: rotational}
    result = {}
    for path in members:
        result.update(_leaves(path, parents | {node}))
    return result


def topology(devices, sysfs=Path("/sys/dev/block")):
    """One st_dev per stripe. The OS may hide the physical hardware behind RAID."""
    by_device = {}
    known = {}
    shared = False
    multiple = False
    unknown = 0
    for device in devices:
        if device not in by_device:
            try:
                if not hasattr(os, "major"):
                    raise ValueError("No device number support")
                path = sysfs / f"{os.major(device)}:{os.minor(device)}"
                by_device[device] = _leaves(path, set())
            except (ValueError, OSError, RuntimeError):
                by_device[device] = {}
        leaves = by_device[device]
        if not leaves:
            unknown += 1
            continue
        multiple |= len(leaves) > 1
        shared |= not known.keys().isdisjoint(leaves)
        known.update(leaves)
    return {
        "rotating": sum(known.values()),
        "nonRotating": len(known) - sum(known.values()),
        "unknownStripes": unknown,
        "shared": shared or len(by_device) < len(devices),
        "multiDevice": multiple,
    }


def independent_rotating(info, count):
    return (
        not info["unknownStripes"]
        and not info["multiDevice"]
        and not info["shared"]
        and info["nonRotating"] == 0
        and info["rotating"] == count
    )


def io_bytes():
    """Linux storage-layer bytes, distinct from bytes returned to userspace."""
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            if line.startswith("read_bytes:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None

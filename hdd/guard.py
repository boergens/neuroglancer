# SPDX-License-Identifier: Apache-2.0
"""Keep reads at a fragmented file boundary inside a single filesystem run.

Side files contain exact copies of windows around discontinuities. All primary
files remain immutable. The lookup uses file offsets, never raw device access.
"""

import hashlib
import json
import os
import re
import secrets
from bisect import bisect_right
from contextlib import ExitStack

from .layout import ALIGNMENT, MAX_BAND_READ, align
from .pack import (
    check_file,
    check_space,
    load_manifest,
    reserve,
    save_manifest,
    sync_directory,
    writer_lock,
)
from .placement import locate

CATALOG = "guards.json"
VERSION = "neuroglancer-hdd-guards-v1"


def validate_length(n):
    if type(n) is not int or n % ALIGNMENT or not ALIGNMENT <= n <= MAX_BAND_READ:
        raise ValueError("Use an aligned --read-bytes from 4096 through 67108864")
    return n


def windows(mapping, limit):
    """Cover every aligned read up to limit that can cross each boundary."""
    reach = validate_length(limit) - ALIGNMENT
    if not reach:
        return
    for edge in mapping.breaks:
        if edge > ALIGNMENT:  # Never read the file header with image data.
            yield max(ALIGNMENT, edge - reach), min(mapping.length, edge + reach)


def file_path(pack, catalog):
    return pack.with_name(pack.name + "." + catalog["tag"] + ".guard")


def header(catalog, number):
    fields = {k: catalog[k] for k in ("version", "id", "tag", "read_bytes")}
    fields.update(number=number, windows=catalog["files"][number])
    key = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    return f"{VERSION} {key}\n".encode().ljust(ALIGNMENT, b"\0")


def load_catalog(folder, manifest):
    path = folder / CATALOG
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    if (
        not isinstance(data, dict)
        or data.get("version") != VERSION
        or data.get("id") != manifest["id"]
        or not isinstance(data.get("tag"), str)
        or not re.fullmatch("[0-9a-f]{16}", data["tag"])
        or not isinstance(data.get("files"), list)
        or len(data["files"])
        != len(manifest["files"]) + len(manifest.get("mirrors", []))
    ):
        raise ValueError("Invalid guard catalog for this pack")
    validate_length(data.get("read_bytes"))
    return data


def checked_windows(ranges, size):
    if not isinstance(ranges, list):
        raise ValueError("Expected guard ranges")
    previous = end = 0
    for item in ranges:
        if (
            not isinstance(item, list)
            or len(item) != 3
            or any(type(n) is not int or n % ALIGNMENT for n in item)
        ):
            raise ValueError("Invalid guard range")
        start, stop, dest = item
        if not (
            ALIGNMENT <= start < stop <= size
            and previous <= start
            and dest >= max(ALIGNMENT, end)
        ):
            raise ValueError("Guard range outside the pack")
        previous = start
        end = dest + stop - start
    return end


class Coverage:
    """File placement at open time. Ignore redundant copies after file moves
    unless they still turn a discontiguous read into a contiguous one.
    """

    def __init__(
        self,
        file,
        length,
        path,
        catalog,
        number,
        stack,
        *,
        direct=False,
        reservation=None,
    ):
        self.reservation = reservation
        self.mapping = locate(
            file.fileno(), length, header=ALIGNMENT, reserved=reservation is not None
        )
        self.ranges = []
        self.starts = []
        self.guard_bytes = 0
        self.extra = None
        self.fd = None
        self.limit = 0
        self.redirected = self.split = 0
        if catalog is None:
            return
        self.limit = catalog["read_bytes"]
        ranges = catalog["files"][number]
        self.guard_bytes = checked_windows(ranges, length)
        if not self.guard_bytes:
            return
        guard = file_path(path, catalog)
        with guard.open("rb") as f:
            info = os.fstat(f.fileno())
            if (
                f.read(ALIGNMENT) != header(catalog, number)
                or info.st_size != self.guard_bytes
                or info.st_dev != os.fstat(file.fileno()).st_dev
            ):
                raise ValueError(f"Incorrect guard file at {guard}")
            self.extra = locate(
                f.fileno(), self.guard_bytes, reserved=True, header=ALIGNMENT
            )
        if self.mapping is not None and self.extra is not None:
            self.fd = os.open(guard, os.O_RDONLY | (os.O_DIRECT if direct else 0))
            stack.callback(os.close, self.fd)
            self.ranges = ranges
            self.starts = [r[0] for r in ranges]

    def lookup(self, start, stop):
        i = bisect_right(self.starts, start) - 1
        if i < 0:
            return None
        lo, hi, where = self.ranges[i]
        at = where + start - lo
        if stop <= hi and not self.extra.crosses(at, stop - start):
            return at
        return None

    def route(self, fd, offset, count):
        if self.reservation is not None:
            self.reservation.require(offset, count)
        if self.mapping and self.mapping.crosses(offset, count):
            at = self.lookup(offset, offset + count)
            if at is not None:
                self.redirected += 1
                return self.fd, at
            self.split += 1
        return fd, offset

    def report(self, limit):
        m = self.mapping
        span = m.span if m else None
        if m and self.extra:
            span = max(m.high, self.extra.high) - min(m.low, self.extra.low)
        if self.guard_bytes and self.extra is None:
            span = None
        missing = None
        needed = None
        if m:
            missing = needed = 0
            for a, b in windows(m, limit):
                if self.lookup(a, b) is None:
                    missing += 1
                    needed += b - a
            if needed:
                needed += ALIGNMENT
        return dict(
            span_bytes=span,
            breaks=sum(x > ALIGNMENT for x in m.breaks) if m else None,
            uncovered=missing,
            copy_bytes=needed,
            guard_bytes=self.guard_bytes,
        )


def aggregate(coverage, limit):
    rows = [c.report(limit) for c in coverage]
    return dict(
        files=len(rows),
        unknown=sum(r["span_bytes"] is None for r in rows),
        fragmented=sum(bool(r["breaks"]) for r in rows),
        breaks=sum(r["breaks"] or 0 for r in rows),
        uncovered=sum(r["uncovered"] or 0 for r in rows),
        maxSpanBytes=max((r["span_bytes"] or 0 for r in rows), default=0),
        readBytes=limit,
        guardBytes=sum(r["guard_bytes"] for r in rows),
        additionalCopyBytes=sum(r["copy_bytes"] or 0 for r in rows),
    )


def default_read(index):
    n = len(index.layout.views)
    return index.bounds(1920 if n == 1 else 960, 540 if n == 3 else 1080)[
        "max_bytes_per_read"
    ]


def inspect(folder, limit=None, *, verify=False):
    manifest, index = load_manifest(folder)
    catalog = load_catalog(folder, manifest)
    if limit is None:
        limit = catalog["read_bytes"] if catalog else default_read(index)
    validate_length(limit)
    coverage = []
    files = manifest["files"] + manifest.get("mirrors", [])
    verified = 0
    with ExitStack() as stack:
        for number, name in enumerate(files):
            disk = number % index.layout.disks
            path = folder / name
            with path.open("rb") as f:
                check_file(f, manifest, index, disk)
                coverage.append(
                    Coverage(f, index.lengths[disk], path, catalog, number, stack)
                )
                if verify and coverage[-1].guard_bytes:
                    with file_path(path, catalog).open("rb") as guard:
                        for start, stop, dest in catalog["files"][number]:
                            f.seek(start)
                            guard.seek(dest)
                            for pos in range(start, stop, 4 << 20):
                                count = min(4 << 20, stop - pos)
                                data = f.read(count)
                                if len(data) != count or guard.read(count) != data:
                                    raise ValueError(
                                        f"Incorrect guard bytes in file {number} at {pos}"
                                    )
                                verified += count
        return dict(
            measurement="Filesystem extents only. Device geometry, hidden remapping and seek time are unknown.",
            size=index.layout.size,
            verified_bytes=verified,
            placement=aggregate(coverage, limit),
            stripes=[
                dict(
                    logical_bytes=index.lengths[i % index.layout.disks],
                    **c.report(limit),
                )
                for i, c in enumerate(coverage)
            ],
        )


def arrange(mapping, spans):
    """Allocate each complete window inside one physically consecutive run."""
    position = ALIGNMENT
    boundaries = iter((*mapping.breaks, mapping.length))
    boundary = next(boundaries)
    result = []
    for start, stop in spans:
        while position + stop - start > boundary:
            position = boundary
            boundary = next(boundaries, None)
            if boundary is None:
                return None
        result.append([start, stop, position])
        position += stop - start
    return result


def write_file(source, target, spans, catalog, number, slack):
    required = ALIGNMENT + sum(b - a for a, b in spans)
    for size in (required, align(required + int(required * slack / 100))):
        reserve(target, size)
        mapping = locate(target.fileno(), size, reserved=True)
        if mapping is None:
            raise ValueError("Cannot inspect guard-file allocation on this filesystem")
        slots = arrange(mapping, spans)
        if slots:
            break
    else:
        raise ValueError(
            "Insufficient contiguous space. Check free space and --slack-percent"
        )
    catalog["files"][number] = slots
    target.seek(0)
    if target.write(header(catalog, number)) != ALIGNMENT:
        raise OSError("Short guard header write")
    for start, stop, dest in slots:
        source.seek(start)
        target.seek(dest)
        for pos in range(start, stop, 4 << 20):
            count = min(4 << 20, stop - pos)
            data = source.read(count)
            if len(data) != count or target.write(data) != count:
                raise OSError("Short read or write copying guard data")
    end = target.tell()
    target.truncate(end)
    os.fsync(target.fileno())
    final = locate(target.fileno(), end, reserved=True)
    if not final or any(final.crosses(dest, b - a) for a, b, dest in slots):
        raise OSError("Guard allocation changed during writing")


def protect(folder, limit, *, slack=25):
    """Create independent side files and atomically publish their lookup table."""
    validate_length(limit)
    if not 0 <= slack <= 1000:
        raise ValueError("Use a slack percentage from 0 to 1000")
    if not folder.is_dir():
        raise FileNotFoundError(folder)
    with writer_lock(folder):
        output = folder / CATALOG
        if output.exists():
            raise FileExistsError("This pack already has a guard catalog")
        manifest, index = load_manifest(folder)
        paths = [folder / f for f in manifest["files"] + manifest.get("mirrors", [])]
        catalog = dict(
            version=VERSION,
            id=manifest["id"],
            tag=secrets.token_hex(8),
            read_bytes=limit,
            files=[[] for _ in paths],
        )
        plans = []
        for number, path in enumerate(paths):
            disk = number % index.layout.disks
            with path.open("rb") as f:
                check_file(f, manifest, index, disk)
                mapping = locate(f.fileno(), index.lengths[disk])
                if mapping is None:
                    raise ValueError(
                        f"File {number} needs an accessible, fully mapped Linux filesystem"
                    )
                plans.append(list(windows(mapping, limit)))
        if not any(plans):
            return
        check_space(
            paths,
            [
                ALIGNMENT + sum(b - a for a, b in spans) if spans else 0
                for spans in plans
            ],
        )
        created = []
        try:
            for number, (path, spans) in enumerate(zip(paths, plans)):
                if not spans:
                    continue
                dest = file_path(path, catalog)
                with path.open("rb") as source, dest.open("x+b", buffering=0) as target:
                    created.append(dest)
                    write_file(source, target, spans, catalog, number, slack)
                sync_directory(path.parent)
            save_manifest(output, catalog)
        except BaseException:
            # A directory fsync can fail after the catalog is already visible.
            if not output.exists():
                for path in created:
                    path.unlink(missing_ok=True)
            raise

# SPDX-License-Identifier: Apache-2.0
"""Build a portable zip after running npm ci and npm run build in the checkout."""

import argparse
import json
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "neuroglancer-hdd/"


def standalone(name):
    """Inline resources so either utility can run completely offline."""
    source = ROOT / "hdd" / name
    script = subprocess.check_output(
        [
            "node",
            "-e",
            'require("esbuild").buildSync({entryPoints:[process.argv[1]],'
            'bundle:true,target:"es2022",minify:true,legalComments:"none"});',
            f"hdd/{name}/app.ts",
        ],
        cwd=ROOT,
    ).decode()
    html = (source / "index.html").read_text()
    html = html.replace(
        '<link rel="stylesheet" href="style.css" />',
        "<style>" + (source / "style.css").read_text() + "</style>",
    ).replace(
        '<script type="module" src="./app.ts"></script>',
        "<script>" + script + "</script>",
    )
    if 'src="./app.ts"' in html or 'href="style.css"' in html:
        raise ValueError(f"Failed to inline the {name} resources")
    return html


def bundle(output):
    client = ROOT / "dist" / "client"
    if not (client / "index.html").is_file():
        raise FileNotFoundError("Build the viewer first with npm run build.")
    files = [
        ROOT / "LICENSE",
        ROOT / "src/sliceview/spindle_plan.ts",
        ROOT / "src/sliceview/spindle_probe.ts",
    ]
    for folder in (ROOT / "hdd", ROOT / "tests/hdd"):
        files.extend(
            p
            for p in folder.iterdir()
            if p.suffix in {".py", ".md", ".mjs", ".txt", ".png"}
            and p.name not in {"bundle.py", "START.md"}
        )
    files.extend(
        p
        for p in client.rglob("*")
        if p.suffix
        in {".html", ".js", ".css", ".wasm", ".map", ".ico", ".svg", ".woff2"}
    )
    lock = json.loads((ROOT / "package-lock.json").read_text())
    playback = lock["packages"]["node_modules/playwright"]["version"]
    package = dict(
        private=True, type="module", devDependencies={"playwright": playback}
    )
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    page = standalone("calculator")
    latency = standalone("latency")
    with ZipFile(output, "x") as archive:

        def add(name, data):
            info = ZipInfo(PREFIX + name)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=7)

        add("START.md", (ROOT / "hdd/START.md").read_bytes())
        add("spindles.html", page)
        add("latency.html", latency)
        add("REVISION", revision + "\n")
        add("package.json", json.dumps(package, indent=2) + "\n")
        for path in sorted(files):
            add(path.relative_to(ROOT).as_posix(), path.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    utilities = parser.add_mutually_exclusive_group()
    utilities.add_argument(
        "--calculator-only",
        action="store_true",
        help="Create a standalone HTML drive calculator",
    )
    utilities.add_argument(
        "--latency-only",
        action="store_true",
        help="Create a standalone HTML viewer for benchmark JSON files",
    )
    args = parser.parse_args()
    if args.calculator_only or args.latency_only:
        page = standalone("calculator" if args.calculator_only else "latency")
        with args.output.open("x", encoding="utf-8") as f:
            f.write(page)
    else:
        bundle(args.output)

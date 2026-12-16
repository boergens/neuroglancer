# Fast local sections in Neuroglancer

This fork is for jumping to unrelated places and magnifications in a single-channel, isotropic 8-bit volume. The default voxel size is 20 nm. It keeps a small address table and the ordinary Neuroglancer tile cache in memory. A jump to uncached data can start with all the required disks seeking in parallel.

**30 ms is a design target.** The toolbar predicts the drive count from the dataset, visible panels and editable hardware assumptions. The timing test measures the running viewer separately. Neither includes a measurement of photons reaching a physical screen. The timing results below use simulated HDD delays on real reads. Test your drives before committing to an array.

[Try it](#try-it) · [Drive counts](#how-many-spindles) · [1, 8 and 125 TB examples](array-examples.md) · [Test one disk](#screen-a-drive-before-packing) · [Pack a volume](#pack-your-own-data) · [Test the array](#check-an-actual-array-in-one-run) · [Timing results](#testing-narrower-columns)

![The HDD dialog on an image of the fly medulla, showing a six-spindle estimate and warning about shared storage](spindle-estimate.png)

Image from [Janelia FlyEM FIB-25](https://www.janelia.org/project-team/flyem/data-and-software-release), [Takemura et al.](https://doi.org/10.1073/pnas.1509820112), [ODC-By 1.0](https://opendatacommons.org/licenses/by/1-0/). The [example script](../tests/hdd/flyem.py) crops the 16 nm scale and averages it onto a 20 nm grid. The screenshot shows three orthogonal sections from this small crop.

## Try it

Run from the repository root. To make a portable zip after the build, run `python3 hdd/bundle.py build/neuroglancer-hdd.zip`. A recipient can start with `START.md` and skip the Node build. Use Node 24 to build, Python 3.11+ for packing and serving, and a current WebGL 2 browser. Use a hardware-accelerated GPU. The examples use a POSIX shell.

```sh
git clone --branch instant-access https://github.com/boergens/neuroglancer.git
cd neuroglancer
npm ci
npm run build
python3 -m venv build/hdd-env
. build/hdd-env/bin/activate
python -m pip install -r hdd/requirements-native.txt
python -m hdd demo build/demo --grid 1x3 --block fullx384 --tile 128
python -m hdd serve build/demo --native
```

Open the printed `http://127.0.0.1:…/` URL on the same computer. The generated volume takes about 1 GB. The viewer opens at its center. Change position using the X, Y and Z fields, zoom with the wheel, or switch panels. Click **HDD** to see the current estimate. A single-drive demo tests the format and viewer. Parallel seeks need physically independent disks.

For browser-only use, install `hdd/requirements.txt` and omit `--native`. To enable **Open fullscreen** use `--native`, or `--native window` for a resizable window. This requires a local desktop, GLFW and OpenGL 3.3. The server opens the same pack on the computer running Python. Enter the window once, then jump repeatedly. First launch includes opening files and compiling shaders.

For a single local pack, click **Jump** in the browser toolbar or press **J**. Paste `120 200 55 1.25` or `[120, 200, 55, 1.25]` and press **Enter** to change XYZ and zoom together. Omit the last number to keep the current zoom. Press **Alt+J** for a random position and magnification. These controls use the pack's original XYZ coordinates.

### Fast fullscreen controls

The local OpenGL renderer sends each completed block directly to the GPU, skipping browser message handling. It starts disk requests before GPU setup and swaps a completed frame as a unit. A pan or zoom can reuse ranges from the last view. The standard upload path retains up to 32 blocks. Directly mapped buffers can retain more small reads within a fixed byte budget. Use this mode for grayscale sections in the pack's original coordinate frame. The browser retains annotations, custom shaders, transformations and other layers. **Esc** returns your position and zoom to the browser, preserving its layout.

| Input                                        | Action                                                                                                                      |
| -------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| **J**, type `120 200 55 1.25`, **Enter**     | Jump to X, Y, Z with optional zoom in voxels per screen pixel. Integers select voxel centers. Decimals are exact positions. |
| **Ctrl+C**, **Ctrl+V** (or **Cmd** on macOS) | Copy the current XYZ and zoom or jump directly to pasted coordinates. In the **J** prompt, paste to edit before submitting. |
| Right click                                  | Center every section on the clicked voxel. Clicks outside the image leave the camera unchanged.                             |
| **R** or **Alt+J**                           | Random position at the current zoom or with a random zoom. **Shift+R** also changes zoom.                                   |
| Drag, arrows                                 | Pan the section                                                                                                             |
| Wheel, **+** or **−**                        | Zoom around the pointer or the view center                                                                                  |
| **Shift+wheel**, **[** or **]**              | Step along the normal to the section under the pointer                                                                      |
| **1**, **2**, **3**, **4**                   | XY, XZ, YZ or all packed views                                                                                              |
| **0** or **Home**                            | One voxel per pixel or center the volume                                                                                    |
| **T** or **Shift+T**                         | Time 48 jumps with mixed zooms or peak block counts and report to the HDD dialog                                            |
| **Ctrl+T** (or **Cmd+T** on macOS)           | Time 48 jumps on both sides of every scale change, maximizing the number of reads at each zoom.                             |
| **L**                                        | Start or stop timing your own jumps. Two squares in the right corners change with each completed jump.                      |
| **B**                                        | Compare storage with RAM in a blind test of 20 pairs of visible jumps at your current zoom.                                 |
| **Tab**, **H**, **Esc**                      | Toggle readout, toggle help, close the current prompt or return to the browser                                              |

For the microscopy example, install `tensorstore` in the same environment, run `python tests/hdd/flyem.py build/flyem.npy` with internet access, then `python -m hdd pack build/flyem.npy build/flyem --grid 1x3 --block fullx370 --tile 74` and `python -m hdd serve build/flyem --native`. Serving and navigating a pack work offline. The screenshot uses this nine-file layout, which also covers much wider planes. The cropped volume needs only six independent drives for the illustrated settings.

The local window and the browser’s default packed sections sample the selected scale at pixel centers. On a scale change all three orthogonal panels use the same zoom threshold. The browser uses the same pixel positions when you point at the raw grayscale layer. If an extremely thin section projects between two pixels, the renderer keeps a one-pixel sample at the camera along that axis. This prevents the entire image disappearing when zooming far out. Use a closer zoom to judge thickness.

### Keep overview levels in RAM

With spare RAM, run `python -m hdd serve PACK --overview-mib 4096`. At startup the server preloads complete scales, starting with the coarsest. It stops before the next level would take the total above 4 GiB. Every position and orientation at those levels can use the exact packed bytes without a seek. The cache is off by default and always leaves level 0 on disk.

Add `--native` to open the local OpenGL window from the browser. On Linux the server keeps the data in a single [anonymous memory file](https://man7.org/linux/man-pages/man2/memfd_create.2.html). The local window maps this same data read-only each time it opens. The server retains the cache when you close the window. If the system cannot share this memory, `--native` preloads in the local window only. The terminal and **HDD** indicate which viewers have access.

The memory budget covers the packed bytes for all orientations, including alignment padding. It excludes the normal browser tile cache, GPU buffers, viewer and OS memory. Leave enough free RAM to avoid paging. A mirrored pack needs one copy in memory. Preloading retries on the mirror if the primary read fails.

**Time 48 jumps** separates jumps requiring disk reads from cached jumps and reports when the server supplied preloaded tiles. Browser benchmark JSON includes `overviewTiles` for each jump and a `cachedOverview` summary of jumps served from the overview without disk reads. A hit in the browser's own cache can avoid asking the server at all. The drive estimate uses read-backed jumps. Native **T**, **Shift+T** and **Ctrl+T** always exercise storage. Use **L** to time normal interactive jumps including the overview.

For example, in the 10,000³ three-view layout with 384-high bands and 128-wide tiles, 4 GiB permits 845 MB of whole levels starting at 320 nm. A budget of 8 GiB permits 6.74 GB starting at 160 nm. The starting level depends on volume size, tile shape and number of orientations.

## Size the array

The portable zip includes **spindles.html**. Open it in a browser to size an array before importing a dataset. To build just this file from the repository, run `npm ci` then `python3 hdd/bundle.py --calculator-only spindles.html`. It uses the same planner as Neuroglancer, works offline and needs no local server. Click a drive count to see the matching packer command. Test the controls with `node tests/hdd/calculator.mjs spindles.html` after installing Playwright Chromium.

Enter XYZ dimensions or click **Read dimensions from file**. The calculator reads the header of a [NumPy array](https://numpy.org/doc/stable/reference/generated/numpy.lib.format.html) or a local JSON file up to 1 MiB. For Precomputed, choose `info` for scale zero. For a pack, choose `manifest.json` to plan a new layout from the original image size and spacing. For Zarr, choose an array's [`.zarray`](https://zarr-specs.readthedocs.io/en/latest/v2/v2.0.html) or [`zarr.json`](https://zarr-specs.readthedocs.io/en/latest/v3/core/index.html). NumPy and Zarr arrays are interpreted in ZYX order. Set their isotropic spacing manually. Dimensions in voxels determine storage and latency. The spacing sets physical units and the packer command. Importing preserves the chosen views and disk settings. The calculator never uploads a volume or puts the selected filename in a shell command.

For a measured budget, expand **Use measured viewer time** in the calculator and choose **Read jump timings**. Open a GPU benchmark JSON file with individual results from this fork, up to 64 MiB. **Use max** takes the slowest viewer overhead in the sample. **Use p95** uses its 95th percentile. Both subtract the busiest drive's service duration per jump and round up to a tenth of a millisecond. The calculator skips cached jumps and requires ten or more jumps with reads, a complete trial and no reported read errors or partial frames.

These two buttons change only the viewer time. You can measure a small test pack and plan a different dataset. Match the hardware, display, renderer, visible panels and typical read sizes as closely as possible. Repeat the test on the actual pack. Changing the layout changes rendering and dispatch costs. Queueing and scheduling delays can recur regardless of drive count.

Click **HDD** on a visible 3D uint8 image, including an ordinary Precomputed source. For unpacked images the result assumes conversion to this format. The count changes with panel dimensions, resolution target, view axes and volume size. Plan for the largest layout you will use. Three sections in the four-panel layout use roughly half the window width and height each.

Use **Measure browser Hz** to replace the 240 Hz assumption with the median browser frame rate over 32 refresh intervals. A compositor or power-saving mode can limit this rate. For fullscreen OpenGL, enter the physical display mode manually.

The planner defaults to **two display intervals**, one for the wait until the next refresh and one for the scan to reach the bottom of the screen. To count only the first, uncheck **Add one interval for scanout** or pass `--refresh-only` to the Node planner. The terminal benchmarks continue to require `--refresh-hz` and `--include-scanout` to add both intervals to measured times. At 240 Hz the combined allowance is 8.33 ms. [NVIDIA's latency overview](https://www.nvidia.com/en-us/geforce/news/reflex-low-latency-platform/) explains the wait for synchronization and line-by-line scanout. The two-interval allowance is a planning assumption. Both estimates exclude input delivery, any additional frames in a queue and pixel response. Measure the total with the [live markers](#time-live-jumps-on-a-real-screen) before deciding that a jump is fast enough.

Expand **Compare block sizes for a display** to size a fullscreen layout. Choose **Use this screen** or type the display dimensions in physical pixels. **Find fewest drives** compares 4,690 layouts (4,370 bands and 320 rectangular blocks, including squares). It starts with the least expensive layout by drive count that meets the budget, then lists configurations that reduce modeled time. Select a row for the exact packer options. A row labeled **over** misses the time budget even after parallelizing the reads. Change the viewer budget or drive assumptions to match your equipment.

**Limit reads per jump** separates the number of disks needed for capacity from the amount of work on one jump. Peak reads count every panel and both copies if mirrored. Use the field above **Find fewest drives**, under **Disk and controller settings** in the calculator, or pass `--optimize --read-limit 15`. Leave the field blank to search all layouts. This filters repacking options. The open pack and its image quality stay the same. Fewer requests can help when CPU or controller overhead is the bottleneck. Each individual read may take longer.

When importing a viewer benchmark, the calculator can apply its largest observed batch as an optional limit, counting two requests per mirrored read. Only trials recording the copy count and measuring one jump at a time offer this button. Confirm that the test exercised the largest views and resolution transitions you expect.

**Available drives** counts physical bays, including all panels and both copies when mirrored. Leave it blank to size the array. Enter a limit to search for the fastest layout that fits. In the viewer, click **Find fastest layout** after setting the limit. This mode also shows the fastest estimate if the array is too slow. With few drives, the same drive may have to seek several times for one jump. If no layout can even store the data, clear the limit to see how many drives are needed. You can use both limits together.

The command line and toolbar share the [same planner](../src/sliceview/spindle_plan.ts). No volume or installed packages are needed for these commands.

```sh
node hdd/plan.mjs --size 10000x10000x10000 --views xy --panel 1920x1080
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540
node hdd/plan.mjs --size 10000x10000x10000 --views xy --panel 1920x1080 --optimize
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 --optimize
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 --optimize --refresh-only
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 --block fullx384 --tile 128
node hdd/plan.mjs --size 10000x10000x10000 --views xy --profile 7200 --json
node hdd/plan.mjs --size 50000x50000x50000 --views xy,xz,yz --panel 960x540 --optimize --read-limit 15
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 --optimize --software-ms 12 --near-seek-ms 0.6 --drive-limit 16
node hdd/plan.mjs --help
```

### How many spindles?

Three counts help size a machine. **Storage** gives a lower bound assuming perfectly balanced files and an equal drive grid per orientation, including headers, alignment and any mirrors. **Active drives** counts the most drives that might seek on a jump. **Recommended spindles** includes capacity, the fullest file and the timing constraint together. For the 1 TB three-panel example below, storage requires at least six 0.9 TB drives, two per view. A nine-drive layout leaves more heads available for simultaneous reads.

**For a 1 TB cube and a 1920 × 1080 display, start testing seven drives for XY or nine for three simultaneous sections.** These are independent drives, one file per drive, with no parity or mirroring. This example assumes 15,000 RPM, 7 ms full seek, 210 MB/s, 0.9 TB usable per drive, an 8 GB/s controller, 7 ms for the viewer and two 240 Hz display intervals. The following table uses standard 128-pixel columns. The wider search can reduce the size of each read. A 30 ms estimate is a screening criterion. Measure the slowest jumps on the intended hardware.

| Layout          | Drives | Options                                  | Maximum read |  Modeled |   Margin |
| --------------- | -----: | ---------------------------------------- | -----------: | -------: | -------: |
| One 1920 × 1080 |      4 | `--grid 1x4 --block fullx512 --tile 128` |     1.446 MB | 33.22 ms | −3.22 ms |
| One 1920 × 1080 |  **7** | `--grid 1x7 --block fullx256 --tile 128` |     0.725 MB | 29.79 ms |  0.21 ms |
| Three 960 × 540 |      6 | `--grid 1x2 --block fullx768 --tile 128` |     1.184 MB | 31.97 ms | −1.97 ms |
| Three 960 × 540 |  **9** | `--grid 1x3 --block fullx384 --tile 128` |     0.594 MB | 29.16 ms |  0.84 ms |
| Three 960 × 540 |     12 | `--grid 1x4 --block fullx256 --tile 128` |     0.397 MB | 28.23 ms |  1.77 ms |

The extended search can use narrower tiles and more band heights. The following are the smallest arrays found with the same hardware and either one or two 240 Hz intervals. Reserving two intervals leaves only 14.67 ms for all disk reads including transfer.

| Layout          | Intervals | Drives | Options                                 | Maximum read |  Modeled |  Margin |
| --------------- | --------: | -----: | --------------------------------------- | -----------: | -------: | ------: |
| One 1920 × 1080 |         1 |      4 | `--grid 1x4 --block fullx492 --tile 82` |     1.339 MB | 28.54 ms | 1.46 ms |
| Three 960 × 540 |         1 |      6 | `--grid 1x2 --block fullx738 --tile 82` |     1.036 MB | 27.10 ms | 2.90 ms |
| One 1920 × 1080 |         2 |      7 | `--grid 1x7 --block fullx246 --tile 82` |     0.672 MB | 29.53 ms | 0.47 ms |
| Three 960 × 540 |         2 |      9 | `--grid 1x3 --block fullx370 --tile 74` |     0.528 MB | 28.85 ms | 1.15 ms |

**Small changes in seek time can change the count.** With the same 1 TB cube, two display intervals and all other settings fixed, the extended search gives the following counts. A millisecond of extra viewer or input delay has the same effect here as a millisecond of extra seek time because every active drive serves just one read. Reserve that time by raising the viewer budget or lowering the target. There is no allowance for exceptional delays such as retries.

| Full seek       | 6 ms | 7 ms | 7.5 ms | 8 ms | 8.5 ms | 9 ms | 9.5 ms |
| --------------- | ---: | ---: | -----: | ---: | -----: | ---: | -----: |
| One 1920 × 1080 |    6 |    7 |      8 |    9 |     10 |   13 |     19 |
| Three 960 × 540 |    9 |    9 |      9 |    9 |     12 |   12 |     18 |

For example, at a 9 ms seek the XY estimate is **29.991 ms** even with 13 drives. That margin is too small to rely on. A faster display can be more useful than adding spindles when every drive already handles one read. Measure the cost of the renderer on your own GPU.

The following are minima within the search at 30 ms. The counts include space for all scales. Capacities use decimal TB. Keeping the source, a backup or an additional mirror requires more storage.

| Cube at 20 nm             |    Raw | XY 1920 × 1080 | XY, XZ, YZ at 960 × 540 each | Packed for three views |
| ------------------------- | -----: | -------------: | ---------------------------: | ---------------------: |
| 10,000³ (200 µm per side) |   1 TB |              7 |                            9 |                3.43 TB |
| 20,000³ (400 µm per side) |   8 TB |             11 |                           33 |               27.48 TB |
| 50,000³ (1 mm per side)   | 125 TB |            159 |                          477 |              429.00 TB |

For the same 1 TB image, display resolution and refresh rate can change the minimum substantially. Each entry below gives **one full-screen XY view / three quarter-screen sections**. The three sections occupy three of four quadrants. An em dash means no tested layout fits the model. These results assume the same 7 ms viewer budget at every resolution. Measure it on your GPU, particularly at 4K.

| Screen      | 60–165 Hz |  200 Hz |  240 Hz |  300 Hz |  360 Hz |  480 Hz |
| ----------- | --------: | ------: | ------: | ------: | ------: | ------: |
| 1920 × 1080 |         — | 11 / 12 |   7 / 9 |   5 / 6 |   4 / 6 |   4 / 6 |
| 2560 × 1440 |         — | 19 / 18 | 11 / 12 |   8 / 9 |   7 / 9 |   6 / 9 |
| 3840 × 2160 |         — |  — / 33 | 22 / 21 | 16 / 15 | 13 / 12 | 11 / 12 |

At 165 Hz the 7 ms viewer, 7 ms seek, 4 ms revolution and two 6.06 ms display intervals already take over 30 ms before transfer. This is a limit of the specified model. The counts above use one idle drive per file and assume the sustained rates specified earlier.

### Compare deadlines

In **HDD → Compare block sizes for a display** or the offline calculator, open **Compare deadlines**. The first target is the deadline you entered. The next three add 5, 10 and 15 ms. Each search starts over because a longer deadline can make a larger block or another read from the same spindle feasible. The inputs for panel size, head travel, copies, storage capacity and peak read limit stay fixed. If you selected a tile width or supplied a drive test, the comparison keeps those constraints too.

For each deadline you see the fewest drives found and the modeled time of that layout. **No match** means none of the tested configurations met the deadline. With a bay limit, counts over the limit are visible but disabled. Choose a result to apply its target and generate the pack and trial commands. If you set a bay limit, selecting a result also sets that limit to the indicated number of drives.

For example, these commands compare a 1 TB cube on dedicated 7,200 RPM drives with 12 ms for the viewer, 240 Hz and two display intervals.

```sh
node hdd/plan.mjs --size 10000x10000x10000 --profile 7200 --near-seek-ms 1 \
  --panel 1920x1080 --views xy --software-ms 12 --deadlines
node hdd/plan.mjs --size 10000x10000x10000 --profile 7200 --near-seek-ms 1 \
  --panel 960x540 --views xy,xz,yz --software-ms 12 --deadlines
```

The search found no match for 30 ms. For 35, 40 and 45 ms it found 11, 6 and 4 drives for XY, or 15, 9 and 6 drives for three panels. These are [modeled counts to test](array-examples.md#how-many-drives-can-a-longer-deadline-save). Every result assumes a dedicated region on each drive. For machine-readable results, add `--json` and inspect `deadlines`. A null `minimum` means no match. The main recommendation continues to use the first deadline and any bay limit.

### Working with a fixed number of bays

The last planning example above sets aside 12 ms for the viewer and uses dedicated drives with [limited head travel](#short-stroke-estimates-for-high-capacity-drives). For a 1 TB cube and 1920 × 1080 screen, the fastest layout found with 16 bays uses 15 drives for three views, five per panel. A sixteenth drive can't complete another three-drive set. For a single XY view all 16 can contribute.

Each entry shows **modeled XY / three-panel latency**. The first column of estimates uses `--near-seek-ms 0.6` and the fast drive profile. The second uses `--profile 7200 --near-seek-ms 1 --refresh-hz 360`. Both assume one independent spindle per file, two display intervals and no mirroring. These are separate design examples. The slower disks have more space to limit head travel and the faster display leaves extra time for reads.

| Available bays | 15,000 RPM, 240 Hz | 7,200 RPM, 360 Hz |
| -------------: | -----------------: | ----------------: |
|             12 |   28.79 / 30.20 ms |  31.58 / 32.26 ms |
|             16 |   28.11 / 29.45 ms |  30.62 / 31.31 ms |
|             24 |   27.29 / 28.27 ms |  29.47 / 29.92 ms |

The 24-drive, 7,200 RPM three-panel estimate depends on keeping the head within about 0.8% of each 18 TB drive and leaves just 0.08 ms of modeled margin. Before purchasing, [probe a drive](#screen-a-drive-before-packing) over at least that span and check the viewer time at the planned read count.

### Full-width bands

A band runs across one section of the volume. With `--block fullx384 --tile 128` it is 384 voxels high and contains 128 × 384 columns. Consecutive columns are adjacent on disk. A jump seeks directly to the columns in view, even when the band extends for gigabytes on both sides. The browser requests complete tiles. The fullscreen renderer can trim the ends down to the first and last visible voxels, subject to 4 KiB alignment.

With `--grid 1x3` each orientation uses three drives. Band row `j` on slice `k` is placed on drive `(k − j) mod 3`. Any three consecutive rows in a section therefore use different heads. Changing slice also rotates the assignment to spread capacity across all drives. The manifest and dimensions determine the byte address, including clipped final rows. The planner checks the fullest file across all scales. It supports up to 4,096 drives per orientation. The host still has to support the corresponding files, controllers and enclosures.

For a 540-pixel panel just before the scale changes, at most 737 voxel rows are visible. With an arbitrary origin that can touch three 384-high bands. A 960-pixel panel can touch 12 columns of width 128. Each read spans at most `12 × 128 × 384` bytes plus alignment. Three simultaneous views therefore need nine drives to avoid a second seek in this layout. Increasing band height to 768 allows two drives per view at the cost of a longer transfer.

### Rectangular blocks

On a wide display, changing the width and height of the on-disk blocks independently can save a row or column of disks. The following options are for the 1 TB example with both display intervals. Negative margins indicate a miss. Times include the assumed 7 ms of software work and one 240 Hz interval. Smaller tiles can increase browser overhead. Leave extra time for variation.

| Screen layout   | Drives | Grid per view | Packer options                |  Modeled | Margin to 30 ms |
| --------------- | -----: | ------------- | ----------------------------- | -------: | --------------: |
| One 1920 × 1080 |      8 | 4 × 2         | `--block 896x1536 --tile 128` | 32.89 ms |        −2.89 ms |
| One 1920 × 1080 |      9 | 3 × 3         | `--block 1536x768 --tile 256` | 31.95 ms |        −1.95 ms |
| One 1920 × 1080 |     15 | 5 × 3         | `--block 768 --tile 256`      | 29.14 ms |         0.86 ms |
| Three 960 × 540 |     12 | 2 × 2         | `--block 1408x768 --tile 128` | 31.48 ms |        −1.48 ms |
| Three 960 × 540 |     12 | 2 × 2         | `--block 1536x768 --tile 256` | 31.95 ms |        −1.95 ms |
| Three 960 × 540 |     18 | 3 × 2         | `--block 768 --tile 256`      | 29.14 ms |         0.86 ms |

The toolbar count uses the open pack layout. On an unpacked volume it first checks full-width bands using 128 and 256 pixel columns, with a 768² fallback for very wide panels. The wider search tries every even band height through 2048 and every integer tile width from 64 that divides that height. It also considers rectangular grids up to 64 × 64 with blocks up to 2048 on each side, in multiples of a 128 or 256 pixel tile width. Use `--optimize --tile 256` to restrict both searches to 256-wide tiles. Smaller columns can increase browser overhead, especially near scale changes. Retest after repacking. For each shape it tests the smallest grid that meets the budget and fits the data. These are minima within the search. A lower target such as `--target-ms 25` reserves extra margin.

### What the estimate means

- For an isotropic dyadic pyramid, the finest level chosen by Neuroglancer can cover up to `1.5 / (1.1 × renderScaleTarget)` voxels per screen pixel near a scale change. The last scale fits in one block. For an arbitrary origin, bound each axis by `1 + ceil(panelPixels × ratio / blockSide)`, clipped to the available blocks. Use horizontal and vertical sides separately. The block axes are X and Y in XY, X and Z in XZ, and Z and Y in YZ.
- Neighboring blocks cycle through a grid. For a footprint of `X × Y` blocks on `A × B` drives, a drive handles up to `ceil(X/A) × ceil(Y/B)` reads. The planner minimizes count subject to space and timing. If the target is unreachable, it shows the grid for one read per drive and the reason for the shortfall.
- Budget `rounds × (seekMs + 60000 / rpm)` for positioning and a full revolution. Add the greater of the per-drive transfer time and the shared controller transfer time, the viewer budget and the selected display allowance. The reader takes the aligned span covering the requested tiles. For rectangular blocks, the following example shows how the bound accounts for tile rows. A 960 × 540 panel can need up to seven 128-pixel tile rows. Even if a request spans all 1408 columns, that read fits in `align4096(1408 × 7 × 128 + 4095)` bytes. The extra 4095 covers rounding the start down at a clipped block edge. The model takes the smaller of this bound and the size of a full aligned block.
- The fast profile assumes 0.9 TB usable, 7 ms full seek and 210 MB/s per drive. The [Seagate Exos 15E900 manual](https://www.seagate.com/www-content/product-content/enterprise-performance-savvio-fam/enterprise-performance-15k-hdd/ent-perf-15k-6/en-us/docs/100827313c.pdf#page=14) lists a 15,000 RPM spindle and 210–315 MB/s sustained rates. The capacity profile assumes 18 TB usable, 18 ms full seek and 108 MB/s per drive. The [Exos X18 SAS manual](https://www.seagate.com/files/www-content/product-content/enterprise-hdd-fam/exos-x18-channel/_shared/en-us/docs/100865853a.pdf#page=13) lists 7,200 RPM and 103–258 MiB/s. Both seek values are **assumptions**. For context, a different 15,000 RPM model, the [Seagate Cheetah 15K.7](https://www.seagate.com/staticfiles/support/disc/manuals/enterprise/cheetah/15K.7/SAS/100516226d.pdf#page=15), specifies a typical full-stroke read seek of 6.6 ms. Enter actual usable space, seek and transfer figures for your drives. A typical seek is not a deadline.
- With an 8 GB/s controller, 7 ms viewer budget and 240 Hz refresh, a single 1 MiB read on the fast profile models **31.33 ms** with two display intervals. The capacity profile gives **51.38 ms**. More drives cannot remove the seek and rotation of the slowest participating drive. At 60 Hz a single refresh already consumes 16.67 ms.
- These calculations assume idle drives at the start of the jump, contiguous extents, concurrent dispatch, no retries, an adequate controller and no other load. Firmware corrections, queued work, OS scheduling, compositing and screen scanout can all add latency. For example, [table 5 of the Exos 15E900 manual](https://www.seagate.com/files/www-content/product-content/enterprise-performance-savvio-fam/enterprise-performance-15k-hdd/ent-perf-15k-6/en-us/docs/100827313c.pdf#page=38) lists a maximum recovery time of 155 ms per logical block even at a read retry count of one. Smaller blocks can trade more drives for lower transfer time. The model does not give a hard real-time guarantee.

### Check space and drive assignments

The calculator, **HDD → Compare block sizes** and `node hdd/plan.mjs` generate a check for the selected layout. For example, for the nine-drive, three-panel plan, adjust the directory names and run the following in Bash on Linux.

```bash
python -m hdd plan --size 10000x10000x10000 --panel 960x540 \
  --views xy,xz,yz --grid 1x3 --block fullx370 --tile 74 \
  --drives /mnt/disk{01..09} --require-hdd
```

Without directories, `plan` computes file sizes and read bounds in memory. With `--drives`, it checks the free space needed by all files sharing a filesystem. It also checks Linux file offset limits by [seeking](https://man7.org/linux/man-pages/man2/lseek.2.html) in a new empty temporary file per filesystem, removed on close. This catches some size limits before reserving any pack data. A filesystem can still reject allocation. Leave room for metadata, other files and any guards. Add `--mirror-drives /mnt/disk{10..18}` if you plan to race duplicate copies.

`--require-hdd` checks that the OS reports a separate rotating device for each stripe and mirror. It fails on unknown, shared, non-rotating or multi-device storage. Omit it to inspect the reported topology for a development machine. Hardware controllers can hide the physical layout. Verify the backing devices yourself. To repeat the check during conversion add `--require-hdd` to `pack` or `demo`. A resume checks the mounts of the recorded files. This check does not time the drives.

**Account for single-file limits.** Use the smaller of free space and the maximum supported file length for **Usable TB / drive**. For example, [Linux ext4 with 4 KiB blocks and extents](https://docs.kernel.org/filesystems/ext4/blocks.html) has a file limit of about 16 TiB even on a larger filesystem. Both test mounts here accepted a length of 17,592,186,040,320 bytes and rejected 16 TiB. The packer uses a single file per stripe. For a 50,000³ image on 18 TB disks, a three-panel layout with eight drives per view needs about 17.86 TB on the fullest drive. Using `--drive-tb 17.59` instead raises the storage minimum from 24 to 27 drives. XY alone goes from eight to nine. For short seeks this smaller denominator also increases the estimated fraction traveled.

The following example deliberately allows 55 ms to illustrate this capacity constraint on full-travel 7,200 RPM disks. The 27-drive layout models 47.96 ms including refresh and scanout. It misses the original 30 ms target.

```bash
node hdd/plan.mjs --size 50000x50000x50000 --views xy,xz,yz --panel 960x540 \
  --profile 7200 --drive-tb 17.59 --software-ms 12 --refresh-hz 240 \
  --target-ms 55 --optimize --include-scanout
```

### Screen a drive before packing

The planner shows the **time available for each round of parallel reads** and a seek allowance after subtracting transfer time and a full revolution. **Test a candidate drive before packing** generates a Linux command using that layout's maximum read size and fullest file span. Supply an existing, fully written regular file at least as large as the test span. This command reads the data and never writes to the file. It does not accept raw devices.

```sh
python -m hdd probe /path/to/existing-file --span-bytes 250000000000 \
  --read-bytes 589824 --budget-ms 18.833 --require-hdd --require-target \
  --output drive-test.json
```

The probe alternates unique direct reads between the first and last tenths of the span. It tests up to 1,000 rounds by default. The minimum file span is 20 read lengths. Do not use a sparse or unwritten file. For a controller test pass multiple filenames, one per drive. A round finishes when all drives finish, including dispatch overhead. The report gives per-file timing, round timing and missed deadlines. Use `--output path.json` for individual samples in a new file. The test fails if available kernel counters show fewer bytes fetched from storage than requested. `--require-hdd` requires counters and an independent rotating device per file as reported by Linux. `--require-target` fails on any missed round.

#### Size an array from a drive test

Choose **Use a measured HDD read time → Open drive test** in the HDD dialog or offline calculator. Open the JSON file from the probe. Choose **Use drive profile** to return to manual inputs. The command line accepts the same file.

```sh
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 \
  --probe drive-test.json --optimize --include-scanout
```

The importer checks for a complete direct-read report, independent rotating drives reported by Linux and sufficient storage I/O counters. It uses the **slowest recorded parallel round** in place of assumed seek, rotation and transfer time. Each file must fit in the smallest tested span. Each read must fit in the tested byte count. The search excludes layouts that require larger reads. It charges the measured maximum even for smaller reads. If the estimated total bytes exceed the traffic in one probe round, the excess is charged at the shared controller rate. It then adds the viewer and display budgets. The controller, viewer and display settings remain editable.

The read pattern, controller load and physical placement still matter. A jump can require fewer active heads than installed drives, especially for large volumes. The estimate warns when more drives will be active than were tested. Use one test file per spindle to exercise parallel seeks and the controller. Match the intended disk area and recheck the mapped span with `audit`. A fast sample on one drive leaves the slowest drive in a larger array untested. A completed probe saves its data even if the latency check fails, so you can change the budget and see how far the measurements missed it. A finite test cannot bound future drive delays.

For example, a 768² read at 108 MB/s takes 5.46 ms, and a revolution at 7,200 RPM takes 8.33 ms. With a 7 ms viewer and **one** 240 Hz display interval, the 30 ms budget leaves **about 5.04 ms for the seek**. The default 18 ms assumption misses this even with unlimited drives. One experiment is to dedicate a narrow band of each drive to the data. [Short stroking](https://www.oracle.com/webfolder/s/delivery_production/docs/FY16h1/doc27/Horison-storage-outlook-2016.pdf#page=14) limits head travel at the cost of usable capacity. [Measured disk geometry](https://blog.stuffedcow.net/2019/09/hard-disk-geometry-microbenchmarking/) illustrates why file offsets alone cannot establish seek time.

**Hypothetical example.** If 250 GB per drive were usable at a measured 4.5 ms seek, the following would model 18 spindles at 29.46 ms. The busiest drive by space needs 237.22 GB. The tight margin makes actual testing essential. Keep all other activity off the drives. Test the entire packed array, since even a successful probe cannot prove the time from a jump to a visible image.

```sh
node hdd/plan.mjs --size 10000x10000x10000 --panel 960x540 --views xy,xz,yz \
  --block 768 --profile 7200 --drive-tb 0.25 --seek-ms 4.5 --refresh-only
```

### Test a layout before packing

On a Linux machine with the drives and an EGL GPU, you can measure the complete read and render workload **before converting the volume**. Open **HDD → Compare block sizes for a display**, select a row, then expand **Test this layout before packing**. The offline calculator generates the same command under **Test the array and GPU before packing**. Both show how large each input file should be. The test uses one display.

For the 1 TB XY example, supply seven existing, fully written regular files on seven drives. If each is at least 163,428,175,872 bytes, even the largest stripe will fit. Replace the paths below with your actual files in stripe order. Use stable files that nothing else is reading or writing. **The trial reads existing bytes at the exact offsets the proposed layout would use.** It skips the first 4 KiB reserved for the pack header. It neither changes nor decodes the files. The renderer treats the bytes as arbitrary grayscale texels, renders offscreen and checks pixel samples against the bytes read. No image data or filenames are saved in the timing report.

```bash
python -m hdd trial /mnt/disk{01..07}/existing.bin \
  --size 10000x10000x10000 --views xy --grid 1x7 --block fullx246 --tile 82 \
  --screen 1920x1080 --target-ms 30 --refresh-hz 240 --include-scanout \
  --suite --count 250 --verify --compare-ram \
  --require-hdd --require-target --output trial.json
```

This runs 1,000 jumps with direct I/O across four workloads. Add `--mapped` to test the mapped OpenGL path. For two copies, provide `--mirror-files` followed by a second set of files on separate drives. The trial races both reads and checks the winning bytes. The files may have unrelated contents. No pack, guard files, overview preload or simulated timings are used. Use **probe** instead to test a single drive or a subset of the array.

For a limited-travel layout add `--require-contiguous --max-span-bytes N`, where N is the span used for planning. This checks Linux filesystem mappings, which cannot determine actual head travel. The trial rejects duplicate inputs, undersized files and detectable holes. The hardware and target checks run after writing **trial.json** and return a failure status on any miss or unconfirmed hardware. Open it in **latency.html** to inspect the results or in **Use measured viewer time** to update the estimate. The final pack may have different placement, fragmentation or read timing. [Repeat the benchmark on the real pack](#check-an-actual-array-in-one-run).

#### Test empty drives

If you have drives with free space but no large data files, choose **Use temporary files**. This changes the example command. It does not run it. The default command still reads existing files. Both `probe` and `trial` accept `--allocate-scratch`. With this flag, pass **mounted directories** in place of the existing files, including any mirror paths.

**This option reserves real space and writes test data.** On Linux it checks available space, then uses [fallocate](https://man7.org/linux/man-pages/man2/fallocate.2.html) to reserve the entire planned file on each drive. It fills only the ranges the test will read, including warm-up. Each file has its own private temporary directory. The test verifies file identity and checks for holes in the requested ranges before timing direct reads. It includes the reserved but unwritten space when checking [extent placement](https://docs.kernel.org/filesystems/fiemap.html). A read outside the prepared ranges fails the trial. Files are removed on normal exit and handled errors. An interrupted machine or a killed process can leave `.neuroglancer-test-*` directories behind.

For a 1 TB cube, the 24-drive three-panel example needs up to **143,048,265,728 bytes free per drive** and about 3.43 TB in total. Start with one candidate, then check the array. The following commands assume 15,000 RPM, limited travel, 12 ms for the viewer and two 240 Hz display intervals. On a new drive the first command reserves 143 GB but writes just over 164 MB for 1,000 test reads and one positioning read.

```bash
python -m hdd probe --allocate-scratch /mnt/disk01 \
  --read-bytes 163840 --span-bytes 143048265728 --budget-ms 9.666 \
  --require-hdd --require-contiguous --require-target --output drive-test.json

python -m hdd trial --allocate-scratch /mnt/disk{01..24} \
  --size 10000x10000x10000 --views xy,xz,yz --grid 1x8 --block fullx106 --tile 106 \
  --screen 1920x1080 --refresh-hz 240 --include-scanout --target-ms 30 \
  --suite --count 250 --mapped --verify --compare-ram --require-hdd \
  --require-contiguous --max-span-bytes 143048265728 --require-target --output trial.json
```

With `--require-hdd`, temporary tests check for independent rotating drives before allocating. **A file's length does not establish its physical span.** On this test machine a 143 GB reservation on a busy nonrotating filesystem had 6,139 breaks and spanned 4.06 TB of filesystem addresses. The kernel confirmed all 163,840,000 requested bytes. This placement would fail the limited-travel check. Look at `placement` in the JSON and [audit the actual pack](#check-physical-placement-on-linux).

Direct I/O bypasses the OS page cache. Drive and controller caches may still retain recent writes. Use the result to screen layouts. Test again on the final pack after other activity has displaced cached writes. The array trial measures rendering and reads through GPU completion. It cannot establish physical input-to-screen latency.

### Short-stroke estimates for high-capacity drives

For a preliminary estimate before measuring, select **7,200 RPM** and check **Estimate short stroking** in Neuroglancer or the standalone calculator. Enter the shortest seek time as well as the full seek time. This option assumes a dedicated, idle drive per file with the head already in that file's contiguous span. It tests additional drives even after all the required reads can run in parallel, since unused space can also reduce head travel.

The model uses `near + (full − near) × √fraction`, where `fraction` is the fullest file divided by drive capacity. This is an approximation. [Measurements of disk seek curves](https://www.usenix.org/legacy/event/fast05/tech/schlosser/schlosser_html/) show that short, intermediate and long distances follow different regimes. The fraction of bytes occupied is only a proxy for radial distance. Neither contiguous placement nor the seek curve is guaranteed. Leave the option off for ordinary filesystems or disks doing other work. When you know the measured seek and usable span, enter those directly with short stroking off.

```sh
node hdd/plan.mjs --size 10000x10000x10000 --profile 7200 --near-seek-ms 1 --optimize
node hdd/plan.mjs --size 10000x10000x10000 --panel 960x540 --views xy,xz,yz \
  --profile 7200 --near-seek-ms 1 --optimize
```

For the 1 TB example, using 18 TB drives with 1 ms minimum seek, 18 ms full seek, 108 MB/s and otherwise the same assumptions as above, the smallest configurations found are as follows.

| Layout          | Intervals | Drives | Band height × tile width | Fullest file | Fraction used | Estimated seek | Modeled total |
| --------------- | --------: | -----: | -----------------------: | -----------: | ------------: | -------------: | ------------: |
| One 1920 × 1080 |         1 |      6 |                 296 × 74 |    190.61 GB |         1.06% |        2.75 ms |      29.80 ms |
| Three 960 × 540 |         1 |      9 |                 370 × 74 |    381.25 GB |         2.12% |        3.47 ms |      27.87 ms |
| One 1920 × 1080 |         2 |     11 |                 148 × 74 |    104.11 GB |         0.58% |        2.29 ms |      29.75 ms |
| Three 960 × 540 |         2 |     15 |                 188 × 94 |    228.65 GB |         1.28% |        2.92 ms |      29.09 ms |

Add `--refresh-only` for the first two rows. Percentages here round up to hundredths of a percent. These layouts use very little of each drive. On a 1 mm cube, the one-interval search estimates 38 and 93 spindles respectively. Including scanout gives 110 and 312, within 0.1 ms of the target. Those cases use much larger fractions of each disk. Do not buy a system based on this extrapolation. Measure the proposed span on actual drives with the generated probe command and allow additional margin.

To try a small test pack with the travel limit of a larger array, run `python -m hdd serve PACK --simulate 7200 --stroke-percent 0.58`. When this is the only visible image, **HDD** starts on **Simulated span**. It budgets the full 0.58% of 18 TB (104.4 GB and 2.295 ms seek), even if the pack is smaller. The suggested probe and audit commands use that span too. Select **7,200 RPM HDD** to restore full travel, then check **Estimate short stroking** to calculate the fraction from the actual volume size. Switching drive profiles keeps your target time, viewer budget, controller speed and refresh rate. Drive settings in the dialog change the estimate only. To change the simulated delays restart the server with different options.

## Pack your own data

Use a new output directory. Keep the input immutable. Use the packer options printed by the planner. For the nine-spindle band example, mount one independent filesystem per HDD and supply existing directories in order. This Bash example assumes `/mnt/disk01` through `/mnt/disk09`.

```bash
python -m hdd pack /data/volume.npy /data/volume-hdd \
  --voxel-nm 20 --views xy,xz,yz --block fullx384 --tile 128 --grid 1x3 \
  --drives /mnt/disk{01..09}
python -m hdd serve /data/volume-hdd --direct --native
```

The default layout uses 1024² blocks on a 4 × 3 grid per view. Full-width bands default to a 1 × 7 grid. Set the grid explicitly to match the plan. Omitting `--drives` puts all files in the output folder. `python -m hdd plan --size 10000x10000x10000 --grid 1x3 --block fullx384 --tile 128 --panel 960x540` prints exact file space and read bounds for a specified layout without writing data. Include `--views xy` for an XY-only pack. Switching to a plane missing from the pack can cause hundreds of serial reads.

| Input             | How to open it                                                                                                                |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| NumPy             | `.npy` uint8 array in Z, Y, X order                                                                                           |
| Headerless raw    | Add `--size XxYxZ`. X varies fastest, one byte per voxel.                                                                     |
| TIFF              | Install `tifffile`. Use a memory-mappable ZYX stack.                                                                          |
| HDF5              | Install `h5py`. Pass `--array /path/to/dataset`.                                                                              |
| Zarr              | Install `zarr`. Pass the directory and optionally `--array path/in/group`.                                                    |
| Local Precomputed | Install `tensorstore`. Pass the directory containing `info`. Uses scale zero and one channel. The packed origin becomes zero. |

All inputs must have one uint8 channel. Specify the isotropic spacing with `--voxel-nm`. The packer does not infer physical spacing or resample anisotropic inputs. The format supports up to 2²⁴ voxels per dimension. File descriptors, memory and per-drive space impose additional practical limits.

Use independent drives behind an HBA in JBOD mode. Grid columns vary fastest, then rows, then planes in `--views` order. Fine-grained RAID striping can make multiple logical stripes compete for every physical head. The default layout provides **no redundancy**. Keep a separate source or backup. On Linux, the viewer checks the filesystem devices and follows partitions and software RAID or device-mapper dependencies in sysfs. Shared drives and SSDs trigger warnings. A controller, virtual machine or remote filesystem can hide the real topology. Check the drive mapping physically.

Each drive has one preallocated pack file. A small manifest maps stripes to paths. Address calculation uses volume geometry and scales, with no per-tile index read. Working memory during conversion scales with block volume, typically a few GiB at a side of 1024. Large cubes are transposed and written to independent orientations in parallel. The packer writes the first two levels together so it can downsample full-resolution data while it is still in memory. Later levels read the preceding scale from the packed files. Coarser levels average each 2 × 2 × 2 group, replicate odd edges and round to nearest. Interruptions can be resumed by repeating the pack command with `--resume`. Checkpoints flush all drives before recording progress. Paths and file stamps catch some changes to the source. They cannot detect every modification inside a directory tree.

### Check physical placement on Linux

A contiguous range in a file can still require two seeks. The viewer uses the [Linux FIEMAP interface](https://docs.kernel.org/filesystems/fiemap.html) at startup to check where the filesystem placed each pack file. Adjacent extents that continue at the next disk address count as one run. **HDD → Check file placement** shows the number of breaks, the largest span and the command for the current viewport. No device addresses or file paths are sent to the browser.

Use the planner's maximum aligned read size in bytes. For the nine-drive example use

```sh
python -m hdd audit /data/volume-hdd --read-bytes 593920
```

The report counts every allocation break after the header, even one between sections that no request will cross. It estimates how many bytes of extra copies would cover all of them. `--require-contiguous` fails if coverage is unknown or if any aligned read up to that length might cross a break. To check a short-stroke assumption, add `--max-span-bytes` with the largest allowed address span on one disk. Before conversion, use `probe --require-contiguous` for the proposed span. A filesystem mapping cannot prove what a controller, firmware or mechanical head will do. Recheck after moving files.

If the files are fragmented and space permits, the following optional command copies just the windows around the breaks. It leaves the original pack unchanged. Restart the server afterwards.

```sh
python -m hdd guard /data/volume-hdd --read-bytes 593920 --verify
python -m hdd audit /data/volume-hdd --read-bytes 593920 --require-contiguous
```

A guard file sits beside each affected stripe on the same drive. For a maximum aligned read of `L` bytes, copying up to `L − 4096` bytes on either side of a break covers every 4 KiB aligned request crossing it. The writer checks that each copy occupies consecutive filesystem blocks and publishes `guards.json` after syncing the files. It allows up to 25% extra space for alignment gaps by default. Change this with `--slack-percent`. Both the guard command and the audit accept `--verify` to compare all copied data with the source.

The reader looks up the first break in the requested interval and redirects the entire read if a matching contiguous copy is available. Larger requests, changed placement or missing mapping support can fall back to the original data. Native benchmark output counts redirected reads in `guard_reads` and known remaining discontinuities in `split_reads`. A zero count with unknown placement is inconclusive. The timing simulation still assumes one service interval per logical request. It does not add seeks for fragmentation.

**Check the span again.** A guard placed far away can invalidate a short-stroke estimate. Prefer contiguous primary files on dedicated disks. The calculator gives pack space before guard copies. Include the additional files and alignment in your capacity check. To disable the copies, stop the server and rename `guards.json` in the pack folder. The original files remain independently readable.

### Optional mirrored reads

For protection against an occasional slow drive, put a second copy of each stripe on a different physical drive. The reader requests the same block from both and uses the first successful response. A slow read can finish in the background while the other drive handles the next jump. This costs **twice the spindles and space** and can double controller traffic. The estimate budgets for both reads and keeps the same seek allowance. Both copies could be slow.

Choose **Copies per stripe** in the display comparison or add `--mirrored` to the Node planner. For three 960 × 540 panels on the 10,000³ volume with 768-side blocks, the mirrored plan uses 36 drives and 6.86 TB. Each position in the second list corresponds to the same position in the first.

```bash
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 --block 768 --mirrored
python -m hdd pack /data/volume.npy /data/mirrored \
  --views xy,xz,yz --block 768 --tile 256 --grid 3x2 \
  --drives /mnt/disk{01..18} --mirror-drives /mnt/disk{19..36}
python -m hdd serve /data/mirrored --direct --native
```

Both sets are checked at startup. If a file is offline, pass `--read-from primary` or `--read-from mirror` to `serve` or `benchmark` to use the intact set. A read error is logged and the surviving response can still be displayed. The timing dialog counts reads served by the second copy and errors observed during the test. An error on an unfinished read may arrive later. If both reads fail, the operation fails. This is an immutable copy made at pack time, with no automatic rebuild or protection against silent data corruption.

The native Linux path can race both copies with `--direct --engine aio`, including with `--mapped`. Each drive reads into a separate buffer. A slow drive and its destination stay reserved until [completion](https://man7.org/linux/man-pages/man2/io_getevents.2.html), even after the winning copy appears on screen. If the next jump needs the same stripe, the free drive can start immediately. The other drive joins if the data is still needed when it becomes free. The benchmark waits for any remaining reads before checking storage counters. Compare logical `requested_bytes` with `physical_bytes` across both copies. The browser, portable renderer and frames needing multiple reads per stripe use per-drive threads.

#### Does a second copy help?

These are **misses of 30 ms** including two 240 Hz display intervals. In each cell compare the primary alone with both copies. The primary and its mirror were on opposite NVMe devices with simulated mechanical delays. The same jumps ran with `--direct --engine aio --mapped --verify --compare-ram` on a 1920 × 1080 target and NVIDIA L4. No physical HDD or display was measured.

| Simulated service                         | Jumps per run | XY, 7 → 14 drives | Three panels, 9 → 18 drives |
| ----------------------------------------- | ------------: | ----------------: | --------------------------: |
| 15,000 RPM, whole drive                   |          1000 |             0 → 0 |                       0 → 0 |
| 15,000 RPM, limited travel                |          1000 |             0 → 0 |                       0 → 0 |
| 7,200 RPM, whole drive                    |          1000 |         676 → 591 |                   700 → 580 |
| 7,200 RPM, limited travel                 |          1000 |            16 → 0 |                       0 → 0 |
| 15,000 RPM, maximum delay, limited travel |           500 |             0 → 0 |                       0 → 0 |
| 7,200 RPM, maximum delay, limited travel  |           500 |            8 → 22 |                     15 → 23 |

The first four rows used `--suite --count 250 --seed 518`. The last two used `--zoom 1.3635 --max-reads --count 500 --seed 518` and a `-worst` profile, forcing full rotation, the longest assumed seek and the slowest transfer for **both** drives. XY used 6144 × 4096 × 512 with 256-high bands. Three views used 2304³ with 384-high bands. Tile width was 128. Limited travel modeled the 1 TB example (18.2% and 42.4% at 15,000 RPM, 0.91% and 2.12% at 7,200 RPM). The measurements used the smaller test volumes for real bytes and the larger hypothetical drive spans for simulated delays.

Racing doubled physical traffic in these runs. It improved the median with variable delays, but cannot avoid a long wait shared by both copies. Start with one copy and measure your own hardware.

## Measurements

Use `--direct` on Linux where the filesystem supports aligned direct I/O. This bypasses the operating system file cache. Browser and disk firmware caches still exist. The server binds only to IPv4 loopback. Keep other tabs off the same pack during measurements because the counters are shared.

1. Load the pack, choose the intended layout and click **HDD → Time 48 jumps**. This measures the browser path. The viewer visits random positions at full and fractional zooms and restores the starting camera. The test reports read-backed and cached counts separately, median, p95, maximum, target misses, peak reads per stripe and partial first frames.
2. The timer starts with the camera change. It ends after the viewer is ready and a synchronous one-pixel WebGL readback completes. This includes GPU work and synchronization overhead. It excludes later monitor refresh and scanout. The **Use … ms viewer budget** button takes the maximum or p95 of elapsed time minus the busiest stripe's service duration. Check that the test represents the intended load.
3. For a physical input-to-display test, use a high-speed camera or a photodiode synchronized with the input event. Include cold distant jumps, scale boundaries, edges and repeated rapid changes. Re-test at the display's actual refresh rate.

Before opening the local viewer, set **Display Hz** and **Add one interval for scanout** in **HDD**. **T**, **Shift+T** and **Ctrl+T** report GPU completion, then add one or two display intervals to each sample to count modeled misses. The **Plan** line uses your settings. A **Mode** line appears in fullscreen if the monitor reports a different nominal refresh rate. Some systems do not report a rate. The timing tests use hidden frames. Use live timing to include buffer swaps and an optical measurement to check when the image becomes visible.

### Time live jumps on a real screen

In the local OpenGL window, press **L**. Use **J** then **Enter**, **R**, **Alt+J**, direct paste or right click. The upper and lower right corners each contain a 32-pixel square on a normal desktop display. The squares alternate black and white in the same back buffer as the completed image. Ordinary redraws, wheel zoom, dragging and the hidden **T** test do not switch the markers. A jump to the unchanged camera has no effect.

Record the input device and screen together, or synchronize a light sensor with the input. Measure to each corner's first luminance change and include the slower one when checking the entire screen. For a 1,000 fps recording, each frame between the input and a marker change corresponds to about 1 ms. This measures the apparatus as well as the program. Repeat on the intended storage, GPU and display with the normal refresh settings.

Press **L** again for software timings from the triggering input callback to the return from [buffer swap](https://www.glfw.org/docs/latest/window_guide.html#buffer_swap). The window requests a swap interval of one. The driver can queue a frame before it is visible, and callback timing excludes any earlier delay delivering the input. This mode adds no GPU wait. Its statistics cover the last 10,000 completed jumps and separate those with reads from those served entirely by the texture pool or overview cache. The skipped count covers requests superseded before a new image was submitted. These timings are separate from the offscreen GPU benchmark.

### Can you tell disk from RAM?

Open the local window, choose your views and zoom, and press **B**. The test keeps the original image as a starting point. Mask drive sounds and hide activity lights. Use **Space** to make the first jump, return to the starting image and make the second jump. Press **1** or **2** to say which jump felt slower. Guess if unsure. **Esc** cancels and restores the original image. Resizing also cancels.

Before each pair, the program flips a fair coin to assign one destination to storage. It loads the other destination's exact aligned byte ranges into CPU RAM. Both jumps compute their visible regions, upload or map fresh data and render after your key press. The storage jump uses the pack reader, bypassing the optional overview and previous frame caches. Test with `--direct` and no `--simulate` on your array. There is no artificial delay on the RAM jump. The images differ so that seeing one does not prime the other. The program samples 40 distinct planes per active section, excluding the starting planes, where the volume depth at this resolution permits. It warns about repeats. Drive caches, nearby reads and drive sounds can influence the result.

After 20 pairs the viewer shows how often you picked the disk jump as slower, the chance of that many or more by independent guessing, and software times from the input callback through buffer swap. For example, **15 or more out of 20** happens about **2.07%** of the time by chance in one prespecified test. Repeating until you obtain a particular score changes those odds. A low score cannot establish identical performance. The software timer excludes the physical display change. Use **L** and a camera to measure that separately. Use **T** if you want to compare the very same destinations from storage and RAM.

### Fullscreen renderer benchmark

For an interactive test, open the local section window, choose the views and press **T**. Use **Shift+T** to stress the array with peak read counts just before a scale change. The test draws 48 hidden frames at the window's physical pixel dimensions, leaving your image on screen. Each jump is replayed from CPU RAM. The paired gap is the median difference in time between each disk-backed frame and its replay. **Esc** stops an active test. After the results appear, press **Esc** to dismiss them and **Esc** again to return. Display refresh and scanout are excluded. The window and browser each have their own rendering costs.

The **HDD** dialog keeps the results for the tested panels. Change **Target (ms)** or **Display Hz** to recount misses without repeating the jumps. With at least ten read-backed frames and no reported errors or partial images, it searches all 4,690 candidate layouts in a background worker. **Limit reads per jump** and **Available drives** in the comparison section also constrain this search. Leave the drive count empty to find the smallest array meeting the deadline. Enter the bay count to find the fastest layout that fits. **Slowest measured** uses the largest viewer time in this sample by default. Select **95th percentile** to see how sensitive the estimate is to the slowest jumps. Neither statistic guarantees future performance. It uses the actual test dimensions and orientations even if the browser layout differs. This calculation holds the viewer cost fixed while changing the disk layout. Any change in block count or transfer size can affect rendering, so repeat the test after repacking. The top estimate keeps the browser panels and the viewer budget you entered. Choose **Use … ms viewer budget** to apply the measured cost there.

Use the native dependencies and a Linux GPU with EGL. The test exercises the same section renderer offscreen, including final image copy, readout and GPU completion. Each jump reads the pack afresh. It reports initialization and first image times separately. Add `--reads-only` and remove `--verify` to measure disk service without a GPU. Output files must be new.

```sh
python -m hdd demo build/bench768 --size 6144x4096x384 --views xy --grid 5x3 --block 768
python -m hdd benchmark build/bench768 --direct --simulate 15k --count 1000 \
  --seed 518 --screen 1920x1080 --verify --output build/mixed.json
python -m hdd benchmark build/bench768 --direct --simulate 15k-worst --count 1000 \
  --seed 518 --zoom 1.3635 --verify --output build/near-scale-change.json
```

Use `--max-reads` to stress the peak number of visible blocks at each zoom. The benchmark finds the viewer positions that hit the most blocks by solving for where the screen pixel centers cross block boundaries. It samples among those positions, including any shared coordinates between panels. Position selection occurs outside the timed interval. A useful test is `--max-reads --zoom 1.3635`, just below a scale change. This stresses the number of simultaneous reads. For bands, it breaks ties by maximizing the number of horizontal tile columns. Transfer sizes and physical seek distances can still vary.

Use **Ctrl+T** in the local window or `--zoom sweep` in either benchmark to test every scale change. One cycle takes two jumps per level. It starts at one voxel per pixel and straddles the switch at `1.5 / 1.1` times each level's spacing using 1.3635 and 1.3638. The final jump in each cycle tests the coarsest scale at 1.3635 times its spacing. Both renderers check the selected level. For example, on a six-level volume, `--count 1200` repeats each case 100 times.

```sh
python -m hdd benchmark PACK --direct --zoom sweep --max-reads \
  --count 1200 --verify --refresh-hz 240 --output build/sweep.json
node tests/hdd/benchmark.mjs --url http://127.0.0.1:8080/ --layout 4panel \
  --zoom sweep --mixed-edges --count 120 --warm --verify --strict --output build/browser-sweep.json
```

The second command needs the local server running on the indicated port. In the browser `--mixed-edges` includes fixed positions near volume boundaries. When combined with `--zoom sweep`, it keeps the prescribed scale changes. The current mixed-edges test cycles all levels on random positions as well. Older mixed-edges results below used the jump index for the level, which could skip some levels in an even-length pyramid.

For distant jumps, use `--alternate-ends --zoom 1.3635`. This also maximizes block count. It alternates between the first and last tenths of the span of eligible positions along each axis. The output reports the largest gap on any stripe between the previous read's end and the next read's start, as a percentage of file length. This measures logical access distance. The filesystem and drive firmware determine actual head motion.

To compare actual overview cache hits, add `--overview-mib 512` to a benchmark. Each primary jump still reads storage, as do the **T**, **Shift+T** and **Ctrl+T** tests. For every covered level the benchmark also times the same image using just the overview cache. The `overview` summary lists the matched count and timings for both sources. `--verify` compares the replay against the bytes read from disk. The two overview rows in **latency.html** use only this matched subset. The main chart and `--require-target` use the original storage timings.

Add `--compare-ram` to stage a copy of each frame’s packed ranges in CPU RAM, outside the timer. The replay runs the same camera lookup, GPU uploads, drawing, readout and final synchronization without storage calls. `ram_replay.disk_minus_ram_ms` is the distribution of paired differences. Individual samples can be negative because GPU scheduling varies. Only one frame needs to fit in memory for this comparison.

Add `--compare-resident` to time a separate redraw immediately after each measured jump. It repeats the entire frame including the HUD and final copy from the texture pool. It checks that zero reads were issued. Frames that exceed the active texture pool skip the comparison. The standard upload path keeps 32 blocks, and the mapped path depends on the number and size of the reads. Every primary measurement still reads the pack afresh.

On 64-bit Linux with `libaio` installed and `--direct`, the renderer can submit all independent reads together. It falls back to per-drive threads if the library is unavailable or one drive needs multiple reads. Choose `--engine aio` to require the library or `--engine threads` to test the portable path. `--verify` samples the rendered image against the bytes read after each timed frame.

The optional **`--mapped`** path lets Linux AIO fill page-aligned, persistently mapped OpenGL buffers. The fragment shader looks up the bytes directly. This avoids a CPU-side texture upload but may require GPU reads from system memory. It needs a driver supporting OpenGL 4.4 or `GL_ARB_buffer_storage` and a mapping accepted by direct I/O. On a mirrored pack, compare racing both sides with `--read-from primary`. Try both upload paths on the target GPU.

```sh
python -m hdd serve /data/volume-hdd --native --direct --mapped
python -m hdd benchmark /data/volume-hdd --screen 3840x2160 --direct --mapped \
  --count 1000 --verify --compare-ram --refresh-hz 240 --output build/mapped.json
```

The mapped pool reserves up to 128 MiB of buffers, independent of volume size. Its slot count depends on the viewport, the byte bound per read and the Linux AIO capacity. Small blocks can fit more than 32 slots. A mirrored pool can use up to three destinations per region for two new reads and an unfinished read. An [OpenGL fence](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glFenceSync.xml) after the last draw using those bytes lets the next direct write begin as soon as sampling is complete. Frames requiring repeated reads on a drive or exceeding the pool use the usual upload path. Check `mapped_frames` in the benchmark or the count in the **HDD** results. In this mode, `--compare-ram` still stages ordinary CPU bytes and uploads textures, so the paired difference includes the change in upload method. The separate `texture_pool_redraw` result can use mapped buffers. A mapped buffer can reside in host memory.

`service_ms` measures the busiest stripe in each jump. AIO records the later of the first observed completion and any simulated deadline. `viewer_ms` is the remaining time to GPU completion, including dispatch and scheduling overhead. Its p95 helps replace the default 7 ms viewer budget. Work can overlap and the observed completion can include time spent waiting for the event loop.

On an actual array, omit `--simulate`. Both the native and browser benchmarks accept `--require-hdd` to fail unless the OS reports one independent rotating device per pack file with direct reads and no simulation. Both require process storage counters to cover at least the requested bytes and reject recorded read errors. The browser counters include background and superseded reads during the test. Run the server without unrelated activity. Add `--require-target --target-ms 30` to fail on any measured miss. With `--refresh-hz 240`, the test also reports and checks misses after adding one modeled 4.17 ms display interval. Replace 240 with the actual refresh rate. For example, on a three-plane pack use

```sh
python -m hdd benchmark /data/volume-hdd --direct --require-hdd --require-target \
  --views xy,xz,yz --screen 1920x1080 --count 1000 --verify --refresh-hz 240 \
  --output build/hardware.json
```

### Check an actual array in one run

Stop other viewers and background I/O on the array. Use a new output file, your actual display resolution and refresh rate, and the same upload mode you intend to use. Add `--mapped` if you use it in the local window. The following example reserves one refresh interval. For a full screen, add **`--include-scanout`** to reserve two. Both the native and browser tests accept this option with `--refresh-hz`.

```sh
python -m hdd benchmark /data/volume-hdd --suite --direct --verify \
  --count 1000 --seed 518 --screen 1920x1080 --refresh-hz 240 --target-ms 30 \
  --require-hdd --require-target --output array-test.json
```

The native **`--suite`** runs four consecutive workloads in one session. The count applies to each workload, so the example measures 4,000 jumps. Use at least twice the number of levels per workload. Each workload starts with the same random seed, and the heads stay where the last read left them.

1. Mixed zooms include high magnifications, image edges and coarser scales.
2. Peak reads maximize the visible block count just before the first scale change.
3. Alternating ends adds long file offsets to the peak workload.
4. Scale changes maximize the number of reads on either side of every resolution change.

Inspect the `workloads` section and open the file in **latency.html**. All four groups must meet the deadline. `--require-target` returns a failure status for even one miss including the chosen display allowance. A completed run writes the JSON before applying the hardware and latency checks. A hardware failure can mean shared storage, unavailable counters or missing device information. Passing this test covers the measured jumps through GPU completion with a refresh allowance. Use [live markers](#time-live-jumps-on-a-real-screen) to check physical display latency.

#### Measure repeated jumps at a fixed rate

A benchmark that starts its clock when the previous frame finishes can hide a queue. Use `--jump-hz 30` or `--jump-hz 60` with `benchmark` or `trial` to schedule regular requests. The test generates the coordinates first. It starts reading the data for each measured jump only when that jump is due and the previous frame has finished. It keeps all the requests, even during overload, and includes late starts in the deadline. The first image and initialization are reported separately.

For a Linux array, run the verification command above first. Then replay the same seed and settings with the desired request rate and a new output file. For example, to test 60 jumps/s with a full-screen display allowance, use

```sh
python -m hdd benchmark /data/volume-hdd --suite --direct --jump-hz 60 \
  --count 1000 --seed 518 --screen 1920x1080 --refresh-hz 240 --include-scanout \
  --target-ms 30 --require-hdd --require-target --output paced.json
```

- In **latency.html**, **Frame started** shows the delay since the scheduled jump. The completion time includes that delay. Look for the 95th percentile start delay and the count of requests that arrived while the previous timed frame was still in progress. A late start can also come from timer wake-up, the scheduler or earlier diagnostics.
- The JSON records `start_lag_ms` plus `work_ms` as `ms`. The spindle calculator excludes the start delay when estimating time spent in the viewer. A different layout can change the queue.
- `diagnostic_ms` includes post-frame checks, reference replays and bookkeeping. These can delay the next request. With `--jump-hz --verify` the GPU gathers the same verification samples into a small strip. Even this work can distort a high-rate trial. Keep `--verify`, `--compare-ram`, `--compare-resident` and `--overview-mib` for the separate check when measuring sustained performance. RAM replays always measure the replay alone.
- Refresh and scanout add a fixed allowance to each completion. The benchmark does not perform a real swap or simulate the display queue. When the requested rate exceeds the specified refresh, `--require-target` fails even if the GPU meets every deadline. Check live input and presentation with **L**.

I repeated 1,000 jumps at each rate on the fully written synthetic packs from [the 12 ms viewer tests](#reserving-more-time-for-the-viewer). The camera sequence was identical across rates for each pack. Each trial used 250 jumps per workload, seed 71231, Linux AIO, `--direct --mapped`, an NVIDIA L4 and two NVMe devices with the **maximum simulated 15,000 RPM delay** at 14.12% XY or 25.41% three-panel travel. The last three columns include two modeled 240 Hz periods. A miss means at least 30 ms. Each line is one run.

| Views and stripes | Jumps/s | Arrived before prior GPU finish | p95 start delay | p99 with display | Max with display | Misses |
| ----------------- | ------: | ------------------------------: | --------------: | ---------------: | ---------------: | -----: |
| XY, 9             |      30 |                               0 |         0.09 ms |         26.64 ms |         29.22 ms |      0 |
| XY, 9             |      60 |                             123 |         2.13 ms |         27.77 ms |         30.44 ms |      1 |
| Three, 15         |      30 |                               0 |         0.07 ms |         26.22 ms |         29.09 ms |      0 |
| Three, 15         |      60 |                              41 |         1.91 ms |         27.37 ms |         28.71 ms |      0 |

In separate 30 jumps/s trials with pixel checks enabled, median post-frame time rose from less than 0.04 ms to 4.94 ms for XY and 6.82 ms for three panels. Those trials had two and zero misses respectively.

The late XY jump started 6.11 ms late and took 16.00 ms through GPU completion. Separate unpaced checks of the same positions verified 135,000 XY and 405,000 three-panel samples on each of the three paths (disk, CPU RAM, resident). CPU RAM medians before display were 3.41 and 3.53 ms. The unpaced three-panel run missed once with the display allowance. Repetitions on a shared machine vary. These trials cannot certify a mechanical array or establish that a person cannot see the difference.

#### Testing narrower columns

I tested the two-interval recommendations for a 1 TB cube on smaller, fully written synthetic volumes. The measured jumps each used direct reads into mapped OpenGL buffers on **two NVMe devices** with simulated service times. The GPU was an NVIDIA L4. XY used 6144 × 4096 × 512 and three panels used 2304³. The screen was 1920 × 1080. Percentages specify maximum simulated head travel for the 1 TB layout. They do not describe physical file placement on the test machine.

Each row combines four workloads of 500 jumps each. Times are in milliseconds. **Max + display** adds two 240 Hz intervals (8.33 ms) to the maximum time through GPU completion. The RAM column is the median for the same cameras and bytes staged in CPU RAM before rendering. Each of the 12,000 storage jumps stayed below 30 ms with this display allowance.

|    RPM | Travel | Drives          | Band × tile | Median |   p95 | Max + display |  RAM |
| -----: | -----: | --------------- | ----------: | -----: | ----: | ------------: | ---: |
| 15,000 |   Full | 7 XY            |    246 × 82 |  12.63 | 15.52 |         25.38 | 2.37 |
| 15,000 |   Full | 9 three panels  |    370 × 74 |  12.47 | 15.53 |         28.51 | 2.66 |
| 15,000 |  18.2% | 7 XY            |    246 × 82 |  10.94 | 14.26 |         28.06 | 2.27 |
| 15,000 |  42.4% | 9 three panels  |    370 × 74 |  11.42 | 14.36 |         27.17 | 2.62 |
|  7,200 |  0.58% | 11 XY           |    148 × 74 |  15.04 | 17.55 |         29.24 | 2.40 |
|  7,200 |  1.28% | 15 three panels |    188 × 94 |  14.46 | 16.52 |         26.28 | 2.70 |

An additional stress test forced every drive to wait the longest simulated seek in the specified span and a full revolution, then transfer at the slowest modeled rate. It maximized the number of reads near a scale change. **13 of 3,000 jumps missed 30 ms** with the same display allowance. The margins are small and vary with system load. Even favorable tests leave a gap between storage and RAM.

|    RPM | Travel | Drives          | Max + display | Misses out of 500 |
| -----: | -----: | --------------- | ------------: | ----------------: |
| 15,000 |   Full | 7 XY            |         31.23 |                 9 |
| 15,000 |   Full | 9 three panels  |         29.60 |                 0 |
| 15,000 |  18.2% | 7 XY            |         32.68 |                 2 |
| 15,000 |  42.4% | 9 three panels  |         28.52 |                 0 |
|  7,200 |  0.58% | 11 XY           |         31.43 |                 2 |
|  7,200 |  1.28% | 15 three panels |        29.993 |                 0 |

The 15,000 storage jumps and their RAM replays passed 8,100,000 pixel checks. Storage counters matched 47,543,943,168 bytes. There were 1,022 guard reads, zero known splits and at most one read per stripe. A separate check of the packer used `tests/hdd/verify_demo.py --count 512 --direct` on each volume.

**Allow for GPU contention.** I repeated the near-transition test while the shared GPU was busy. The 15,000 RPM runs used full travel and the 7,200 RPM runs used the limited spans above. Each of the four layouts had 300 jumps with variable seek and rotation delays and 300 with maximum delays. All 2,400 used one read per active drive and passed their RAM comparisons. With both display intervals, **7 of 1,200** variable-delay jumps and **128 of 1,200** maximum-delay jumps missed 30 ms. The worst total was 37.08 ms. On the seven-drive layout the measured viewer overhead reached 10.92 ms, well above the planner's 7 ms default. Measure with your usual workload running before sizing the array.

To reproduce the first row, create an XY demo with `--size 6144x4096x512 --views xy --grid 1x7 --block fullx246 --tile 82`, put the stripe files on separate disks, then run

```sh
python -m hdd guard PACK --read-bytes 671744 --verify
python -m hdd benchmark PACK --direct --mapped --engine aio --verify --compare-ram \
  --suite --count 500 --seed 518 --screen 1920x1080 --refresh-hz 240 --include-scanout \
  --simulate 15k --output suite.json
python -m hdd benchmark PACK --direct --mapped --engine aio --verify --compare-ram \
  --max-reads --zoom 1.3635 --count 500 --seed 518 --screen 1920x1080 --refresh-hz 240 \
  --include-scanout --simulate 15k-worst --output stress.json
```

For the limited-travel trials add `--stroke-percent` with the number in the travel column. Use `7200` and `7200-worst` for the last two rows. Adjust the band height, tile width, drive count, orientation and guard size for each layout. Use the planner's maximum read size for the guards. Omit all simulation options on physical hardware.

#### Reserving more time for the viewer

A 7 ms budget for software leaves little room for a busy GPU, input delivery or other work. I reran the planner with **12 ms for the viewer and other delays**, the same 240 Hz display allowance, and a dedicated portion of each 15,000 RPM drive. These estimates require a contiguous region with no other I/O. The example uses the [short-stroke approximation](#short-stroke-estimates-for-high-capacity-drives) with 0.6 ms minimum seek and 7 ms full travel. Check the actual span and timing on each drive.

| View         | Drives | Layout                                  | Fullest file for a 1 TB cube | Assumed span |  Modeled |
| ------------ | -----: | --------------------------------------- | ---------------------------: | -----------: | -------: |
| XY           |      9 | `--grid 1x9 --block fullx188 --tile 94` |                    127.03 GB |       14.12% | 29.81 ms |
| Three panels |     15 | `--grid 1x5 --block fullx188 --tile 94` |                    228.65 GB |       25.41% | 29.45 ms |

```sh
node hdd/plan.mjs --size 10000x10000x10000 --near-seek-ms 0.6 --software-ms 12 --optimize
node hdd/plan.mjs --size 10000x10000x10000 --near-seek-ms 0.6 --software-ms 12 --optimize \
  --panel 960x540 --views xy,xz,yz
```

I compared full and limited head travel on a busy shared GPU. The tests used the same smaller synthetic volume sizes, two NVMe devices, Linux direct reads into OpenGL buffers, RAM replays and pixel checks as above. Each row includes a four-workload test of 1,000 jumps with variable simulated 15,000 RPM delays. It also includes 500 peak-read jumps forcing the longest modeled seek and a full rotation on every drive. The two travel settings used matching camera sequences for each layout. The shared GPU's median utilization ranged from 84% to 93% across the 16 runs. It varied during the comparison.

The cells show **misses of 30 ms** after adding two 240 Hz intervals. The last column is the maximum over all 1,500 jumps for that travel setting including both intervals.

| View         | Drives | Travel | Four workloads | Maximum delay | Max with display |
| ------------ | -----: | -----: | -------------: | ------------: | ---------------: |
| XY           |      7 |   Full |              1 |            67 |         32.62 ms |
| XY           |      7 | 18.16% |              0 |             0 |         28.71 ms |
| XY           |      9 |   Full |              2 |             8 |         31.33 ms |
| XY           |      9 | 14.12% |              0 |             0 |         28.19 ms |
| Three panels |      9 |   Full |              0 |             8 |         32.75 ms |
| Three panels |      9 | 42.37% |              0 |             1 |         30.03 ms |
| Three panels |     15 |   Full |              2 |             0 |         31.47 ms |
| Three panels |     15 | 25.41% |              0 |             0 |         27.35 ms |

Of 12,000 jumps, 89 missed with the 240 Hz allowance. All met the deadline with two 360 Hz intervals. This recalculation changes the modeled display budget without changing the time taken by the GPU. The pixel checks covered 6,480,000 samples including the RAM replays. Storage counters matched 40,343,576,576 bytes. There were 830 guard reads and no known splits.

**Longer stress run.** I repeated the two proposed short-travel layouts with a fresh seed, 2,500 jumps per workload and the maximum simulated drive delay on every jump. The display column includes two 240 Hz intervals. The other times are in milliseconds through GPU completion, ahead of the display. The shared GPU's median utilization was 90% during XY and 85% during three panels.

| View                    | Median |   p95 | p99.9 |   Max | Max + display | Under 30 ms with display | RAM median |
| ----------------------- | -----: | ----: | ----: | ----: | ------------: | -----------------------: | ---------: |
| 9 drives, XY            |  12.39 | 15.85 | 20.00 | 24.44 |         32.77 |           9,999 / 10,000 |       2.29 |
| 15 drives, three panels |  13.10 | 16.42 | 20.60 | 27.69 |         36.02 |           9,993 / 10,000 |       3.15 |

The XY miss came from alternating distant positions. Three panels missed twice at mixed zooms, four times at peak reads and once at distant positions. Both sweeps around scale changes stayed within budget. Charging two 360 Hz intervals instead leaves two misses, both with three panels. The median difference from the matching RAM frame was 9.65 ms for XY and 9.69 ms for three panels. The data show measurable delays. Use [the blind test](#can-you-tell-disk-from-ram) to judge how they feel on your machine.

All 20,000 jumps issued real direct reads, one per active stripe, with 1,002 guard reads and no known splits. The kernel counted 54,850,564,096 bytes, matching the requests. Disk and RAM frames passed 10,800,000 pixel checks. Viewer overhead reached 15.03 ms for XY and 18.64 ms for three panels. Queueing and GPU completion can exceed the software allowance even when all modeled drives finish on time. Increasing the drive count alone cannot eliminate these delays. Neither the physical disk motion nor the screen's light output was measured.

For the nine-drive XY case use the smaller XY volume above with the new grid, band height and tile size. For three panels use the 2304³ volume, its corresponding grid, a guard size of 270336 and a travel limit of 25.41. The target check exits with an error if even one frame misses.

```sh
python -m hdd guard PACK --read-bytes 520192 --verify
python -m hdd benchmark PACK --engine aio --direct --mapped --verify --compare-ram \
  --suite --count 2500 --seed 168018 --screen 1920x1080 \
  --refresh-hz 240 --include-scanout --target-ms 30 --require-target \
  --simulate 15k-worst --stroke-percent 14.12 --output long-run.json
```

#### Combined workload results

I ran this command on two test packs with `--mapped --simulate 15k` in place of the two `--require` flags. The seven-stripe XY pack was 10,000 × 10,000 × 192. The nine-stripe three-view pack was 3,456³. Each used direct reads split across two NVMe devices and an NVIDIA L4 at 1920 × 1080. The disk model varies seek distance, rotation and transfer rate. **Peak reads** here describes the number of visible blocks. The [full-stroke tests](#limiting-travel-on-the-15000-rpm-drives) also maximize mechanical delay.

Each cell below gives **p95 / maximum** in ms through GPU completion. The last column counts misses out of all 4,000 jumps when adding a 240 Hz interval.

| Logical drives  |         Mixed |    Peak reads | Alternating ends | Scale changes | ≥30 ms with refresh |
| --------------- | ------------: | ------------: | ---------------: | ------------: | ------------------: |
| 7, XY           | 17.96 / 24.50 | 18.00 / 21.62 |    18.93 / 25.93 | 17.12 / 21.76 |                   1 |
| 9, three panels | 17.56 / 23.90 | 17.27 / 21.41 |    18.86 / 25.05 | 17.34 / 21.74 |                   0 |

Across the two runs **8,000 of 8,000** finished on the GPU under 30 ms. Adding the display interval put the slowest XY jump at 30.10 ms. Median and p95 were 14.05 and 18.12 ms for XY and 14.03 and 18.04 ms for three panels. The tests covered all eight and six levels respectively. No drive served more than one read per jump. Kernel counters matched 26,933,653,504 requested bytes, including 492 guard reads. No reads crossed known allocation breaks and all 2,160,000 pixel checks passed. Other runs on the same hardware missed 30 ms before refresh. See [Larger than RAM](#larger-than-ram) for the longer trials and slowest jumps.

I also recalculated the same jumps with **two** intervals, one each for the wait and scanout. These are modeled misses out of 4,000 per layout. Changing the display allowance reuses the same GPU timings. Neither the input device nor a physical screen was tested.

| Refresh | Allowance | XY ≥30 ms | Three panels ≥30 ms |
| ------: | --------: | --------: | ------------------: |
|  144 Hz |  13.89 ms |     1,082 |                 604 |
|  240 Hz |   8.33 ms |        12 |                   9 |
|  360 Hz |   5.56 ms |         3 |                   2 |
|  480 Hz |   4.17 ms |         1 |                   0 |

At 240 Hz the two-interval maxima were 34.27 ms and 33.38 ms. A **35 ms** budget would cover all 8,000 of these jumps. It would still miss two of the 10,000 jumps in the [two-device three-panel test](#nine-stripes-on-two-storage-devices), where the maximum with two intervals was 46.06 ms.

#### Same jumps from storage and RAM

I repeated all four workloads on the same two packs, with a CPU RAM replay of each frame. The first condition lets seeks cover the drive. In the second I limited travel to the rounded-up share of each 0.9 TB drive needed by the **1 TB planning example**. The simulator places that range toward the slower end of the drive. The actual files occupied 21.95 GB and 141.54 GB across two NVMe devices. Those files provided image data, with Linux direct I/O on every primary jump. The drive model supplies the minimum service time. Neither physical head travel nor a 1 TB pack was measured.

Each row represents 4,000 jumps that required storage reads and 4,000 RAM replays. Times are in ms. The difference is the median of the individual paired differences. The last column includes **two** 240 Hz intervals. Other columns stop at GPU completion.

| Layout         | Travel | Storage median |   p95 |   Max | RAM median | Difference | ≥30 ms with display |
| -------------- | -----: | -------------: | ----: | ----: | ---------: | ---------: | ------------------: |
| 7 XY           |   Full |          13.60 | 17.96 | 23.41 |       2.77 |      10.35 |                   6 |
| 7 XY           |  18.2% |          11.12 | 13.67 | 19.73 |       2.35 |       8.22 |                   0 |
| 9 three panels |   Full |          12.60 | 15.15 | 18.16 |       2.83 |       9.55 |                   0 |
| 9 three panels |  42.4% |          11.29 | 13.60 | 16.24 |       2.81 |       8.21 |                   0 |

The 16,000 storage frames and their replays passed 8,640,000 pixel checks. Kernel counters matched all 53,867,307,008 bytes requested. The cameras, read sizes and stripe counts matched the original runs. I also recalculated the mechanical delay from the camera positions, pack geometry, seeded rotations and transfer rates for each jump. The full-span three-panel trial had zero misses with two intervals here and nine without RAM replays in the earlier trial. Replaying each view changes the pacing of the jumps. Use the test without replays to check the deadline and the paired test to assess how much time the storage adds.

The two limited-travel runs had maxima of **28.07 ms and 24.57 ms** with the display allowance. These were variable seeks and random rotational waits. When I instead charged the maximum limited seek and a full rotation on every [peak jump](#limiting-travel-on-the-15000-rpm-drives), the same display allowance put 4 of 500 XY jumps and 2 of 500 three-panel jumps over budget. Even a successful trial cannot guarantee a deadline. Viewer and RAM times also varied between runs.

For a sizing check, choose **Add one interval for scanout**, **Estimate short stroking** and a 0.6 ms minimum seek. In the standalone calculator choose **Use measured viewer time** and **Use max** with each limited-travel file. For a 10,000³ volume, the observed viewer budgets of 10.2 ms and 9.6 ms yield seven drives at 29.31 ms and nine at 29.53 ms respectively. This reuses the same sample for calibration. Validate independently with new positions on the actual array.

To repeat the limited-travel tests, substitute the matching pack and percentage. For the full-span condition omit `--stroke-percent`. On real drives omit both simulation flags, verify the file span with [audit](#check-physical-placement-on-linux) and add `--require-hdd --require-target`.

```sh
python -m hdd benchmark PACK --direct --mapped --engine aio --verify \
  --suite --seed 518 --count 1000 --screen 1920x1080 --compare-ram \
  --refresh-hz 240 --include-scanout --target-ms 30 \
  --simulate 15k --stroke-percent 18.2 --output xy-paired.json
```

### Inspect recorded jumps

Open **latency.html** from the portable zip. Choose **Add measurements** and select one or more JSON files from the native GPU or browser benchmarks. The first file sets the deadline, refresh rate and display allowance where recorded. The same controls apply to all files in the comparison. If you select a trial with different recorded settings, **Apply this run’s settings to all runs** restores that trial’s deadline and display allowance across the table. Select **GPU only**, **Wait for refresh** (one interval) or **Wait + scanout** (two intervals). Enter the actual refresh rate to recompute percentiles and misses. A browser cache hit is distinct from a paired CPU RAM replay. **Save report** creates an offline copy containing filenames, setup descriptions and timings. It omits image data, paths and jump coordinates. Review filenames and hardware descriptions before sharing.

When the comparison includes display time, the report computes the lowest whole refresh rate that would put every recorded jump with reads below the deadline. For example, a 20 ms GPU time plus two intervals at 200 Hz takes exactly 30 ms, which counts as a miss. At 201 Hz it fits. If a jump already took at least the full deadline before refresh, the report says so. This calculation holds software times constant and models only the display allowance. Use [live timing](#time-live-jumps-on-a-real-screen) to check actual presentation.

Open **Slowest jump with reads** to inspect cumulative times from one jump. Find the same one-based row in the original JSON, including any earlier cache hits in the numbering. The local renderer reports dispatch, delivery of the final read, draw submission and GPU completion. The browser records the last texture upload in place of disk dispatch and delivery. The report subtracts the busiest drive’s service time from GPU completion time. It then subtracts this remaining overhead and the display allowance from your target to show the drive budget under the same conditions. Read completion, rendering and scheduling can overlap. See [array examples](array-examples.md) for comparisons with preloaded RAM.

Expand **Jumps by pyramid level** on a mixed-scale run to see slow jumps at each resolution. Level 0 is the original image. Each coarser level covers twice the distance per voxel. This breakdown includes only jumps requiring reads. The p99.9 column uses nearest rank and equals the maximum for fewer than 1,000 observations. Review the number of misses and the maximum as well.

To build the tool separately, run `python3 hdd/bundle.py --latency-only latency.html` after `npm ci`. Run `node tests/hdd/latency.mjs latency.html` with Playwright Chromium installed to exercise import, comparison, saving and reopening.

### Test the addresses of a large volume

The [address test](../tests/hdd/address_test.py) exercises the **actual layout, file lengths and byte offsets** of a large plan on a machine too small to store the whole image. It generates a specific camera sequence and writes only the byte ranges that will be read. The contents are synthetic grayscale bytes. The program checks the planned read sizes, verifies there are no holes in the requested ranges, counts direct storage I/O and checks GPU pixels against the bytes from each read. It deletes the temporary files when finished.

This is a software scaling test. The rest of each file is sparse. It cannot establish physical placement, head travel, achievable throughput on a real array or support for other positions in those temporary files. The timing report labels such a run **Sparse address test**. For hardware measurements use [a trial on real files](#test-a-layout-before-packing) or [the final pack](#check-an-actual-array-in-one-run).

For example, try three views of a 1 mm cube at 20 nm (50,000³, 125 TB raw). Use Linux with EGL, libaio, mapped buffers and one or more scratch directories on filesystems supporting sparse files, `SEEK_HOLE` and direct reads. The test accepts one copy and the standard 15,000 or 7,200 RPM profiles. It simulates maximum seek, rotation and transfer delays over the planned span. Use a new JSON output name for each run.

```bash
node hdd/plan.mjs --size 50000x50000x50000 --views xy,xz,yz --panel 960x540 \
  --optimize --read-limit 15 --json > large-plan.json
PYTHONPATH=. python tests/hdd/address_test.py large-plan.json \
  --count 250 --seed 6548 --scratch /tmp --output addresses.json
```

This runs 1,000 jumps across four workloads. The test needs about 3 GB of temporary data plus filesystem overhead for this example. The file descriptor limit must accommodate one file per logical spindle and the viewer. Increase the limit as needed on larger arrays.

I tested the example on two NVMe devices with an NVIDIA L4 under load. The table compares two trials per layout, each with 1,000 jumps. The second pass used seed 6789 and reversed the order of the layouts. Median GPU utilization ranged from 85% to 87%. All plans had 477 logical drives for capacity. The peak reads column is the most reads issued for one jump, across all three panels. Times include GPU completion. The last two columns include two 240 Hz intervals as well.

| Version                                                                 | Band × tile | Peak reads | Mapped frames |   Median |      p95 | Max + display | Misses out of 2,000 |
| ----------------------------------------------------------------------- | ----------: | ---------: | ------------: | -------: | -------: | ------------: | ------------------: |
| [32-slot limit](https://github.com/boergens/neuroglancer/tree/56ac0358) |     64 × 64 |         39 |           701 | 17.09 ms | 21.00 ms |      38.36 ms |                  63 |
| [Byte limit](https://github.com/boergens/neuroglancer/tree/aad61201)    |     64 × 64 |         39 |         2,000 | 16.21 ms | 19.85 ms |      32.93 ms |                  21 |
| Byte limit                                                              |    188 × 94 |         15 |         2,000 | 16.45 ms | 19.72 ms |      30.39 ms |                   4 |
| Byte limit                                                              |    370 × 74 |          9 |         2,000 | 17.50 ms | 20.81 ms |      32.82 ms |                  28 |

All 8,000 frames passed their pixel checks. The kernel counted 22,361,014,272 bytes, exactly the scheduled amount. The image, paired RAM and available resident redraws passed 9,193,905 sampled pixel checks. The 15-read layout gave the fewest misses in this comparison. It used about 2.82 GB of written test ranges per trial across files with a combined logical size of 428.61 TB. Its median paired delay above CPU RAM was 12.59 ms. More concurrent reads shortened transfers but cost extra time to schedule and draw. Change or remove `--read-limit` to see that tradeoff on your hardware.

#### Hundreds of simultaneous reads

On a layout with many small blocks the viewer can spend more time scheduling reads and drawing rectangles than the planner allows. With `--mapped` the fullscreen renderer can now put multiple page-aligned destinations in a single OpenGL buffer. For more than 32 visible regions it draws up to 64 rectangles per call when the shared allocation fits. It still waits for every visible region before presenting the frame.

I compared separate draws with grouped draws on a 1 mm cube using the sparse test above, two seeds (52418 and 13221), 72 jumps per workload and 312 logical drives. Both versions read at most 245 regions in these trials. Grouping reduced median time to GPU completion from 24.08 to 21.32 ms and p95 from 30.21 to 26.10 ms. With two 240 Hz display intervals the number missing 30 ms fell from 451 to 258 out of 576. The renderer also caches stripe row sizes and skips redundant tile calculations for single-tile blocks.

I then tested the current renderer with seed 41213 and 125 jumps per workload. These are sparse 50,000³ files, three 960 × 540 panels and the same two NVMe devices. Median L4 utilization was 82–85%. The first eight rows use `--profile 7200 --near-seek-ms 1`, 18 TB per logical drive. Each row uses a fresh plan with its own `--refresh-hz` and optional `--read-limit`. The last row uses full travel and 0.9 TB per drive. Every plan assumes 7 ms of viewer time. The p95 column ends at GPU completion. The last two columns add two display intervals.

|    RPM |  Hz | Read limit | Drives | Peak reads |      p95 | Max + display | Misses out of 500 |
| -----: | --: | ---------: | -----: | ---------: | -------: | ------------: | ----------------: |
|  7,200 | 240 |       none |    312 |        245 | 26.33 ms |      38.10 ms |               262 |
|  7,200 | 240 |         39 |    348 |         39 | 22.88 ms |      34.61 ms |                75 |
|  7,200 | 240 |         21 |    525 |         21 | 22.76 ms |      33.08 ms |                97 |
|  7,200 | 240 |         15 |    861 |         15 | 22.79 ms |      35.86 ms |                70 |
|  7,200 | 360 |       none |    126 |        105 | 25.59 ms |      36.95 ms |                78 |
|  7,200 | 360 |         39 |    132 |         39 | 25.19 ms |      36.94 ms |                63 |
|  7,200 | 360 |         21 |    168 |         21 | 24.99 ms |      33.30 ms |                47 |
|  7,200 | 360 |         15 |    219 |         15 | 24.58 ms |      33.69 ms |                30 |
| 15,000 | 240 |       none |    477 |         39 | 18.92 ms |      29.13 ms |                 0 |

All 4,500 jumps passed the image checks, including the paired RAM and resident redraws (5,467,500 sampled pixels). The kernel counted 12,253,286,400 bytes, exactly the requested total. The 7,200 RPM estimates in this example leave almost no slack. Viewer time alone reached 12.07 ms at p95 for the 312-drive layout. Increasing the count without measuring the viewer can still leave many misses. A pass in a 500-jump simulation also cannot establish a worst-case bound on real hardware.

### How much margin do extra drives give?

I tested the four band layouts above on a shared Linux host with one **NVMe** device, direct reads, simulated 15,000 RPM drive timings and an NVIDIA L4. XY used a 6144 × 4096 × 384 image, the three-view tests used 2304³ and both used a 1920 × 1080 offscreen target. Each row has 1,000 jumps. The mixed runs include edges and all scales. Peak runs force full seeks, full revolutions and inner-track speeds on **every** logical drive for each jump just below a scale change. Each drive issued at most one read per jump.

All times are milliseconds to GPU completion. The RAM column replays the same camera and bytes from system memory and includes GPU upload. The last column adds a modeled 4.17 ms to each disk-backed jump. No monitor was attached.

| Logical drives | Test  | Median |   p95 | Maximum | RAM p95 | ≥30 ms | ≥30 ms with refresh |
| -------------: | ----- | -----: | ----: | ------: | ------: | -----: | ------------------: |
|           4 XY | Mixed |  13.33 | 17.82 |   25.81 |    4.91 |      0 |                   0 |
|           7 XY | Mixed |  12.52 | 16.64 |   22.89 |    5.80 |      0 |                   0 |
|           4 XY | Peak  |  22.19 | 26.95 |   40.91 |    7.08 |     10 |                 100 |
|           7 XY | Peak  |  20.08 | 23.66 |   57.27 |    6.63 |      2 |                  11 |
|   6 three-view | Mixed |  13.97 | 19.24 |   36.27 |    7.64 |      1 |                   3 |
|   9 three-view | Mixed |  12.86 | 16.80 |   22.57 |    5.53 |      0 |                   0 |
|   6 three-view | Peak  |  22.34 | 27.12 |   76.19 |    8.26 |      8 |                  90 |
|   9 three-view | Peak  |  18.07 | 21.05 |   31.45 |    5.34 |      1 |                   4 |

Seven and nine drives reduced the frequency of misses at peak load. The largest outlier for XY still occurred on seven drives. In mixed workloads these layouts added a median of 9.80 and 9.78 ms respectively over their paired RAM replays. The model sets a minimum service time and cannot predict firmware retries or scheduling outliers. Process storage counters covered the 29.90 GB requested. All 6,480,000 sample comparisons across disk, RAM and GPU-resident draws matched.

```sh
python -m hdd demo build/band4 --size 6144x4096x384 --views xy --grid 1x4 --block fullx512 --tile 128
python -m hdd demo build/band7 --size 6144x4096x384 --views xy --grid 1x7 --block fullx256 --tile 128
python -m hdd demo build/band6 --size 2304x2304x2304 --grid 1x2 --block fullx768 --tile 128
python -m hdd demo build/band9 --size 2304x2304x2304 --grid 1x3 --block fullx384 --tile 128
run_band() {
  python -m hdd benchmark "$@" --direct --engine aio --seed 518 --count 1000 \
    --verify --refresh-hz 240 --compare-ram --compare-resident
}
for pack in build/band4 build/band7 build/band6 build/band9; do
  run_band "$pack" --simulate 15k
  run_band "$pack" --simulate 15k-worst --max-reads --zoom 1.3635
done
PYTHONPATH=. python tests/hdd/verify_demo.py --direct build/band4 build/band7 build/band6 build/band9
```

The last command independently computes the expected demo pattern and box averages, including clipped edges. It reads sample tiles from every orientation, scale and copy. Across these layouts and a fifth with 256-wide columns, all 7,168 sampled tiles (283,628,800 bytes) matched.

I also tried narrower bands with the same benchmark and contiguous copies around allocation breaks. For XY, 13 drives (`--grid 1x13 --block fullx128 --tile 128`) gave p95 of 16.85 ms mixed and 22.79 ms peak. The worst jump took 78.90 ms. For three sections, 12 drives (`--grid 1x4 --block fullx256 --tile 128`) gave 17.06 ms mixed and 23.45 ms peak, with a worst jump of 51.28 ms. At peak load the two configurations missed 30 ms on 6 and 4 of 1,000 jumps respectively, rising to 12 and 17 with one refresh. All 3,200 independently sampled tiles matched. More spindles shorten transfers but cannot eliminate other sources of variation.

### What changes at 4K?

I ran 500 jumps per cell at 3840 × 2160 on the same shared NVIDIA L4. The drives below are logical files on one NVMe per test, with direct reads and 15,000 RPM delays. Each XY image was 6144 × 4096 × 384. Three sections used 2816³ and panels of 1920 × 1080. Both paths used the same jumps. Peak tests force maximum modeled head travel and rotation just below the first scale change.

| View  | Drives | Band height | Mixed p95, standard / mapped | Peak p95, standard / mapped | Peak misses, standard / mapped | Peak misses with 240 Hz, standard / mapped |
| ----- | -----: | ----------: | ---------------------------: | --------------------------: | -----------------------------: | -----------------------------------------: |
| XY    |     13 |         256 |             24.72 / 24.52 ms |            41.33 / 33.68 ms |                      316 / 102 |                                  438 / 393 |
| XY    |     25 |         128 |             22.39 / 23.48 ms |            39.23 / 29.88 ms |                       230 / 25 |                                  369 / 182 |
| Three |     12 |         512 |             23.82 / 24.58 ms |            40.37 / 34.11 ms |                      305 / 106 |                                  441 / 345 |
| Three |     21 |         256 |             19.43 / 22.84 ms |            33.96 / 29.28 ms |                        87 / 18 |                                  333 / 106 |

**None of the tested 4K layouts met 30 ms on every peak jump.** Mapped reads reduced the peak p95 on this GPU. At 25 drives for XY and 21 drives for three sections, all 500 mapped mixed jumps per configuration finished before 30 ms. Adding one modeled 240 Hz interval produced 5 and 4 mixed misses. At peak load the measured viewer p95 alone was 15.6 and 14.8 ms respectively, well above the 7 ms sizing assumption. The CPU RAM replays had peak p95 of 20.1 and 16.8 ms. Measure both paths on the intended system. A faster display and more spindles cannot make up for an arbitrarily slow renderer.

The native peak test touched 24 of 25 stripes in the smallest XY bands. The planner includes the full pixel footprint at arbitrary origins while the renderer looks up pixel centers. Each stripe handled at most one read in every test. The 8,000 jumps requested 84,672,348,160 bytes, covered by kernel counters. Guard copies served 212 reads and none crossed a known allocation break. All 4,320,000 sampled pixels across disk and RAM draws matched. An independent check covered 6,400 tiles (174,577,408 bytes).

To reproduce one configuration, run the commands below. For 13 XY drives, use `--grid 1x13 --block fullx256` and 1,380,352 guard bytes per read. For three views, omit `--views xy`, use `--size 2816x2816x2816` and select `--grid 1x4 --block fullx512` with 1,441,792 bytes or `--grid 1x7 --block fullx256` with 720,896 bytes.

```sh
python -m hdd demo build/screen25 --size 6144x4096x384 --views xy --grid 1x25 --block fullx128 --tile 128
python -m hdd guard build/screen25 --read-bytes 692224 --verify
test_display() {
  python -m hdd benchmark build/screen25 --screen 3840x2160 --count 500 --direct --engine aio \
    --seed 518 --compare-ram --verify --refresh-hz 240 "$@"
}
test_display --simulate 15k
test_display --simulate 15k --mapped
test_display --simulate 15k-worst --max-reads --zoom 1.3635
test_display --simulate 15k-worst --max-reads --zoom 1.3635 --mapped
```

#### 4K on two storage devices

I repeated both mapped tests after adding the buffer fence, this time alternating the logical stripes between two local NVMe devices. Each row covers 500 jumps with the same cameras as above. The last column adds one 240 Hz interval. The storage assumptions still simulate 15,000 RPM drives.

| Layout                   | Workload | Median |   p95 |   Max | CPU RAM p95 | ≥30 ms | ≥30 ms with 240 Hz |
| ------------------------ | -------- | -----: | ----: | ----: | ----------: | -----: | -----------------: |
| XY, 25 stripes           | Mixed    |  14.95 | 20.73 | 26.29 |       11.45 |      0 |                  1 |
| XY, 25 stripes           | Peak     |  23.55 | 27.50 | 40.13 |       15.81 |      6 |                 87 |
| Three panels, 21 stripes | Mixed    |  15.48 | 20.91 | 27.78 |        9.50 |      0 |                  2 |
| Three panels, 21 stripes | Peak     |  23.10 | 26.78 | 35.74 |       16.30 |      3 |                 55 |

Peak viewer p95 fell to 13.22 ms for XY and 12.34 ms for three sections. Both exceed the 7 ms sizing assumption. Hardware sharing, placement and the code change could all affect the results. No stripe served more than one read per jump. Kernel counters matched all 20,233,895,936 requested bytes. There were 418 guard reads, zero known splits and zero read errors. All 1,080,000 pixel checks passed. An independent check matched 3,200 tiles (64,537,344 bytes).

I also checked the effect of the work between timed frames, repeating the 500 peak cameras in each configuration. Skipping both RAM replay and pixel verification gave p95 of 27.85 ms for XY and 26.27 ms for three panels. With one 240 Hz interval, 82 and 37 jumps missed. With verification alone p95 was 27.03 and 27.02 ms, with 92 and 61 misses. Omitting verification cannot account for the remaining gap. Each pair requested exactly the same bytes as the corresponding peak run above.

#### Limiting travel on the 15,000 RPM drives

For the 1 TB example, the recommended arrays leave enough space to try placing each stripe in a limited span. I simulated that possibility with a 0.6 ms minimum seek and the [short-stroke approximation](#short-stroke-estimates-for-high-capacity-drives). In each test the heads travel the entire assumed span and wait a full revolution. The transfer rate stays at 210 MB/s.

The table compares 500 matching peak jumps per condition with mapped reads and CPU RAM replays. Times are in ms. The travel column rounds up the fraction of 0.9 TB occupied by the fullest stripe for a 10,000³ image. The test data were smaller, and their actual NVMe placement did not constrain travel. For the nine-stripe baseline I used the first 500 of the 1,000 matching peak jumps.

| Screen and layout  | Stripes | Travel | Full seek p95 | Limited seek p95 | Limited seek max | Full / limited misses with 240 Hz |
| ------------------ | ------: | -----: | ------------: | ---------------: | ---------------: | --------------------------------: |
| 1080p XY           |       7 |  18.2% |         22.94 |            18.99 |            23.41 |                             3 / 0 |
| 1080p three panels |       9 |  42.4% |         21.32 |            19.66 |            22.12 |                             1 / 0 |
| 4K XY              |      25 |   5.1% |         27.50 |            22.36 |            27.87 |                            87 / 1 |
| 4K three panels    |      21 |  18.2% |         26.78 |            22.37 |            28.57 |                            55 / 2 |

All 2,000 limited-travel jumps finished below 30 ms before refresh. Their 1,080,000 pixel comparisons passed. Kernel counters matched all 20,599,422,976 bytes. There were 413 guard reads and no known splits. Use the same 15,000 RPM peak commands with `--count 500 --stroke-percent 18.2`, substituting the percentage for the selected layout. The 1080p XY pack used `--size 10000x10000x192 --views xy --grid 1x7 --block fullx256 --tile 128` with seven logical files spread across two NVMe devices. Its eight levels occupied 21.95 GB. An independent check of 2,048 tiles matched 47,528,945 bytes.

These results depend on a mechanical model. Actual file spans, seek times and firmware behavior matter. On the test system even a real NVMe read could take longer than the simulated deadline. Test the entire proposed span with `probe`, check the physical placement with `audit`, and repeat the benchmark on the packed array.

### How sensitive is 7,200 RPM performance to seek distance?

I ran 500 jumps per condition on the same two band packs with the same GPU test and `--compare-ram`. The only changes were the 7,200 RPM profiles and simulated seek ranges. The short ranges use the **1 TB planning example's** occupied fractions rounded up, independent of the smaller benchmark files' actual placement. The option `--stroke-percent` scales the simulated radial distance and keeps the slow end of the transfer range. The peak test forces the entire specified travel, one full revolution and 108 MB/s. All 2,160,000 disk and RAM pixel checks matched.

| Drives       | Travel | Mixed p95 | Mixed ≥30 ms | Peak p95 | Peak maximum | Peak ≥30 ms | Peak ≥30 ms with refresh |
| ------------ | ------ | --------: | -----------: | -------: | -----------: | ----------: | -----------------------: |
| 7 XY         | Full   |     29.71 |           20 |    40.16 |        55.13 |         500 |                      500 |
| 7 XY         | 0.91%  |     20.56 |            0 |    25.46 |        31.79 |           1 |                       22 |
| 9 three-view | Full   |     31.11 |           45 |    41.14 |        50.97 |         500 |                      500 |
| 9 three-view | 2.12%  |     19.69 |            0 |    23.95 |        34.98 |           1 |                        7 |

To repeat these tests use the commands below. Omit `--stroke-percent` for full travel. For XY use `build/band7` and `0.91`. On real drives omit both `--simulate` and `--stroke-percent`.

```sh
python -m hdd benchmark build/band9 --direct --engine aio --verify --seed 518 \
  --refresh-hz 240 --count 500 --compare-ram --simulate 7200 --stroke-percent 2.12
python -m hdd benchmark build/band9 --direct --engine aio --verify --seed 518 \
  --refresh-hz 240 --count 500 --compare-ram --simulate 7200-worst --stroke-percent 2.12 \
  --max-reads --zoom 1.3635
```

### Square blocks

These tests used one **NVMe** device with Linux direct I/O, a simulated service floor per logical drive, an NVIDIA L4, seed 518 and a 1920 × 1080 offscreen target. Each three-view run used the same synthetic 2304³ volume. The 18-drive layout used 768-side blocks with 256-side tiles. The 12-drive layout used 1408-side blocks with 128-side tiles. Both layouts read the same positions in the mixed test. At peak load each layout used its own worst-aligned positions.

```sh
python -m hdd demo build/triple --size 2304x2304x2304 --grid 3x2 --block 768
python -m hdd demo build/dozen --size 2304x2304x2304 --grid 2x2 --block 1408 --tile 128
for pack in build/triple build/dozen; do
  python -m hdd benchmark "$pack" --direct --seed 518 --verify --simulate 15k --count 1000
  python -m hdd benchmark "$pack" --direct --seed 518 --verify --simulate 15k-worst \
    --max-reads --zoom 1.3635 --count 1000
  python -m hdd benchmark "$pack" --direct --seed 518 --verify --simulate 7200 --count 500
done
```

| Logical drives | Simulation and test | Median |   p95 |   p99 | Maximum |  ≥30 ms | ≥30 ms with one 240 Hz interval |
| -------------: | ------------------- | -----: | ----: | ----: | ------: | ------: | ------------------------------: |
|             18 | 15,000 RPM mixed    |  13.80 | 18.20 | 23.21 |   37.09 |  3/1000 |                          6/1000 |
|             12 | 15,000 RPM mixed    |  14.25 | 20.28 | 22.85 |   36.66 |  2/1000 |                          7/1000 |
|             18 | 15,000 RPM peak     |  18.05 | 22.08 | 24.76 |   38.67 |  1/1000 |                          6/1000 |
|             12 | 15,000 RPM peak     |  20.05 | 24.28 | 27.20 |   36.60 |  3/1000 |                         23/1000 |
|             18 | 7,200 RPM mixed     |  25.69 | 31.40 | 33.90 |   38.26 |  52/500 |                         245/500 |
|             12 | 7,200 RPM mixed     |  26.91 | 34.01 | 40.16 |   53.04 | 141/500 |                         291/500 |

Times are milliseconds to GPU completion. The final column adds a hypothetical 4.17 ms to each jump. No monitor latency was measured. Mixed zoom includes high magnification, full resolution, just below the first scale switch, coarser levels and edges. The peak test used every logical drive on every jump, with full modeled seeks and revolutions. The 18-drive configuration leaves more time for variation at peak load. All 2,025,000 pixel checks in these six trials passed.

A separate full-screen XY test using exact per-axis pixel addresses and `--max-reads --zoom 1.3635 --simulate 15k-worst` on the 768-side XY pack used all 15 logical drives on every jump, one read per drive. Across 1,000 jumps, the median was 18.87 ms, p95 24.07 ms and maximum 46.66 ms. Five jumps missed 30 ms. The test compared 135,000 pixels with the requested voxel values.

These figures stop **before** window presentation, compositor, refresh and scanout. The model above includes one refresh interval. At 240 Hz that consumes another 4.17 ms. A low p95 can coexist with perceptible outliers.

### Testing the smaller arrays

I tested three rectangular layouts at 1920 × 1080 on one NVMe drive using the same direct read and GPU completion test above. Each row used 1,000 mixed jumps with `--simulate 15k` and 1,000 peak jumps with `--simulate 15k-worst --max-reads --zoom 1.3635`. The XY tests used a 6144 × 4096 × 384 volume. The three-view test used 2304³. All used `--engine aio --verify --seed 518 --refresh-hz 240`. Timings are milliseconds. The final column adds one modeled refresh interval to each peak jump.

|        Logical drives | Blocks     | Tile | Mixed p95 | Peak p95 | Peak maximum | Peak ≥30 ms | Peak ≥30 ms with refresh |
| --------------------: | ---------- | ---: | --------: | -------: | -----------: | ----------: | -----------------------: |
|                  8 XY | 896 × 1536 |  128 |     18.60 |    25.79 |        38.21 |          10 |                       50 |
|                  9 XY | 1536 × 768 |  256 |     19.37 |    24.58 |        56.07 |           2 |                       29 |
| 12 across three views | 1536 × 768 |  256 |     20.00 |    24.67 |        36.67 |           9 |                       31 |

The eight-drive layout saved seven drives over the 768² layout for XY. It also left the least time for variation. In this peak workload, adding an interval for refresh pushed 5% of jumps over budget.

### Larger than RAM

**10,000 mixed jumps per layout.** I ran longer tests on the two guarded packs described below. Each pack exceeded host RAM. The runs used Linux direct I/O on local NVMe, simulated 15,000 RPM delays, an NVIDIA L4, a 1920 × 1080 window, seed 8741 and no intervening RAM replays. Every primary jump read from storage. These are separate mixed workloads on a shared host, so the difference between their results cannot be attributed to the number of drives.

| Layout                                   | Levels | Median |   p95 |   p99 | p99.9 | Maximum | ≥30 ms | ≥30 ms with 240 Hz |
| ---------------------------------------- | -----: | -----: | ----: | ----: | ----: | ------: | -----: | -----------------: |
| 7 logical drives, XY, mapped             |      8 |  13.56 | 17.78 | 18.95 | 21.89 |   23.43 |      0 |                  0 |
| 9 logical drives, three panels, standard |      6 |  13.45 | 17.27 | 19.40 | 21.52 |   28.21 |      0 |                  2 |
| 7 logical drives, XY, before fence       |      8 |  14.05 | 18.54 | 22.33 | 26.10 |   48.59 |      3 |                 12 |

Times are in ms through GPU completion. The final column adds one modeled 4.17 ms interval. With a 35 ms target and the same display allowance, the counts drop to zero, zero and two respectively. The three GPU misses in the earlier XY test occurred at full resolution. The slowest jump spent 20.87 ms reaching the point just after read submission and another 16.30 ms between frame submission and GPU completion. The slowest observed disk service on that jump was 5.21 ms. More spindles alone would leave those other delays.

In [the earlier revision](https://github.com/boergens/neuroglancer/tree/88f65ca8) the mapped path waited for a full GPU synchronization before each jump. The current renderer waits only for the last use of the mapped bytes. Both XY tests used identical cameras, zooms, read lengths, counts and simulated service delays. The p95 time through read submission went from 4.48 to 1.23 ms. Timing can also vary with host load.

Kernel counters matched the 58,589,077,504 bytes requested. No stripe had more than one read per jump. There were 1,110 guard reads and no reads across known allocation breaks. All 6,750,000 pixel comparisons passed. Each run started with a separate initialization and first image before timing. The true input-to-screen delay still needs a physical test.

```sh
python -m hdd benchmark build/wide --direct --engine aio --mapped --simulate 15k \
  --seed 8741 --count 10000 --verify --refresh-hz 240 --output build/xy-10000.json
python -m hdd benchmark build/tri --direct --engine aio --simulate 15k \
  --seed 8741 --count 10000 --verify --refresh-hz 240 --output build/tri-10000.json
```

**Seven drives with full-width bands.** I packed 12,288 × 9,216 × 1,280 synthetic 8-bit voxels into eight XY scales on one NVMe device, with seven logical stripes. The 165,663,076,352-byte pack exceeded the host's 121 GiB of RAM. Packing took 10 minutes 29 seconds and peaked at 584 MiB resident. An independent check of 4,096 tiles across all eight levels matched 98,748,416 expected bytes.

The filesystem reported 4,971 allocation breaks. `guard --read-bytes 724992 --verify` added 7.19 GB (4.34%) in 55 seconds and checked 7,167,148,032 copied bytes. The audit then passed for 724,992-byte reads and correctly failed one 4 KiB page above that size. The largest address span for image data and its guard copies was 410 GB despite each file using under 24 GB. An earlier measurement of 429 GB included the separate 4 KiB headers, which are read only at startup. This placement would invalidate the assumption that head travel equals the fraction occupied by one stripe.

These 1920 × 1080 GPU-completion tests used an NVIDIA L4, direct I/O and 1,000 jumps per row. The simulated 15,000 RPM runs use the same seed across guard configurations. All times are milliseconds. Variation between repeated runs on this shared machine prevents attributing changes in timing to the copies. The test checks which ranges the software issues. Only a physical HDD experiment can establish the benefit of avoiding a second seek.

| Condition                                | Median |   p95 | Maximum | CPU RAM p95 | ≥30 ms | ≥30 ms with 240 Hz | Guard reads |
| ---------------------------------------- | -----: | ----: | ------: | ----------: | -----: | -----------------: | ----------: |
| NVMe only, mixed                         |   3.43 |  7.35 |   16.84 |        5.83 |      0 |                  0 |           — |
| Mixed                                    |  12.66 | 16.44 |   48.95 |        6.43 |      1 |                  1 |           — |
| Alternating ends                         |  15.59 | 18.96 |   36.48 |        6.85 |      1 |                  3 |           — |
| Peak, full seek and rotation             |  19.89 | 23.22 |   46.19 |        6.68 |      4 |                 12 |           — |
| Mixed with guards                        |  12.84 | 16.77 |   28.20 |        6.41 |      0 |                  2 |          58 |
| Alternating ends with guards             |  15.57 | 18.64 |   28.79 |        6.69 |      0 |                  3 |           7 |
| Peak with guards, full seek and rotation |  19.83 | 23.02 |   31.02 |        6.62 |      1 |                 10 |         129 |
| Mapped, mixed with guards                |  13.84 | 17.56 |   25.24 |        4.89 |      0 |                  0 |          58 |
| Mapped, alternating ends with guards     |  16.70 | 20.68 |   27.02 |        6.52 |      0 |                  1 |           7 |
| Mapped, peak with guards                 |  19.37 | 22.27 |   26.41 |        6.50 |      0 |                  3 |         129 |

In the first simulated mixed run, the median paired difference over CPU RAM was **9.85 ms**. The three guarded tests with standard uploads used the extra copies 194 times, had zero reads crossing known breaks, and matched the 12,018,839,552 requested bytes in kernel storage counters. The mapped tests issued the same reads. All 2,430,000 sample comparisons across primary draws, RAM replays and redraws from the texture pool matched in the six guarded runs.

The mapped rows above predate the GPU fence change. All 3,000 finished below 30 ms before refresh. Four missed after adding a modeled 240 Hz interval. Here are the same mapped tests after that change, again with 1,000 jumps per row. The paired gap is the median extra time relative to uploading the same requested bytes from CPU RAM.

| Workload                         | Median |   p95 | Maximum | CPU RAM p95 | Paired gap | ≥30 ms | ≥30 ms with 240 Hz |
| -------------------------------- | -----: | ----: | ------: | ----------: | ---------: | -----: | -----------------: |
| Mixed                            |  13.54 | 17.66 |   21.13 |        6.46 |      10.29 |      0 |                  0 |
| Alternating ends                 |  16.06 | 19.11 |   23.54 |        6.55 |      12.17 |      0 |                  0 |
| Peak with full seek and rotation |  19.49 | 22.51 |   27.65 |        6.12 |      15.65 |      0 |                  1 |

These samples use simulated drives. A zero-miss test does not imply perceptual equivalence to RAM or a bound on future delays.

```sh
python -m hdd demo build/wide --size 12288x9216x1280 --views xy --grid 1x7 --block fullx256 --tile 128
PYTHONPATH=. python tests/hdd/verify_demo.py build/wide --count 512 --direct
python -m hdd audit build/wide --read-bytes 724992
run_wide() {
  python -m hdd benchmark build/wide --direct --engine aio --verify --count 1000 \
    --seed 518 --refresh-hz 240 --compare-ram --compare-resident "$@"
}
run_wide
run_wide --simulate 15k
run_wide --simulate 15k --alternate-ends --zoom 1.3635
run_wide --simulate 15k-worst --max-reads --zoom 1.3635
# If the audit reports breaks, create the optional copies and repeat the tests.
python -m hdd guard build/wide --read-bytes 724992 --verify
run_wide --mapped --simulate 15k
run_wide --mapped --simulate 15k --alternate-ends --zoom 1.3635
run_wide --mapped --simulate 15k-worst --max-reads --zoom 1.3635
```

The browser test on the guarded seven-file pack covered 120 mixed jumps and 120 revisits. Of 92 jumps requiring reads, GPU completion took 22.1 ms median, 44.2 ms p95 and 49.8 ms maximum. **25 of 92** missed 30 ms before refresh. The other 148 frames used cached data and took 6.3 ms median and 13.2 ms p95. There were no partial first frames. The test checked 946,094 pixels. It used `--layout xy --mixed-edges --warm --count 120 --verify --strict --refresh-hz 240`.

In a separate browser test with `--burst 30 --count 40` in place of `--warm --count 120`, each timed jump followed 30 rapid changes of position. The final image passed the checks every time. GPU completion took 35.5 ms p95 and 10 jumps missed 30 ms. Up to three reads ran on one stripe, including superseded positions. The planner assumes an idle array at the start of a jump. A seek that has already started can still delay a newer request.

**Nine drives with three simultaneous sections.** A 3,456³ synthetic image produced a 141,542,313,984-byte pack covering six levels across XY, XZ and YZ. Conversion took 5 minutes 47 seconds with 728 MiB peak resident memory. An independent check matched 71,544,192 bytes from 2,304 tiles. Guard copies at 295 filesystem breaks used another 348 MB. The pack was larger than RAM, though the original single-orientation image would have fit.

Each row represents 1,000 verified direct-I/O jumps to three 960 × 540 panels on the same GPU. All nine files were on one NVMe device with simulated 15,000 RPM delays. The peak test always charges a full seek and rotation. The last column adds one 240 Hz interval. Times are in ms.

| Path     | Workload         | Median |   p95 | Maximum | CPU RAM p95 | ≥30 ms | ≥30 ms with 240 Hz |
| -------- | ---------------- | -----: | ----: | ------: | ----------: | -----: | -----------------: |
| Standard | Mixed            |  13.00 | 16.87 |   40.55 |        6.44 |      1 |                  2 |
| Standard | Alternating ends |  14.95 | 18.99 |   28.04 |        7.14 |      0 |                  1 |
| Standard | Peak             |  19.48 | 23.66 |   34.88 |        7.41 |      2 |                 19 |
| Mapped   | Mixed            |  14.40 | 20.02 |   35.64 |        7.51 |      2 |                  3 |
| Mapped   | Alternating ends |  16.29 | 20.86 |   29.84 |        8.08 |      0 |                  7 |
| Mapped   | Peak             |  19.83 | 26.90 |   54.01 |        8.48 |     16 |                 72 |

Here standard uploads gave lower p95 times for all three workloads. The mixed run took 9.85 ms more than the CPU RAM replay at the median of paired differences. Both paths used at most one read per stripe on every jump. Combined, kernel counters matched all 23,673,225,216 requested bytes and none of the reads crossed a known allocation break. All 7,290,000 pixel checks across the primary frames, RAM replays and texture redraws passed.

```sh
python -m hdd demo build/tri --size 3456x3456x3456 --grid 1x3 --block fullx384 --tile 128
PYTHONPATH=. python tests/hdd/verify_demo.py build/tri --count 128 --direct
python -m hdd guard build/tri --read-bytes 593920 --verify
run_three_views() {
  python -m hdd benchmark build/tri --direct --engine aio --verify --count 1000 \
    --seed 518 --refresh-hz 240 --compare-ram --compare-resident "$@"
}
for path_option in '' --mapped; do
  run_three_views $path_option --simulate 15k
  run_three_views $path_option --simulate 15k --alternate-ends --zoom 1.3635
  run_three_views $path_option --simulate 15k-worst --max-reads --zoom 1.3635
done
```

The guarded browser test used `--layout 4panel --mixed-edges --warm --count 120 --verify --strict --refresh-hz 240`. Among 100 jumps with reads, the median was 19.5 ms, p95 was 35.3 ms and 21 missed 30 ms before refresh. Another 140 frames used cached data, with 6.0 ms median and 10.4 ms p95. All 240 frames were complete on first display and all 742,276 sampled pixels matched.

#### Nine stripes on two storage devices

I repacked the same 3,456³ volume and spread its nine files across two NVMe devices. File numbers 0, 4 and 8 used one device, with the other six on the second device. This took 255 seconds and 738 MiB of peak memory. An independent sample of 2,304 tiles matched all 71,544,192 bytes. Covering the 2,281 filesystem breaks used 2.69 GB of extra space. The following 1920 × 1080 tests use the updated renderer, including the mapped buffer fence. Both the placement and the host load can differ from the earlier tests.

Each row below uses simulated 15,000 RPM service times. Peak and scale-change tests charge the full modeled seek and rotation for every read. The sweep tests cover both sides of the five transitions between six levels. Times in ms include GPU completion. The last column adds one 240 Hz interval.

| Upload   | Workload           |  Jumps | Median |   p95 |   Max | RAM p95 | ≥30 ms | ≥30 ms with 240 Hz |
| -------- | ------------------ | -----: | -----: | ----: | ----: | ------: | -----: | -----------------: |
| Mapped   | Mixed              | 10,000 |  13.16 | 17.05 | 37.73 |       — |      2 |                  2 |
| Mapped   | Mixed with replays |  1,000 |  13.13 | 17.04 | 20.47 |    7.16 |      0 |                  0 |
| Mapped   | Alternating ends   |  1,000 |  15.06 | 18.60 | 22.53 |    7.19 |      0 |                  0 |
| Mapped   | Peak               |  1,000 |  17.86 | 21.30 | 28.08 |    7.18 |      0 |                  2 |
| Standard | Peak               |  1,000 |  19.16 | 23.36 | 29.40 |    7.26 |      0 |                  9 |
| Mapped   | Scale changes      |  1,200 |  15.68 | 20.10 | 23.86 |    6.78 |      0 |                  0 |
| Standard | Scale changes      |  1,200 |  16.45 | 21.46 | 29.60 |    7.13 |      0 |                  1 |

In the 10,000-jump run p99 was 19.07 ms and p99.9 was 21.54 ms. Two full-resolution jumps missed the target before refresh. The slowest spent 21.09 ms getting through I/O submission. The other took 15.43 ms between draw submission and GPU completion. The 1,000-jump mixed comparison measured a 10.15 ms median paired difference over CPU RAM. Across the seven runs every stripe handled at most one read per jump. Kernel counters matched 39,737,708,544 bytes, with 663 guarded reads and zero reported splits or read errors. All 11,826,000 pixel checks passed.

Use the previous three-view commands with the new drive paths. For the long run use the seed and count in [Larger than RAM](#larger-than-ram) with `--mapped`. For a scale-change run change the peak arguments to `--zoom sweep --count 1200`. Two additional measurements used the following commands.

```sh
python -m hdd benchmark build/tri --direct --engine aio --mapped --verify --seed 518 \
  --simulate 15k-worst --max-reads --zoom sweep --count 1200 --refresh-hz 240 \
  --overview-mib 512 --output build/overview-sweep.json
python -m hdd benchmark build/tri --direct --engine aio --mapped --verify --seed 518 \
  --simulate 15k --zoom 4 --count 1000 --refresh-hz 240 \
  --overview-mib 4096 --output build/overview-80nm.json
```

**Measured overview cache.** With a 512 MiB limit, levels 3–5 used 285 MB of the 142 GB pack. This covered 600 of the 1,200 scale-change jumps. GPU completion for those same 600 images took 14.43 ms median and 18.33 ms p95 from the simulated disks, versus 2.12 ms median and 6.28 ms p95 from RAM. With a 4 GiB limit, levels 2–5 used 2.23 GB. All 1,000 random jumps at 80 nm spacing then fit in the cache. Their median fell from 9.25 to 2.42 ms and p95 fell from 13.35 to 5.55 ms. All 648,000 replay pixel checks passed. The two NVMe preloads took 63 ms and 1.19 s respectively. A disk array will have different startup costs.

**Browser scale changes.** Adding `--zoom sweep` to the previous browser test covered all six levels. Every first frame was complete, all 697,934 sampled pixels matched and the expected resolution was selected in all three views. The 90 frames with reads took 22.4 ms median, 50.4 ms p95 and 71.8 ms maximum. Of those, 24 missed 30 ms and 35 missed with one 240 Hz interval. The other 150 frames came from cache and took 6.0 ms median and 10.1 ms p95.

For XY on the 10,000 × 10,000 × 192 pack, I ran the same browser sweep with `--layout xy --count 160`. A total of 77 frames required reads. Those had 25.3 ms median, 62.3 ms p95 and 67.9 ms maximum. Of these, 33 missed before refresh and 37 missed with one 240 Hz interval. The 243 cache hits had 5.5 ms median and 10.4 ms p95. The test covered all eight levels, all 320 first frames were complete and all 1,034,718 sampled pixels matched.

#### Fifteen drives with square blocks

This test used a **12,288 × 9,216 × 1,280** synthetic uint8 image (145 GB raw, 166 GB packed, 7 scales) on a machine with 121 GiB of RAM. The streaming packer took 15 minutes 12 seconds and peaked at 998 MiB resident. All 15 logical stripes were on **one local NVMe** with Linux direct I/O. The same 1920 × 1080 XY renderer ran on an NVIDIA L4. Each measured jump finished a complete frame, including a GPU synchronization. Values are milliseconds.

| Test                                         | Median |   p95 | Maximum | ≥30 ms | ≥30 ms with one 240 Hz interval |
| -------------------------------------------- | -----: | ----: | ------: | -----: | ------------------------------: |
| Mixed, NVMe alone                            |   4.01 |  8.52 |   21.85 |  0/500 |                           0/500 |
| Mixed, simulated 15,000 RPM                  |  13.41 | 18.27 |   27.77 | 0/1000 |                          1/1000 |
| Full resolution, simulated 15,000 RPM        |  13.55 | 18.39 |   39.88 |  1/500 |                           1/500 |
| Alternating ends, simulated 15,000 RPM       |  15.64 | 19.62 |   29.00 | 0/1000 |                          2/1000 |
| Peak reads, full simulated seek and rotation |  18.09 | 22.39 |   35.53 | 2/1000 |                          7/1000 |

The mixed 15,000 RPM test also timed the same images already resident on the GPU. Those 1,000 redraws took **2.13 ms median and 6.59 ms p95**. There is a measurable difference even when both paths finish within 30 ms. In the alternating-ends test all jumps used 15 reads on 15 different logical stripes. The median largest change in file position was 91.55% of file length. All 540,000 pixel checks for the disk-backed rows passed.

```sh
python -m hdd demo build/big --size 12288x9216x1280 --views xy --grid 5x3 --block 768
run_big() {
  python -m hdd benchmark build/big --direct --engine aio --verify --seed 518 \
    --refresh-hz 240 "$@"
}
run_big --count 500 --compare-resident
run_big --simulate 15k --count 1000 --compare-resident
run_big --simulate 15k --count 500 --zoom 1
run_big --simulate 15k --count 1000 --zoom 1.3635 --alternate-ends
run_big --simulate 15k-worst --count 1000 --zoom 1.3635 --max-reads --compare-resident
```

In the browser, 120 mixed jumps and their immediate revisits to this pack included 95 jumps with reads and 145 cached frames. GPU completion for the read-backed frames took 26.6 ms median and 41.9 ms p95, with 36 misses at 30 ms. The cached median was 6.0 ms. All 240 first frames were complete. To reproduce, serve `build/big` with `--direct --simulate 15k` and run the mixed-edges command below with `--count 120 --refresh-hz 240`.

I repeated the test with all 15 files on one slower network-backed block device, using the same 166 GB pack and simulated delays. The 250 mixed jumps had an 18.44 ms p95 with zero GPU misses. The 100 peak jumps had a 45.27 ms p95 with 52 misses. The real backing store can dominate a parallel read even when typical workloads look good.

### Reproducible browser benchmark

```sh
npx playwright install chromium
python -m hdd demo build/bench --size 6144x4096x384 --views xy --grid 4x3
python -m hdd serve build/bench --direct --port 8080 --simulate 15k
```

Run in a second terminal. Substitute `--hardware` for the Linux Vulkan option on a different GPU platform and check the reported renderer. For real drives omit `--simulate`. The benchmark uses the installed Playwright browser. `--minimal` avoids collecting a second copy of WebSocket traffic via DevTools.

```sh
node tests/hdd/benchmark.mjs --url http://127.0.0.1:8080/ --minimal --vulkan \
  --layout xy --zoom 1 --count 40 --seed 42 --warm --verify --strict --output build/jumps.json
node tests/hdd/benchmark.mjs --url http://127.0.0.1:8080/ --minimal --vulkan \
  --layout xy --mixed-edges --count 100 --warm --verify --strict
```

`--verify` compares a grid of pixels with the underlying tile data after the timed GPU fence. For orthogonal packed sections it checks exact voxel boundaries and transparency outside the volume. For the ordinary rasterizer it skips points close enough to voxel boundaries to round either way. If a zoomed-out volume falls between samples, it checks a dense patch around the jump position. The report counts frames without samples in `uncheckedFrames`. With both `--verify` and `--strict` the run fails if even one jump has no sampled pixels, including cached jumps.

An initial comparison used the first 40 identical random jumps in a 1920 × 1080 headless Chromium window on a shared Linux machine with an NVIDIA L4. Both paths read the same files on **one local NVMe device** with a simulated 15,000 RPM service floor per logical drive. The upstream run used [google/neuroglancer at c46344a](https://github.com/google/neuroglancer/commit/c46344ad1bc117be9607398bdb1727a5a3f98df7) served with `--viewer` pointing to its production build and `--stock --no-prefetch` in place of `--strict`. The standard path makes a separate HTTP read per tile.

| Full-resolution XY, jumps requiring reads | Median GPU completion |      p95 |  Maximum | Median reads | Partial first frames |
| ----------------------------------------- | --------------------: | -------: | -------: | -----------: | -------------------: |
| Upstream on the same layout               |              159.1 ms | 206.6 ms | 257.2 ms |           54 |                40/40 |
| This fork                                 |               30.0 ms |  39.7 ms |  42.6 ms |            4 |                 0/40 |

The full 100-jump fork run had a 42.6 ms p95 and 57.4 ms maximum. The corresponding 100 cached revisits had a 3.5 ms median and 7.6 ms p95. **These measurements miss the 30 ms goal for some jumps.** They measure a software path with modeled drive delays. Physical HDD and screen timings remain unverified.

#### Sending tiles to WebGL in groups

The browser now combines equal-sized image tiles from the same upload into one WebGL texture, up to 1 MiB. Neuroglancer can still inspect and evict each tile separately. After a group of evictions, the remaining tiles occupy a smaller texture. Clipped edge tiles use the usual individual uploads.

I compared this change with [the previous build](https://github.com/boergens/neuroglancer/commit/1b84742bfe8c55ef0eb26b2e2b221dbc349be475) on the same shared NVIDIA L4 host. The 1920 × 1080 Chromium viewer used local WebSockets, direct reads split between **two NVMe devices**, and simulated 15,000 RPM delays. XY used seven logical stripes for a 6144 × 4096 × 512 volume. Three sections used nine for a 2304³ volume. Both used full-width bands and 128-wide tiles. The times below cover jumps with reads through the WebGL pixel check, in milliseconds.

| Layout and workload           | Jumps | Earlier p95 | New median | New p95 | New max | ≥30 ms before display | ≥30 ms with two 240 Hz intervals |
| ----------------------------- | ----: | ----------: | ---------: | ------: | ------: | --------------------: | -------------------------------: |
| XY at 1.3635 voxels/px        |   500 |        41.2 |       21.5 |    28.6 |    35.4 |                    20 |                              243 |
| Three at 1.3635 voxels/px     |   500 |        30.5 |       20.2 |    28.2 |    38.4 |                    20 |                              159 |
| XY across scale boundaries    |   176 |        32.2 |       15.0 |    25.7 |    45.0 |                     2 |                               30 |
| Three across scale boundaries |   240 |        26.7 |       13.7 |    24.3 |    34.2 |                     3 |                               37 |

The first two rows each combine two runs of the same 250 cameras in reversed test order. The 1.3635 zoom is just below the switch to the next coarser scale. The scale sweep uses both sides of each switch, with immediate revisits. The table excludes 304 cached XY jumps and 240 cached three-section jumps from the sweep.

I also tested frequent evictions with a 6 MiB GPU cache and 9 MiB system cache, and rapid changes with three superseded requests before each timed jump. Across all four workloads the new browser completed 1,896 jumps with reads and 824 from cache. All 13,662,296 sampled pixels matched. No first frame was partial. **47 jumps missed 30 ms before display and 544 missed after adding two refresh intervals** to the read-backed times. Use the fullscreen path for more margin.

To repeat one run of each workload, use `--layout xy` on the seven-stripe pack or `--layout 4panel` on the nine-stripe pack. Adjust the port to match the server.

```bash
test_viewer() {
  node tests/hdd/benchmark.mjs --url http://127.0.0.1:8080/ --minimal --vulkan \
    --layout xy --seed 518 --strict --verify --refresh-hz 240 --include-scanout "$@"
}
test_viewer --count 250 --zoom 1.3635
test_viewer --count 240 --zoom sweep --warm
test_viewer --count 140 --mixed-edges --gpu-mib 6 --memory-mib 9 --warm
test_viewer --count 100 --zoom 1 --burst 3
```

#### Browser timing with narrow columns

The local browser now sends 18-byte binary tile requests in a batch. The server resolves the shared disk address once per block per batch. Within a section the renderer draws up to 48 tiles sharing a texture with one WebGL call. It keeps the order between planes, scales and layers. Benchmark JSON files record the drive grid, block shape, tile width, selected views and simulated span.

I compared this with [the previous renderer](https://github.com/boergens/neuroglancer/commit/b38dc6629aabff86d6608d1b936943fef551a6db) on the 11- and 15-stripe [7,200 RPM limited-travel tests](#testing-narrower-columns), using the shared L4 under load. The table combines two 150-jump runs at 1.3635 voxels/px, reversing the order of the builds with seeds 518 and 827. The two versions used identical positions and reads. The last column adds 8.33 ms to the measured time through GPU completion.

| Browser panels | Earlier median | New median | Earlier p95 | New p95 |  ≥30 ms | ≥30 ms with display |
| -------------- | -------------: | ---------: | ----------: | ------: | ------: | ------------------: |
| XY             |        40.9 ms |    37.2 ms |     62.1 ms | 56.9 ms | 240/300 |             294/300 |
| Three          |        32.5 ms |    30.8 ms |     51.1 ms | 45.7 ms | 160/300 |             287/300 |

For XY, median time from last texture upload to draw submission fell from 3.6 to 1.1 ms. For three views it fell from 2.3 to 1.1 ms. Even with fewer draw calls this browser setup misses the target frequently. Use the local OpenGL renderer for the lowest latency. The scale sweep, rapid jumps, low-memory tests and revisits brought the total to 3,120 frames per version. Both versions passed 13,528,818 sampled pixel checks with zero partial first frames. Evictions and superseded jumps can change the read counts in those tests.

**Sharing coarse levels with the browser.** The same 960 scale-change jumps per layout ran with the server cache off and on. The table includes only jumps that needed disk reads in the first case and used server RAM in the second. Times run through GPU completion. The last column adds two 240 Hz intervals, or 8.33 ms. Browser-only hits are excluded from these pairs.

| Browser panels | Source     | Jumps | Disk reads |  Median |     p95 | ≥30 ms with display |
| -------------- | ---------- | ----: | ---------: | ------: | ------: | ------------------: |
| XY             | Disk       |   412 |      1,547 | 20.2 ms | 38.9 ms |                 162 |
| XY             | Server RAM |   412 |          0 | 12.4 ms | 28.6 ms |                  60 |
| Three          | Disk       |   618 |      2,886 | 18.3 ms | 28.0 ms |                 163 |
| Three          | Server RAM |   618 |          0 | 10.8 ms | 22.2 ms |                  36 |

Across all 3,840 jumps, the first frame at the new camera was complete and all 11,541,678 sampled pixels matched. Including all levels and both kinds of cache hit, misses with the display allowance fell from 280 to 178 for XY and from 444 to 327 for three panels. The slowest jump with the cache enabled still took 76.2 ms through GPU completion. The server cache eliminates storage work only on the [levels that fit](#keep-overview-levels-in-ram).

These tests used the [9- and 15-stripe packs](#reserving-more-time-for-the-viewer), two NVMe devices and the same maximum simulated 15,000 RPM delays. Start the server with `--native --direct --mapped --simulate 15k-worst --stroke-percent 14.12` for XY or `25.41` for three panels. Repeat with `--overview-mib 2048`. The XY pack preloaded 1.84 GB starting at 40 nm. The three-view pack used 678 MB starting at 80 nm. Run the browser benchmark with `--minimal --vulkan --verify --strict --zoom sweep --width 1920 --height 1080 --refresh-hz 240 --include-scanout --count 480` and `--layout xy` or `--layout 4panel`. Use seed 59238 with the cache off first and seed 55112 with it on first. The image panels measured 1916 × 1028 or three times 956 × 512 after subtracting browser controls.

#### Verify every pixel of a small volume

Camera rotations and projection matrices use single precision. At very high magnification, subtracting two large translations in the shader can select the wrong slice, miss a strip at a boundary or displace the axes. For aligned, untransformed packed sections, the browser now computes the samples once per screen row and column in double precision. It reads only tiles containing those samples and gives WebGL the pixel rectangles and texel addresses. The worker and renderer use the same rules as the local window. Rotated or transformed layers still use Neuroglancer’s plane intersection code.

**J**, **Alt+J**, the browser timing test, saved links and the return from fullscreen retain the double-precision coordinates of a jump in the default aligned views. This matters near integer boundaries and on axes longer than 8,388,608 voxels. For example, voxel 8,388,609 has center 8,388,609.5, which rounds to 8,388,610 in single precision. The exact center determines the loaded sections. The regular single-precision position stays inside the requested voxel. Ordinary panning and other layers still use Neuroglancer’s usual coordinate precision.

For a full-image comparison use the [FlyEM crop](#fast-fullscreen-controls) or another small, nonblank 8-bit ZYX NumPy image of a similar size. The source test builds the complete reference pyramid in memory. Use the source checkout with the native requirements and Playwright Chromium installed. Create a separate pack with small tiles and start the local server.

```sh
python -m hdd pack build/flyem.npy build/pixel-check --grid 1x3 --block fullx64 --tile 16
python -m hdd serve build/pixel-check --port 8080
```

In a second shell with the same environment, choose an unused path for the frame digests.

```sh
node tests/hdd/frames.mjs http://127.0.0.1:8080/ build/frames.json
PYTHONPATH=. python tests/hdd/compare_frames.py build/pixel-check build/flyem.npy build/frames.json
```

The first command checks a full set of RGBA pixels against independent HTTP tile reads, then compares ten aligned and six oblique views against ordinary Precomputed rendering. It includes 29 additional cameras at voxel boundaries, extreme zooms and either side of each of the first three scale changes. Two jumps through the dialog select opposite sides of a boundary at 2⁻²¹ voxels per pixel. The second command checks the exact grayscale frames of those 29 cameras against both the original source and the native renderer. Set `NG_HDD_VULKAN=1` on the first command for Chromium Vulkan. Use `--egl` for headless OpenGL on the second command and `--mapped` to exercise direct Linux AIO into GPU buffers.

On the 512 × 512 × 256 crop, the browser matched **22,207,770** section pixels on each of SwiftShader and NVIDIA Vulkan. Both the browser and the native renderer matched all **14,311,674** source pixels in the exact grayscale checks. A separate stress test of 161 cameras at three viewport sizes on the NVIDIA L4 checked 79,469,478 pixels in each renderer against independent NumPy slices with no differences. The viewport sizes included even and odd widths and heights. I also tested 98 jumps through the dialog on a sparse 16,777,216 × 35 × 37 volume. Coordinates included odd and even voxel centers beyond 2²³, fractional positions in the final voxel and subpixel offsets near boundaries. I wrote the same synthetic XYZ-dependent values into the scheduled regions of all three orientations. The raw Precomputed tiles, SwiftShader, Vulkan and mapped OpenGL agreed on all 48,363,588 section pixels. These are correctness tests. The readbacks happen outside any jump timings.

I separately compared the previous browser with pixel-center sampling on the same two fully populated packs as the preceding test. This used 256 jumps on either side of scale transitions (seed 13455, previous version first) and 256 at mixed zooms (seed 43661, new version first). The table includes only jumps with disk reads. Times stop at GPU completion. The last column counts jumps reaching 30 ms after adding two 240 Hz intervals.

| View  | Pixel centers | Jumps with reads |  Median |     p95 | Misses |
| ----- | ------------- | ---------------: | ------: | ------: | -----: |
| XY    | Before        |              328 | 22.5 ms | 41.9 ms |    179 |
| XY    | After         |              328 | 22.7 ms | 41.8 ms |    176 |
| Three | Before        |              510 | 21.7 ms | 40.9 ms |    257 |
| Three | After         |              510 | 21.8 ms | 39.7 ms |    259 |

All 2,048 first frames were complete. Each version passed the same 2,990,966 sampled pixel checks. This comparison used the earlier verification grid, with ambiguous boundary samples excluded for both versions. The new renderer requested four fewer physical reads in total. Its primary benefit on these layouts was accuracy. For the shortest times use **HDD → Open fullscreen**.

Simulation uses a seeded head position, square-root seek curve, rotational phase, track-dependent speed and serialized reads per stripe. Actual backing reads overlap the simulated service interval. Slow reads can overrun it. `15k-worst` and `7200-worst` force full seeks, a full revolution and inner-track speed. The server never supplies simulated image bytes.

The fast path loads the selected resolution directly, cancels unneeded requests and coalesces adjacent tiles. It holds the previous frame until the replacement is ready, with a 250 ms fallback to ordinary rendering if loading stalls. The planner applies to orthogonal sections of a single image. Rotations, multiple layers, other overlays and concurrent viewers can cost more. An oblique plane crossing many one-voxel slabs is particularly expensive.

Run `python -m unittest discover -s tests/hdd` for packer and server tests. Run `npm run test -- --project node src/sliceview src/datasource/precomputed src/ui/spindle_timing.spec.ts` for viewer unit tests and `node tests/hdd/viewer.mjs http://127.0.0.1:8080/` to exercise the dialog on a live server.

For the browser-to-window integration test on Linux, install Xvfb, xauth, xdotool and a build of Pillow with XCB support. Activate the native Python environment, build the web viewer and run `node tests/hdd/native-window.mjs`. It creates a temporary pack and a private virtual display. It checks the actual colors of the two corner markers on that display. Set `NG_HDD_TEST_FULLSCREEN=1` to exercise fullscreen presentation. Set `NG_HDD_TEST_DIRECT=1` for an aligned direct I/O test on a compatible filesystem and `NG_HDD_TEST_MAPPED=1` to test direct reads into OpenGL buffers.

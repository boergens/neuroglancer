# Neuroglancer with local hard-drive support

This archive contains the built web viewer, Python packer and server, and optional OpenGL renderer. Unzip it first. Work in the folder containing this file. You need Python 3.11 or newer, a browser with WebGL 2 and about 1 GB of free space for the demo. The browser only contacts the local server for packed image data.

## Try it on a desktop

Use a POSIX shell. Package installation needs internet access. Viewing a local pack works offline.

```sh
python3 -m venv env
. env/bin/activate
python -m pip install -r hdd/requirements-native.txt
python -m hdd demo demo --grid 1x3 --block fullx384 --tile 128
python -m hdd serve demo --native
```

Open the printed loopback URL. Press **J**, enter `120 200 55 1.25` and press **Enter** to change X, Y, Z and zoom together. The zoom is optional and expressed in voxels per pixel. **Alt+J** chooses a random position and magnification.

**HDD** in the toolbar shows the estimated drive count. Choose **Open fullscreen** to use the same shortcuts in a local OpenGL 3.3 window. Right-click a voxel to center all the sections. **Ctrl+C** copies the current position and zoom and **Ctrl+V** jumps directly to a pasted position. **T** times 48 jumps, **Shift+T** stresses the peak number of reads and **Esc** returns to the browser. The server terminal stays open until you press Ctrl+C.

For a browser-only visit, install `hdd/requirements.txt` instead and omit `--native`. On Linux, add `--direct` to bypass the OS file cache on supported filesystems. The demo uses one filesystem, so it cannot test parallel head movement.

For a real microscopy example, place `flyem.npy` from the optional sample beside this file. To download and resample it yourself, install `tensorstore` and run `python tests/hdd/flyem.py flyem.npy`. The [Janelia FlyEM FIB-25](https://neuroglancer-docs.web.app/gallery/index.html#janelia-flyem-fib-25) data is available under [ODC-By 1.0](https://opendatacommons.org/licenses/by/1-0/). The 20 nm crop contains 512 × 512 × 256 voxels. After packing, try **J** then `256 256 128 0.46`.

```sh
python -m hdd pack flyem.npy flyem --grid 1x3 --block fullx370 --tile 74
python -m hdd serve flyem --native
```

To compare with RAM, press **B** at the zoom you want to test. Mask drive sounds and lights. Use **Space** to make the first jump, return to the starting image and make the second jump. Pick **1** or **2** for the slower jump, guessing if unsure. After 20 pairs you will see how often you picked storage, plus software timings for both sources. One destination per pair is staged in CPU RAM. The other uses the pack reader. For a real disk test use `--direct` on the target hardware. Press **Esc** to cancel or dismiss the results.

To check real display latency, press **L** in the local window. Record the input and the two squares in the right corners with a high-speed camera. The squares change in the same frame as each completed jump. Press **L** again to see software timing through the buffer swap call. The screen may update later.

Press **Ctrl+T** in the local window to test peak reads on both sides of each change in image resolution. The terminal equivalent is `python -m hdd benchmark demo --direct --zoom sweep --max-reads --count 120 --verify` on Linux with EGL.

The **T** tests show GPU completion and a separate estimate including the refresh and scanout settings from **HDD**. In fullscreen, look for a **Mode** line if the reported refresh rate differs from the plan. Use **L** to time actual jumps and check when the image appears on your screen.

If you have spare RAM, try `python -m hdd serve demo --native --overview-mib 512`. On Linux, the server preloads whole coarse levels once and shares them with the local window. Without shared memory the window preloads its own levels and the browser uses its regular tile cache. For browser-only preloading omit `--native`. The **HDD** dialog shows which levels fit. The **T** tests always read from storage. Use **L** to include interactive jumps served from RAM.

On Linux with `libaio` and a compatible OpenGL 4.4 driver, also try `python -m hdd serve demo --native --direct --mapped`. This sends direct reads into OpenGL buffers. Compare both modes using **Shift+T**. After returning to the browser, **HDD** shows the measured drive estimate for the screen and panels you tested. Use **Slowest measured** to include every observed viewer delay in the estimate or select **95th percentile**. Change the target and refresh rate to recount misses. The viewer searches 4,690 layouts for the exact panels you timed. Set **Limit reads per jump** or **Available drives** in **Compare block sizes** to constrain the result.

## Plan your installation

For a 10,000³ volume (1 TB raw), one 1920 × 1080 display and a 240 Hz refresh rate, start testing seven independent 15,000 RPM drives for XY or nine for three orthogonal panels. That estimate reserves 7 ms for the viewer. With 12 ms and dedicated short seeks, try nine or fifteen respectively. See [array examples](hdd/array-examples.md) for measurements and assumptions. The demo stores all nine files on one filesystem so you can try it before assigning drives.

The calculator, **HDD** dialog and terminal planner reserve 8.33 ms at 240 Hz. Half covers the wait for refresh and half allows the scan to reach the bottom of the screen. To count only the wait, uncheck **Add one interval for scanout** or pass `--refresh-only` to the planner. In **latency.html** select **Wait + scanout** and enter your display rate to check saved measurements against the larger allowance.

Open `spindles.html` directly in a browser. It needs no installation or running server. Set the volume dimensions or choose **Read dimensions from file** for a NumPy, Precomputed, Zarr or packed image. Check the voxel size, layout, refresh rate and drive assumptions. Select a drive count to see its timing estimate, required space and packer command. On Linux, expand **Test a candidate drive before packing** to check the read budget on existing data. On the actual machine, replace the example mount paths with independent disks.

Open **Compare deadlines** above the layout table to compare the fewest drives at 30, 35, 40 and 45 ms. The first deadline follows the **Target** field. Select a result to update the estimate, pack command and test settings. If you specified **Available drives**, choosing a result sets that limit to the drive count shown. The comparison is also available in **HDD → Compare block sizes for a display**.

On a large array, try **Limit reads per jump** under **Disk and controller settings** in the calculator or in **HDD → Compare block sizes for a display**. The cap applies to physical requests across all panels and copies. You can still use as many disks as needed to hold the data.

If you already have an enclosure, enter its bay count in **Available drives** beside the read limit. The calculator searches for the fastest layout that fits. In the viewer, click **Find fastest layout**. Clear the field to find the fewest drives meeting the target.

Before allocating space, choose **Check space and drive assignments**. Adjust the mount paths and run the generated command on Linux. It checks the free space, seeks in empty temporary files to catch file size limits and checks for independent rotating drives. See [the setup guide](hdd/README.md#check-space-and-drive-assignments) for the effect of filesystem limits on the spindle count.

Open `latency.html` to inspect saved jump times. For example, record `python -m hdd benchmark demo --direct --verify --compare-ram --output jumps.json` on Linux with an EGL GPU, then choose **Add measurements** and select `jumps.json`. You can change the deadline and refresh rate without repeating the test. In `spindles.html`, expand **Use measured viewer time** and choose the same JSON file. **Use max** sizes your array with the slowest recorded viewer overhead. **Use p95** uses its 95th percentile.

Choose **Use a measured HDD read time → Open drive test** to estimate from the saved `drive-test.json`. This uses the slowest measured round within the tested read size and file span. **Use drive profile** restores the manual settings. Check the full array on the actual computer before relying on the result.

To measure the planned layout before conversion, select **Test the array and GPU before packing**. Supply one existing, fully written file per drive at least as large as requested. The Linux trial reads the planned offsets and draws their contents offscreen using EGL. It leaves the files unchanged. Inspect `trial.json` in **latency.html**. Repeat after packing because the final files may have different placement or fragmentation.

For [empty drives](hdd/README.md#test-empty-drives), choose **Use temporary files**. The generated command uses mounted directories, reserves the full planned space on each disk, writes only the ranges needed for the trial and cleans up afterward. Recent writes can remain in drive caches. Check the final pack separately.

Open [the local guide](hdd/README.md) at **Size the array**. The earlier source-build steps are already done. Use the **HDD** dialog to compare layouts at your display resolution and drive speeds. A 30 ms result is a hardware target. The automated tests time GPU completion. Their display allowance is a model. The terminal benchmarks need both `--refresh-hz` and `--include-scanout` to count both intervals.

To test real disks, run the following on Linux with EGL, changing the pack, screen and refresh rate to match your installation. Add `--mapped` if you use it in the local window. Open the resulting file in `latency.html`. This runs 1,000 jumps in each of four workloads. It returns a failure status if the OS cannot confirm independent HDDs and storage reads, or a jump misses the budget including the two display intervals.

```sh
python -m hdd benchmark /data/volume-hdd --suite --direct --verify \
  --count 1000 --screen 1920x1080 --refresh-hz 240 --target-ms 30 \
  --include-scanout --require-hdd --require-target --output array-test.json
```

To test repeated jumps, rerun that command with `--jump-hz 60` in place of `--verify` and a new output path. The camera sequence is the same. The test includes any time waiting for previous frames and never skips a request. Open both files in `latency.html` to compare. [How to read the timings](hdd/README.md#measure-repeated-jumps-at-a-fixed-rate).

The optional terminal planner uses Node 24. The browser benchmarks also need `npm install` and `npx playwright install chromium` in this folder. For the TypeScript source, build instructions and full unit tests, see [the fork](https://github.com/boergens/neuroglancer/tree/instant-access). The archive's source revision is recorded in `REVISION`.

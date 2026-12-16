# How many spindles for a random jump?

**Choose the data size and display first.** At 20 nm, 8-bit voxels, a cube 200 µm on a side has 10,000³ voxels and takes 1 TB. Doubling each side gives 8 TB. A 1 mm cube already takes 125 TB. Packing three orthogonal copies and their lower resolutions multiplies those sizes by about 3.43. Set aside separate space for the source and any backup.

For a 1 TB cube on a 1920 × 1080, 240 Hz screen, I would try **nine dedicated 15,000 RPM drives for XY or fifteen for three panels** before considering a larger enclosure. These are trial sizes, with 12 ms allowed for the viewer. The slowest three-panel jump in the first set of tests missed 30 ms. Jumping faster than a person can perceive will depend on the actual computer, display and observer.

Use one drive per stripe on independent channels in JBOD mode. Keep other traffic off these drives. A stripe is one file that Neuroglancer seeks into. The application spreads neighboring visible regions across drives so the heads can move simultaneously. These examples have no redundancy. [Mirroring](README.md#optional-mirrored-reads) doubles the physical count. It can reduce some delays by racing two copies.

## Trial sizes and observed misses

Read each pair as **one XY view / three simultaneous views**. XY fills 1920 × 1080. The other layout shows XY, XZ and YZ at 960 × 540 each. A miss is a jump taking at least 30 ms including an allowance for refresh and scanout. Each measurement uses 1,000 jumps, 250 each at mixed positions and scales, peak read count, alternating ends of the files, and both sides of resolution changes.

| Raw TB |    RPM |  Hz | Viewer allowance |  Spindles | Fullest file (GB) |  Modeled travel | Misses in 1,000 |
| -----: | -----: | --: | ---------------: | --------: | ----------------: | --------------: | --------------: |
|      1 | 15,000 | 240 |            12 ms |    9 / 15 |     127.0 / 228.6 | 14.12% / 25.41% |           0 / 1 |
|      1 |  7,200 | 360 |            10 ms |   11 / 15 |     104.1 / 228.6 |   0.58% / 1.28% |           3 / 6 |
|      1 |  7,200 | 360 |            12 ms |   19 / 24 |      60.4 / 143.0 |    0.34% / 0.8% |           0 / 0 |
|      8 | 15,000 | 360 |            12 ms |   12 / 33 |     762.9 / 832.8 | 84.77% / 92.54% |           1 / 0 |
|      8 |  7,200 | 360 |            10 ms |   19 / 30 |     482.1 / 916.1 |   2.68% / 5.09% |          7 / 14 |
|    125 | 15,000 | 360 |            10 ms | 159 / 477 |     898.7 / 898.9 |     100% / 100% |           0 / 1 |
|    125 |  7,200 | 480 |            10 ms | 111 / 300 |   1288.0 / 1429.2 |   7.16% / 7.94% |           4 / 2 |

The estimates use the [two drive profiles](README.md#what-the-estimate-means) with 0.9 TB at 15,000 RPM or 18 TB at 7,200 RPM. Modeled travel is the fraction of each drive available for a seek, rounded up to 0.01 percentage points. The 7,200 RPM examples depend on dedicating almost all the drive's space to keeping seeks short. For example, a 0.8% span on an 18 TB drive is about 144 GB. **Filling the rest with active data invalidates that assumption.** Filesystem fragmentation can also move the ends of a small file far apart.

The viewer allowance is part of the planning calculation. I measured the actual viewer time in the trials. The two display intervals add 8.33 ms at 240 Hz, 5.56 ms at 360 Hz or 4.17 ms at 480 Hz. The rows change multiple assumptions and show alternative designs for testing. They cannot isolate the effect of changing the RPM alone.

## What happens on the slowest jumps?

| Raw TB |    RPM |  Spindles | Peak reads |      p99 (ms) |  Slowest (ms) | Median extra time over RAM (ms) |
| -----: | -----: | --------: | ---------: | ------------: | ------------: | ------------------------------: |
|      1 | 15,000 |    9 / 15 |     9 / 15 | 25.92 / 25.81 | 29.91 / 31.67 |                     9.87 / 9.63 |
|      1 |  7,200 |   11 / 15 |    11 / 15 | 28.97 / 29.21 | 34.13 / 33.97 |                   14.56 / 14.42 |
|      1 |  7,200 |   19 / 24 |    19 / 24 | 24.68 / 26.67 | 26.62 / 29.92 |                   12.24 / 12.73 |
|      8 | 15,000 |   12 / 33 |    12 / 33 | 26.10 / 25.98 | 31.84 / 29.95 |                   12.49 / 11.75 |
|      8 |  7,200 |   19 / 30 |    19 / 30 | 29.13 / 30.18 | 31.60 / 34.12 |                   15.13 / 15.48 |
|    125 | 15,000 | 159 / 477 |    15 / 15 | 26.59 / 26.95 | 28.36 / 30.83 |                   12.89 / 12.66 |
|    125 |  7,200 | 111 / 300 |    21 / 21 | 29.02 / 28.44 | 33.48 / 30.29 |                   16.47 / 16.14 |

The p99 and slowest columns include the two display intervals. The final column is the median of the paired differences through GPU completion. Each RAM replay used the same ranges of data, copied to CPU RAM before its timer started. Even when a jump took less than 30 ms it could take noticeably longer than RAM. Use **B** in the local fullscreen viewer for a [blind comparison](README.md#can-you-tell-disk-from-ram) and **L** to [time your own jumps](README.md#time-live-jumps-on-a-real-screen).

Capacity and concurrent reads can differ substantially. On the 1 mm cube the 15,000 RPM three-panel layout uses 477 independent drives for storage. At most 15 need to read on one jump. A smaller file on each drive does not remove rotational latency. Also, more concurrent reads add work for the operating system, viewer and controller. [The 7,200 RPM test with 245 concurrent reads](README.md#hundreds-of-simultaneous-reads) illustrates that tradeoff.

## What was measured

These are **sparse address tests with simulated spindle delays**. Each plan used the exact file offsets for the full volume. Only the requested byte ranges contained generated data. Linux AIO performed real direct reads from two NVMe devices into mapped OpenGL buffers on a shared NVIDIA L4. Median GPU utilization in these trials ranged from 82% to 91%. For every read the software waited at least the modeled maximum seek, one revolution and the transfer time at the assumed slow sustained rate. The actual reads and the modeled waits overlap. Rendering and the wait for GPU completion were timed.

All 14,000 jumps passed their image checks. The kernel reported 39,937,155,072 bytes read, matching the schedule. The storage, RAM and resident redraws passed 11,340,000 sampled pixel checks. The tests do not reproduce mechanical motion, disk firmware, a full array controller, retries, display queues, input delivery or panel response. An array with zero misses in this sample can still miss on another jump.

## What if I have more bays?

For the same 1 TB cube, I asked the [planner](README.md#working-with-a-fixed-number-of-bays) for the fastest layout fitting 12 bays for XY or 24 for three panels. Both use the same 15,000 RPM assumptions as the first row. Each file occupies a dedicated region covering at most 10.62% or 15.90% of its drive, respectively. This requires careful placement on real hardware. These longer tests used the same sparse method with different jump sequences.

| Layout                  | Grid per plane | Band height / tile (px) | p99 (ms) | Slowest (ms) | Misses in 10,000 | Median extra time over RAM (ms) |
| ----------------------- | -------------: | ----------------------: | -------: | -----------: | ---------------: | ------------------------------: |
| XY, 12 drives           |         1 × 12 |                134 / 67 |    25.03 |        29.21 |                0 |                            8.94 |
| Three panels, 24 drives |          1 × 8 |               106 / 106 |    25.42 |        31.42 |                5 |                            8.66 |

These numbers include 8.33 ms for the 240 Hz display except for the paired differences, where that allowance cancels. Substituting two 360 Hz intervals gives zero misses across the 20,000 jumps and a maximum of 28.64 ms. This is an arithmetic change to the allowance. **No physical display was timed.** All 16,200,000 sampled pixel comparisons passed and the kernel accounted for all 55,916,498,944 scheduled bytes.

Adding drives alone may have little effect on the worst case. On jump 5,736 with three panels, the slowest drive needed 7.93 ms of modeled service. The last read arrived at 10.37 ms. The renderer submitted its last draw at 10.60 ms, but the GPU finished at 23.08 ms. With 8.33 ms for display this missed the target by 1.42 ms. When testing an enclosure, check the **Slowest jump with reads** section of the timing report before deciding where to spend more.

To repeat these two trials, use the example below with `--drive-limit 24` or `--drive-limit 12` for XY in the planning command. Keep `--near-seek-ms 0.6` and set `--count 2500 --seed 20017` in the test command.

## What can a smaller 7,200 RPM array do?

If you have 12 or 24 bays for a **1 TB** image, a **35 ms** target is worth testing. With 12 drives for XY and 24 for three panels, 89 and 9 jumps respectively missed 30 ms per 1,000. Both layouts came in under 35 ms throughout these runs. This depends on keeping the entire file within the first 1% of each drive's usable capacity or a similarly narrow dedicated region. It also assumes the drives never have to seek back from outside that region. With full head travel, all jumps in both tests missed even 35 ms.

For a **125 TB** image, the 24-drive XY and 72-drive three-panel layouts had two misses each at 40 ms and none at 45 ms. Those are 18 TB drives. Their much larger files make the seeks longer. Each three-panel jump needs at most 39 of the 72 drives to read.

I used **Available drives** to find the fastest layout fitting each enclosure, allowing 12 ms for the viewer, 1 ms minimum seek, 18 ms full seek, 108 MB/s per drive and 8 GB/s for the controller. The last two rows omit the short-seek option. The model column uses those settings. The remaining times use actual rendering on the shared GPU with simulated worst-case drive delays. All times are in milliseconds and include two 240 Hz intervals. The last three columns count jumps reaching each deadline or longer, out of 1,000 per row.

| Raw TB | View  | Drives |  Travel | Model |   p99 | Slowest |  ≥30 |  ≥35 | ≥45 |
| -----: | ----- | -----: | ------: | ----: | ----: | ------: | ---: | ---: | --: |
|      1 | XY    |      8 |   0.80% | 36.64 | 32.78 |   37.78 |  224 |    1 |   0 |
|      1 | Three |     12 |   1.59% | 35.03 | 32.01 |   34.58 |   97 |    0 |   0 |
|      1 | XY    |     12 |   0.54% | 34.36 | 31.43 |   33.55 |   89 |    0 |   0 |
|      1 | Three |     24 |   0.80% | 32.70 | 29.70 |   32.53 |    9 |    0 |   0 |
|      8 | XY    |     12 |   4.24% | 36.62 | 33.01 |   37.72 |  247 |    2 |   0 |
|      8 | Three |     24 |   6.36% | 35.47 | 32.59 |   36.29 |  148 |    1 |   0 |
|    125 | XY    |     12 |  66.15% | 46.94 | 44.60 |   52.57 | 1000 |  939 |   8 |
|    125 | Three |     36 |  66.19% | 44.45 | 41.66 |   45.09 | 1000 |  903 |   1 |
|    125 | XY    |     24 |  33.09% | 41.15 | 38.90 |   42.94 |  960 |  222 |   0 |
|    125 | Three |     72 |  33.11% | 40.32 | 37.93 |   41.10 |  972 |  158 |   0 |
|      1 | XY    |     12 | 100.00% | 50.12 | 47.07 |   50.49 | 1000 | 1000 |  92 |
|      1 | Three |     24 | 100.00% | 48.18 | 45.00 |   48.39 | 1000 | 1000 |  11 |

Each row uses the same [sparse method](#what-was-measured). Across 12,000 jumps, all 9,720,000 sampled pixels passed. The renderer requested 34,375,581,696 bytes. The kernel reported 34,375,589,888 bytes, an additional 4 KiB in each 125 TB three-panel run. The counter covers the whole process. The two counts agreed exactly in the other ten runs. Median GPU utilization ranged from 84% to 88%.

To repeat the 24-drive, 1 TB, three-panel test, use the commands in the next section with `--profile 7200 --near-seek-ms 1 --drive-limit 24` in place of `--profile 15k --near-seek-ms 0.6`. Keep the 30 ms deadline, use seed 30658 and count 250. In **latency.html**, change the deadline to 35 or 45 ms to compare the same jumps. To model full travel omit `--near-seek-ms`.

### Same 1 TB layout and 10,000 positions per view

I repeated the [12- and 24-drive tests](#what-if-i-have-more-bays) with the 7,200 RPM profile. For each pair I checked that every requested camera, resolution, byte count and number of reads matched. Only the drive profile and background load changed. In addition to RPM, these profiles differ in capacity, seek times and transfer speed. These are **measured GPU times with simulated drive delays**. All times include 8.33 ms for display, except for the median difference from a replay out of RAM. That difference is calculated for each pair of frames before taking the median.

| View  | Drives |    RPM | Median |   p99 | p99.9 | Slowest | ≥30 ms | ≥35 ms | Extra over RAM |
| ----- | -----: | -----: | -----: | ----: | ----: | ------: | -----: | -----: | -------------: |
| XY    |     12 | 15,000 |  19.88 | 25.03 | 26.96 |   29.21 |      0 |      0 |           8.94 |
| XY    |     12 |  7,200 |  26.47 | 31.00 | 33.81 |   49.18 |    791 |      2 |          14.21 |
| Three |     24 | 15,000 |  20.26 | 25.42 | 27.79 |   31.42 |      5 |      0 |           8.66 |
| Three |     24 |  7,200 |  25.00 | 29.86 | 32.95 |   37.57 |     89 |      5 |          12.63 |

The 7,200 RPM layouts dedicated 0.54% and 0.80% of each 18 TB drive to the data. They took an extra 6.35 ms and 4.67 ms at the median relative to the same jumps under the 15,000 RPM profile. All 16,200,000 additional sampled pixels passed. Process read counters matched the 55,916,498,944 bytes requested. Median GPU load was 86% in both new runs.

The longer runs exposed occasional stalls that the 1,000-jump tests missed. On XY jump 9,291 the last read arrived after 11.97 ms and drawing was submitted at 12.12 ms. The GPU finished at 40.85 ms. At that cost for rendering, even immediate data delivery would have missed 30 ms. On three-panel jump 4,029 the last read arrived after 21.42 ms despite a modeled maximum service time of 12.33 ms. The GPU finished at 29.24 ms, before adding the display allowance.

Use `--count 2500 --seed 20017` for all four tests. For both 7,200 RPM tests use the same planner settings as the previous table's 1 TB rows with limited travel.

## How many drives can a longer deadline save?

For a **1 TB** cube, relaxing the target from 35 to 40 ms cuts the modeled minimum from 11 to 6 drives for XY and from 15 to 9 drives for three panels. I would test the 40 ms layouts first if using 7,200 RPM drives. Both finished all 2,000 jumps under that deadline in this simulation. The minimum layouts for 35 ms each had one miss. Reducing the XY array to four drives produced two misses even at 45 ms.

These results use **Compare deadlines** with 12 ms for the viewer, a 240 Hz display, two display intervals and 18 TB drives dedicated to the indicated fraction of their capacity. The planner uses a 1 ms minimum seek, 18 ms full seek, one revolution, 108 MB/s at the slowest track and an 8 GB/s controller. It found no layout for 30 ms. Each row is a separate layout with its own target. Times are in ms, including the 8.33 ms display allowance. The [sparse tests](#what-was-measured) use real rendering and simulated maximum drive delays. A miss means the jump reached or exceeded that row's deadline.

### 1 TB, 2,000 jumps per layout

| Deadline | View  | Drives | Peak reads | Travel | Model |   p99 | Slowest | Misses |
| -------: | ----- | -----: | ---------: | -----: | ----: | ----: | ------: | -----: |
|       35 | XY    |     11 |         11 |  0.58% | 34.75 | 31.66 |   39.59 |      1 |
|       35 | Three |     15 |         15 |  1.28% | 34.09 | 32.38 |   40.89 |      1 |
|       40 | XY    |      6 |          6 |  1.06% | 38.96 | 34.82 |   37.24 |      0 |
|       40 | Three |      9 |          9 |  2.12% | 37.03 | 32.96 |   38.63 |      0 |
|       45 | XY    |      4 |          4 |  1.59% | 44.21 | 40.74 |   50.31 |      2 |
|       45 | Three |      6 |          6 |  3.18% | 42.29 | 38.90 |   44.93 |      0 |

Both 35 ms misses happened at full resolution with the maximum read count. On the slowest XY frame, 9.64 ms elapsed between delivery of the last read and draw submission. The slowest three-panel frame took 13.34 ms from draw submission to GPU completion. Drive service peaked at 14.42 ms for XY and 13.76 ms for three panels. The 12 ms viewer allowance was too small on those frames.

The six tests requested 39,815,557,120 bytes. The process I/O counters reported another 765,952 bytes. Median GPU load ranged from 82% to 83.5%. All 9,720,000 sampled pixels passed.

To reproduce the comparison, run the [deadline commands](README.md#compare-deadlines). To test a specific row, replace `--deadlines` with `--optimize --target-ms 40 --json` using the intended target and save the output as `plan.json`. Use the address test below with seed 65370 and count 500 for the 1 TB rows. Each count is per workload. In **latency.html**, choose **Apply this run’s settings to all runs** to switch to the selected trial's original deadline.

### 125 TB, 1,000 jumps per layout

For a 1 mm cube at 20 nm the same 5 ms relaxation, from 35 to 40 ms, takes the modeled minimum from 110 to 31 drives for XY and from 312 to 78 for three panels. The minimum at 40 ms still missed five three-panel jumps. At 45 ms even the 15-drive XY and 36-drive three-panel setups each had one miss. Budget for variability before choosing hardware.

| Deadline | View  | Drives | Peak reads | Travel | Model |   p99 | Slowest | Misses |
| -------: | ----- | -----: | ---------: | -----: | ----: | ----: | ------: | -----: |
|       35 | XY    |    110 |        110 |  7.41% | 34.97 | 32.50 |   36.60 |      2 |
|       35 | Three |    312 |        252 |  7.88% | 34.95 | 37.27 |   41.65 |     31 |
|       40 | XY    |     31 |         25 | 25.63% | 39.90 | 37.04 |   38.63 |      0 |
|       40 | Three |     78 |         39 | 30.56% | 39.94 | 38.37 |   41.52 |      5 |
|       45 | XY    |     15 |         15 | 52.92% | 44.80 | 41.11 |   49.74 |      1 |
|       45 | Three |     36 |         36 | 66.19% | 44.45 | 41.47 |   48.95 |      1 |

### Fewer simultaneous requests on the same drives

With hundreds of spindles the viewer can spend much of the budget on scheduling and completing reads. I repeated the 35 ms tests with **Limit reads per jump** set to 45, keeping the same seed. In the first two rows I also set **Available drives** to the previous count. The planner predicted a small overrun but these layouts delivered fewer slow frames. The last two rows allow the planner to add drives until the model fits. Each row covers 1,000 jumps. Peak-read and scale-transition tests choose positions based on the layout, so some coordinates change between rows.

| Deadline | View  | Drives | Peak reads | Travel | Model |   p99 | Slowest | Misses |
| -------: | ----- | -----: | ---------: | -----: | ----: | ----: | ------: | -----: |
|       35 | XY    |    110 |         40 |  7.43% | 35.66 | 32.60 |   34.64 |      0 |
|       35 | Three |    312 |         39 |  7.64% | 35.24 | 33.25 |   37.56 |      5 |
|       35 | XY    |    154 |         40 |  5.41% | 34.99 | 31.82 |   38.30 |      1 |
|       35 | Three |    348 |         39 |  6.85% | 34.99 | 32.54 |   35.23 |      1 |

Across these ten 125 TB trials all 8,100,000 sampled pixels passed. Process I/O counters matched the 29,093,875,712 requested bytes. Median GPU utilization ranged from 84% to 88%. To repeat, set each dimension to 50,000, use seed 65370 and count 250. For the second table add `--read-limit 45`, plus `--drive-limit 110` or `--drive-limit 312` for the first two rows.

## Reproduce a row

In Neuroglancer open **HDD → Compare block sizes for a display**. In the portable package open **spindles.html**. Change the viewer time and refresh rate, include scanout and choose **Estimate short stroking** for any travel under 100%. For 15,000 RPM set the short seek time to 0.6 ms. Use 1 ms for 7,200 RPM. In the first table, the two 125 TB rows cap physical reads per jump at 15 and 21 respectively. The other rows use no read limit.

For example, to reproduce the first three-panel row with the [Linux address test](README.md#test-the-addresses-of-a-large-volume), use a shell in the project root and substitute writable scratch directories.

```bash
node hdd/plan.mjs --size 10000x10000x10000 --views xy,xz,yz --panel 960x540 \
  --profile 15k --near-seek-ms 0.6 --software-ms 12 --refresh-hz 240 \
  --include-scanout --optimize --json > plan.json
PYTHONPATH=. python tests/hdd/address_test.py plan.json \
  --count 250 --seed 57131 --scratch /mnt/nvme1 /mnt/nvme2 --output jumps.json
```

For XY, use `--views xy --panel 1920x1080`. Change all dimensions to 20,000 or 50,000 for the larger cubes, without digit separators. Set the profile, refresh rate, viewer allowance, near seek and any read limit to match your row. Omit `--near-seek-ms` for full travel.

For real hardware, [probe a candidate drive](README.md#screen-a-drive-before-packing), [time the array before packing](README.md#test-a-layout-before-packing) and [repeat on the final pack](README.md#check-an-actual-array-in-one-run). Check the reported filesystem span against the estimated travel. Use the slowest measured viewer time to recompute the count. There may be no feasible count at your chosen deadline.

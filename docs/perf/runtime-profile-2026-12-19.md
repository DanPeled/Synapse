# Runtime performance profile (CPython, FRC-focused)

**Date:** 2026-12-19  
**Branch:** `perf/runtime-profile-docs` (from `main` after PRs #340-#343 merged)  
**Scope:** runtime hot paths that affect camera FPS, end-to-end latency, and memory use on real FRC robots.  
**Constraints honored:** no feature/data/accuracy loss, preserve pose timestamps/semantics, keep Python 3.11-3.13 + Windows/Linux/macOS + x86-64/ARM64, no new deps/compilation/platform-specific code.

## Method

- Existing CPU microbenchmarks: `scripts/benchmark_runtime_hotpaths.py` (synthetic frames, CPU-only; excludes camera I/O and network publish).
- Existing `cProfile` wrapper: `scripts/profile_runtime_hotpaths.py`.
- Targeted micro-measurements with `timeit` for merged optimizations (same machine, CPython 3.12, macOS dev host; **ARM64 robot values will differ, direction should hold**).
- Static code-path review of the real frame path: `CameraHandler` -> `RuntimeManager` worker -> `Pipeline.processFrame()` / result publish -> stream publish lane.

Commands (local venv, source on PYTHONPATH):

```bash
PYTHONPATH=synapse_core/src:synapse_net/src:synapse_installer/src:synapse_sim/src:synapse_ui/out \
  .venv/bin/python scripts/benchmark_runtime_hotpaths.py --batches 5 --per-batch 200 --json

PYTHONPATH=synapse_core/src:synapse_net/src:synapse_installer/src:synapse_sim/src:synapse_ui/out \
  .venv/bin/python scripts/profile_runtime_hotpaths.py --batches 3 --per-batch 100 --top 25
```

## Baseline measurements (current `main`)

### CPU microbenchmarks (`benchmark_runtime_hotpaths.py`)

| Benchmark | Median (us) | Notes |
|---|---:|---|
| `settings_lookup` | 0.97 | dict/setting access overhead is negligible. |
| `pipeline_get_resolution` | 0.22 | cached/cheap. |
| `pipeline_process_runtime_calls` | 3.18 | runtime dispatch overhead only (no real processing). |
| `apriltag_filter` | 1.49 | small. |
| `color_create_mask` | 504.06 | HSV threshold + morphology dominates color path. |
| `color_process_frame` | 686.05 | full synthetic 640x480 frame (mask + contours + draw/publish bookkeeping). |
| `color_no_detections` | 640.56 | almost same as normal: work is in mask/contours, not detection count. |
| `yolo_draw_detections` | 144.72 | drawing/overlay only (no model inference). |
| `publish_lane_enqueue` | 2.57 | bounded newest-frame handoff (copy into pooled buffer) is cheap. |
| `publish_lane_enqueue_borrowed` | 0.31 | borrowed-frame handoff avoids copy (good path). |

### Targeted operation measurements

| Operation | Median (us) | Notes |
|---|---:|---|
| empty result pack (old dict/msgpack path style) | 0.674 | pre-#343 equivalent cost. |
| empty result template (current) | 0.410 | ~40% for this operation, but only ~0.28 us/frame saved. |
| no-signal frame 640x480 into buffer (current, warmed) | 6519.53 | disconnected-camera path; dominated by noise/glitch/text, not bar template. |
| color process 640x480 | 687.37 | confirms benchmark. |
| color process 640x480 empty frame | 682.23 | confirms fixed per-frame cost. |
| `cv2.cvtColor` BGR->GRAY 640x480 | 32.07 | relevant to AprilTag preprocessing. |
| `cv2.cvtColor` BGR->HSV 640x480 | 88.27 | relevant to color pipeline. |
| resize 640x480->320x240 INTER_LINEAR | 136.44 |  |
| resize 640x480->320x240 INTER_AREA | 16.77 | cheaper for this downscale on this host; stream code currently uses INTER_LINEAR. |
| `np.copyto` 640x480x3 | 16.22 | full frame copy baseline. |
| frame bytes 640x480x3 | 921,600 B | 0.88 MiB per frame buffer. |
| frame bytes 1280x720x3 | 2,764,800 B | 2.64 MiB per frame buffer. |

### `cProfile` hotspot summary (CPU-only synthetic run)

Top cumulative/self hotspots (from `profile_runtime_hotpaths.py --batches 3 --per-batch 100 --top 25`):

- `ColorPipeline.createMask` / `_fastBinaryMask` / `_legacyBinaryMaskRange` (HSV conversion + morphology): ~57-58% of sampled CPU.
- `ColorPipeline.processFrame`: ~66% cumulative.
- `YOLOPipeline.drawDetections` / `cv2.rectangle`: ~8% (overlay only).
- `publish_lane_enqueue` memcpy (`np.copyto`): ~0.2% in this benchmark (small because benchmark is small-frame and CPU-only).

Interpretation: for CPU-bound vision work, **image processing math dominates**; Python object overhead is mostly noise except where it happens per detection/tag/frame in tight loops.

## Where time/memory/latency actually goes (code-path review)

### 1) Frame capture + camera worker (`camera_handle.py` / `camera_handler.py` / `runtime_handler.py`)

- Frame capture copies into a reusable camera buffer (`SynapseCamera.grabFrame` contract) and tracks capture timestamp; good for latency accounting.
- Stream publish uses a bounded newest-frame lane (`_PublishLane`): avoids queue growth and keeps newest frame, but `enqueue()` copies into pooled buffer; `enqueueBorrowed()` avoids copy when a lease can be held. The common publish path still pays copy/memcpy in places.
- `INTER_LINEAR` is used for stream preview resize (`CameraHandler.STREAM_INTERPOLATION`) with a comment favoring speed over `INTER_AREA`; on this host `INTER_AREA` was faster for the tested downscale, but this is platform/OpenCV-build sensitive and must be validated on robot hardware before changing.

**Memory:** raw frame buffers dominate. A single 1280x720x3 frame is ~2.64 MiB; 640x480 is ~0.88 MiB. Copies (stream lane, recording resize buffer, pipeline scratch, no-signal buffer) multiply this.

### 2) Pipeline processing (`Pipeline.processFrame` / concrete pipelines)

- **Color pipeline** (`color_pipeline.py`): per frame does resize/crop decisions, HSV conversion, threshold/morphology, contour finding, drawing. This is the main CPU cost in the synthetic benchmark. Cost is mostly fixed per frame even with no detections.
- **AprilTag pipeline** (`apriltag_pipeline.py`): grayscale conversion + detector detect + per-tag pose/filter work + optional overlays. Detector cost is native/library-dominated (not visible in Python microbench except wrapper overhead); grayscale/copies/overlay allocations still matter.
- **YOLO pipeline** (`yolo_pipeline.py`): real cost is model inference (native/ULtralytics/OpenCV backend) plus pre/post-processing and drawing. Drawing was measurable; inference is not represented by current benchmark and must be profiled on robot.

### 3) Result packaging + publication (`pipeline.py`, `results_api.py`, `nt_client.py`)

- #343 reduced the common no-detection result-pack path (~0.28 us/frame). Correct but not user-visible FPS.
- Results are still serialized/published per processed frame (msgpack/NT/websocket paths). Coalescing exists for websocket (`Queue`/coalescing tests) but publish work can still contend with frame processing depending on pipeline/runtime structure.
- Avoiding unnecessary work on unchanged/"no detections" states is valuable only when semantics remain identical (hasResults/data keys/timestamps preserved).

### 4) Networking/control plane (`synapse_net`)

- #342 removed lock-held blocking subprocess/join and added bounded discovery cache + bytearray stdout buffer. This reduces jitter/control-path stalls, not camera FPS.
- Remaining risk areas: subprocess/network operations on control actions (expected), any per-request allocations in UI/status endpoints (low frequency), and discovery bursts (now cached).

## Opportunities (ranked, FRC-safe)

### High value (measure on robot first)

1. **Profile on target ARM64 robot with real camera + AprilTag/YOLO workloads** (P0).
   - Use `SYNAPSE_STAGE_PROFILING=1` and `scripts/profile_runtime_hotpaths.py` on representative pipelines.
   - Capture FPS, capture latency, process latency, publish queue drops, CPU%, RSS.
   - Why: dev-host microbenchmarks underrepresent native detector/inference and USB/CSI camera behavior.

2. **Reduce per-frame full-frame copies in the publish path** (P1, medium risk).
   - Audit when `_PublishLane.enqueue()` is used vs `enqueueBorrowed()`; prefer borrowed/lease handoff where lifetime is safe.
   - Keep newest-frame semantics and bounded memory; never block camera worker on slow sink.
   - Expected gain: saves ~0.02-0.1 ms/frame at 640x480 and proportionally more at 720p/1080p per avoided copy, plus less memory bandwidth/GC pressure.

3. **Color pipeline: avoid redundant work when no output/recording consumers need processed BGR** (P1, feature-sensitive).
   - Candidate: keep grayscale/HSV/mask work minimal; skip drawing overlays when stream/recording disabled and only data is needed.
   - Must preserve result data/accuracy and recording/stream behavior when enabled.

4. **AprilTag preprocessing/copy audit** (P1).
   - Reuse grayscale buffers where safe; avoid extra copies from cropping/rotation.
   - Preserve timestamp and detection accuracy; validate on real field images.

5. **YOLO: move/instrument inference off the critical camera loop where safe** (P2, higher risk).
   - Only if profiling shows inference starves capture/publish.
   - Must preserve newest-frame policy, result ordering/sequence semantics, and not grow unbounded queues.

### Medium value / low risk

6. **Resize/interpolation policy validation** (P2).
   - `INTER_AREA` looked faster than `INTER_LINEAR` for 640->320 downscale on this host, but the code chose `INTER_LINEAR` intentionally for preview speed. Re-benchmark on robot OpenCV build before changing.

7. **No-signal path memory churn** (P3).
   - Current path is ~6.5 ms/640x480 but only on disconnected cameras; noise/random text dominates. Not worth risking behavior for normal FPS. If needed, keep deterministic/static text only behind a debug flag.

8. **Allocation hygiene** (P3).
   - Continue `slots=True`/buffer reuse in hot dataclasses/loops when proven by profiler.
   - Avoid per-frame list/dict churn in result builders only when semantics are unchanged.

### Not recommended now (risk/constraint)

- **Python 3.14 / free-threaded / PyPy / JIT claims:** not supported by current pinned native deps/CI matrix; would risk FRC deploy stability.
- **Numba/NumExpr/shared-memory/process frame pipeline:** needs profiling proof and adds operational complexity; risks determinism/newest-frame semantics.
- **Dropping frames/fields/timestamps to save CPU:** violates requirements.
- **Unbounded queues or background threads that can fall behind:** latency/memory hazard on robot.

## Validation checklist for any next optimization

- Run `ruff check` / `pyright` (CI-equivalent scope) and relevant `pytest` suites.
- Compare before/after with `scripts/benchmark_runtime_hotpaths.py` and `scripts/profile_runtime_hotpaths.py`.
- On robot (or closest hardware): measure processed FPS, capture-to-publish latency, CPU%, RSS, and dropped publish frames over 5+ minutes.
- Confirm no change to detection/pose results for representative captured frames (AprilTag field images, color target samples, YOLO sample clip).
- Confirm no new unbounded memory growth (queues, caches keyed by frame/time).

## Summary

The merged PRs removed small, safe overheads (profiling hooks, a few allocations/copies, networking lock/cache hygiene, empty-result packing). The remaining meaningful gains are likely in **frame copies/resize paths, pipeline-specific image conversions, and native detector/inference scheduling**, not Python micro-overhead. Next step should be **on-robot profiling with stage metrics enabled** to pick the highest-value, lowest-risk change.

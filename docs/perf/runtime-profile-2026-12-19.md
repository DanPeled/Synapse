# Runtime performance profile (runtime/core only, CPython, FRC-focused)

**Date:** 2026-12-19  
**Branch:** `perf/runtime-profile-docs` (from `main`, includes merged #340-#343)  
**Scope:** Synapse **runtime/core** frame path (capture -> worker loop -> publish/telemetry -> stream output), not pipeline algorithm internals.  
**Constraints:** preserve behavior/data/timestamps/accuracy, newest-frame semantics, cross-platform (Windows/Linux/macOS, x86-64/ARM64), Python 3.11-3.13, no new deps/compilation/platform-specific code.

## Method

- Code-path review (runtime): `synapse_core/src/synapse/core/runtime_handler.py`, `camera_handler.py`, `camera/camera_handle.py`, `camera/synapse_camera.py`, `pipeline.py` (base runtime contract), `performance.py`, `results_api.py`, `pipeline_handler.py`.
- Existing CPU microbenchmarks (synthetic, CPU-only; excludes camera I/O and network sinks): `scripts/benchmark_runtime_hotpaths.py`.
- Existing `cProfile` wrapper: `scripts/profile_runtime_hotpaths.py`.
- Targeted `timeit` measurements for runtime operations.

Commands:

```bash
PYTHONPATH=synapse_core/src:synapse_net/src:synapse_installer/src:synapse_sim/src:synapse_ui/out \
  .venv/bin/python scripts/benchmark_runtime_hotpaths.py --batches 5 --per-batch 200 --json

PYTHONPATH=synapse_core/src:synapse_net/src:synapse_installer/src:synapse_sim/src:synapse_ui/out \
  .venv/bin/python scripts/profile_runtime_hotpaths.py --iterations 300 --limit 20
```

Measured on macOS dev host, CPython 3.12. Absolute numbers will differ on FRC ARM64/Linux targets; use for direction and prioritize on-robot validation.

## Runtime frame path (what runs per frame)

1. **Capture thread** (`CameraHandle._frameGrabberLoop`): waits for a free buffer (3-buffer pool), grabs into buffer without frame mutex, drops stale queued frame when behind (newest-frame), wakes consumer.
2. **Camera worker** (`RuntimeManager.processCamera`): `grabFrame()` waits up to 20ms on a condition (bounded), returns leased buffer + capture timestamp/latency; bad/empty frames are skipped.
3. **Runtime processing** (`_processAndPublishFrame`): refresh cached FPS limit after mode-generation change, record FPS window, lookup pipeline binding/instance, apply camera orientation fixture (`_fixtureFrameForPipeline`), run pipeline frame contract (`_beginFrame` -> `processFrame` -> `handleResults` -> `_finalizeFrameResult`), send latency (throttled to 1s), publish stream frame, record performance stats, release lease.
4. **Result publication** (pipeline base): `setResults()` wraps in sequence/timestamp envelope; empty result uses pre-serialized template (`serializeEmptyResultEnvelope`); NT/websocket publish paths are guarded/coalesced.
5. **Stream publish** (`CameraHandler.publishFrame` -> `_PublishLane`): bounded 1-slot newest-frame mailbox, producer copies into pooled buffer (`enqueue`) or transfers borrowed camera lease (`enqueueBorrowed`); publisher thread resizes/writes to CSCore sink.
6. **Telemetry/control**: NT/websocket latency/perf messages throttled/coalesced; camera scan thread uses device-signature/adaptive polling; config saves are debounced to a background worker.

## Measured runtime costs (synthetic)

| Runtime operation | Median | Notes |
|---|---:|---|
| runtime dispatch (`pipeline_process_runtime_calls`) | 3.18 us/frame | pipeline lookup/call overhead only; negligible. |
| settings lookup | 0.97 us/call | negligible. |
| resolution lookup | 0.22 us/call | negligible. |
| publish lane enqueue (copy path) | 2.57 us/op | bounded newest-frame handoff; includes pool/copy logic. |
| publish lane enqueue (borrowed lease) | 0.31 us/op | ~8x cheaper handoff; avoids producer-side copy. |
| full frame copy `np.copyto` 640x480x3 | 16.22 us | scales with resolution/pixel count. |
| resize 640x480->320x240 INTER_LINEAR | 136.44 us | current stream preview interpolation. |
| resize 640x480->320x240 INTER_AREA | 16.77 us | host/OpenCV-specific; faster here but must be validated on robot OpenCV build before changing. |
| no-signal frame 640x480 (warmed) | 6519 us | disconnected-camera fallback path only. |
| empty result serialization (old-style equivalent) | 0.674 us/frame | baseline. |
| empty result serialization (current template) | 0.410 us/frame | ~0.26 us/frame saved; correctness-safe, not FPS-visible. |

Memory scale:
- 640x480x3 frame = 921,600 B (~0.88 MiB)
- 1280x720x3 frame = 2,764,800 B (~2.64 MiB)
- Per camera, runtime already carries multiple frame-sized buffers (capture pool, publish-lane pool, stream resize buffer, optional record buffer, optional rotation destination). Copies multiply memory bandwidth pressure.

## Runtime findings / improvement opportunities

### P0 - Measure runtime on target robot (before behavior changes)

Use the existing stage profiler (off by default) on real robot hardware/workloads:

```bash
SYNAPSE_STAGE_PROFILING=1 ...
```

Collect: processed FPS, capture latency, process latency, publish latency, dropped/stale capture frames, dropped/queued/failed stream frames, CPU%, RSS. The current synthetic profile shows Python runtime overhead is small; real robot bottlenecks are likely memory bandwidth (copies/resizes), sink backpressure, and camera/backend timing.

### P1 - Reduce frame copies in the runtime publish path (highest runtime leverage)

Evidence:
- borrowed enqueue is much cheaper than copy enqueue (0.31 us vs 2.57 us for handoff, plus avoided full-frame memcpy = 16.2 us at 640x480; larger at 720p/1080p).
- `publishFrame()` borrows the camera lease only when `processedFrame is cameraFrame`.
- `_fixtureFrameForPipeline()` returns a cached rotated destination buffer when orientation != 0, so rotated cameras cannot use the borrowed path and always pay a publish-lane copy.
- Any runtime path that replaces the frame object (rotation/derived output) forces copy.

Runtime-safe directions (validate carefully):
- Add a runtime-owned reusable "publish buffer" contract for transformed frames (rotation/overlays) so the publish lane can borrow/release without allocating and without holding the camera capture lease.
- Keep bounded newest-frame semantics: only one in-flight borrowed frame per camera, explicit release on replace/stop.
- Preserve zero-copy/low-copy path for unrotated pass-through frames.

Do **not** make publish synchronous or unbounded to avoid copies.

### P1 - Audit resize/stream output cost on robot OpenCV builds

Evidence:
- 640->320 resize cost is material (136 us INTER_LINEAR on this host; 16.8 us INTER_AREA here).
- `CameraHandler.STREAM_INTERPOLATION` is currently `INTER_LINEAR` (intentional choice in code comment).

Action:
- Benchmark both interpolations on target robot (Linux ARM64 OpenCV build) for representative stream sizes.
- Keep preview-quality tradeoff explicit; only switch if robot measurement shows win with acceptable quality.
- Consider skipping resize work when stream resolution already matches source and no FPS overlay is needed (only with identical behavior).

### P1 - Avoid unnecessary runtime work when no consumers need it

Evidence:
- Runtime always builds/publishes stream frames through the lane; recording/stream consumers may be inactive depending on config/state.
- Latency/perf publication is already throttled (good), but frame publish/resize still runs.

Action (behavior-preserving):
- Gate expensive stream resize/overlay/publish when no active stream/record consumer exists for that camera.
- Keep NT result/latency semantics unchanged.
- Ensure "camera connected but no UI stream" still supports on-demand diagnostics as expected.

### P2 - Reduce per-frame runtime overhead in hot loop (small but safe)

Evidence:
- Hot loop does repeated dict lookups / method lookups / optional checks each frame.
- Current measured runtime dispatch overhead is already small (~3 us/frame), so this is low priority.

Safe micro-optimizations only after profiling:
- Cache stable per-camera callables/objects in local variables inside worker loop.
- Avoid repeated attribute/dict lookups in `_processAndPublishFrame` for immutable-per-frame values.
- Keep stage-profiler disabled path branch-predictable (already is).

### P2 - Memory bandwidth / buffer lifecycle hygiene

Evidence:
- Multiple frame-sized buffers per camera; 720p is ~2.64 MiB each.
- Buffer pools are bounded (good) and leases prevent overwrite (good).

Actions:
- Track per-camera peak buffer count/RSS during 5+ minute runs.
- Reuse destination buffers (already done for stream resize, record resize, rotation) consistently; avoid accidental per-frame allocations.
- Prefer in-place operations where semantics are identical.
- Keep capture pool size minimal but sufficient for newest-frame + lease + producer (currently 3; changing needs stress testing).

### P2 - Runtime observability hardening (supports future FPS/latency work)

Evidence:
- Runtime already has `FrameRateMeter`, `CameraPerformanceTracker`, and optional `StageProfiler`; camera handler tracks dropped/queued/failed publish frames.

Actions:
- Standardize a runtime benchmark/report procedure for robot runs (FPS, p50/p95 capture/process/end-to-end latency, drops, RSS).
- Expose/record stage-profiler snapshots in a documented workflow when enabled.
- Add counters only if zero/low overhead when disabled.

## Not recommended (runtime, under constraints)

- Unbounded queues or "latest + backlog" growth (memory/latency risk on robot).
- Blocking camera worker on NT/websocket/recording sinks (would increase latency and drop newest-frame behavior).
- Dropping timestamps/sequence/result fields to reduce work.
- Python-version/runtime-engine changes (PyPy/3.14/free-threaded) or native deps/compiled extensions.
- Process/shared-memory frame pipeline without on-robot profiling proving need.

## Validation checklist for runtime changes

- `ruff check` / CI-equivalent lint/type checks for touched scope.
- Relevant `pytest` suites (runtime/camera/pipeline/results/network as affected).
- `scripts/benchmark_runtime_hotpaths.py` before/after.
- On-robot 5+ minute run: processed FPS, capture/process/total latency p50/p95, capture drops/stale, stream queue drops/failures, CPU%, RSS.
- Confirm unchanged semantics: timestamps/sequence monotonicity, newest-frame behavior, no-result envelopes, NT/websocket payload fields.

![](https://github.com/DanPeled/Synapse/blob/docs/docs/.gitbook/assets/SynapseHeader.png?raw=true)

[![PyPI Downloads](https://static.pepy.tech/badge/synapsefrc)](https://pepy.tech/projects/synapsefrc)

- **Pipeline System:** Organize and manage vision processing tasks efficiently.
- **Multiple Camera Support:** Handle multiple camera inputs simultaneously.
- **NetworkTables Integration:** Post vision results directly to NetworkTables for easy access in FRC dashboards.
- **Global Pipeline Configuration:** Easily configure global pipeline settings.
- **Fast Pipeline Development:** Streamlined workflow for creating and testing new pipelines.
- **Custom Python Pipelines:** Load and run custom Python-based vision pipelines.
- **Realtime Settings:** Adjust settings in real-time through NetworkTables & UI.
- **Dynamic Pipeline Creation:** Create and modify pipelines dynamically.
- **Interactive UI:** A responsive, visual interface for:
  - Viewing live camera feeds
  - Managing and switching between pipelines
  - Tuning pipeline parameters in real-time
  - Monitoring output data and debugging visually
    Designed for intuitive interaction and minimal setup.

[Documentation](https://danpeled.gitbook.io/synapse/)
[Discord Server](https://discord.gg/zHJRV8Stj3)

## Workflow scheduling

Build and test workflows remain automatic. Superseded validation runs are
cancelled when a newer commit arrives on the same branch or pull request.
PR labeling is manual-only under Actions and requires a pull request number.
PyPI publishing runs on `v*` tags. The SynapseLib development release runs
on pushes to `main` that touch the library. Both support manual dispatch.
Desktop manager releases run on `v*` tags. The Linux image workflow checks
builder changes on pull requests and builds all targets on matching pushes
to `main` or `codex/synapse-images-usb`. Manual runs can select a target.
Release tags build and publish all targets.

## Project Structure

- `synapse_core`: Contains the core Python library for Synapse.
- `synapse_net`: Contains the networking library for the runtime, including NetworkTables and socket communication, as well as Protocol Buffers message definitions.
- `synapse_lib` Contains the vendordep library for the robot to communicate with the Synapse runtime.
- `synapse_ui`: Contains the graphical user interface (UI) for interacting with the Synapse runtime.
- `synapse_imager`: Builds release images for coprocessors with the runtime and a sample project preinstalled.
- `synapse_gradle_plugin`: GradleRIO plugin that deploys the Synapse coprocessor project with robot code and runs Synapse simulation alongside robot simulation. Published through [JitPack](https://jitpack.io/#DanPeled/Synapse); see [its README](synapse_gradle_plugin/README.md).

## Direct coprocessor connection

Synapse images support USB gadget mode on boards with a USB device-mode port.
Connect the coprocessor directly to a computer with a USB cable and it appears
as both a USB Ethernet adapter (for SSH, deploy, and the dashboard) and a USB
mass-storage drive (for files). Link-local addressing and multi-interface
discovery mean no manual network setup is needed on Windows, macOS, or Linux.
See [the imager README](synapse_imager/README.md#direct-usb--ethernet-connection-usb-gadget-mode)
for details.

## Performance profiling

Synapse records capture, processing, and end-to-end latency by default. For a
deeper look at where processing time goes, enable optional per-stage timing on
a device or development machine:

```bash
SYNAPSE_STAGE_PROFILING=1 python -m synapse
```

The `stage_profiling_ms` section in performance statistics then reports sample
counts, averages, and P50/P95/P99 timings for frame fixtures, pipeline
execution, result handling, finalization, and publication. It is off by default
so normal runtime overhead stays unchanged.

CPU-only microbenchmarks and profiles are also available:

```bash
python scripts/benchmark_runtime_hotpaths.py --json > before.json
python scripts/profile_runtime_hotpaths.py --case color_process_frame
```

The benchmark excludes camera I/O and result publication so it can be compared
across machines and dependency versions without hardware variance. Use the
stage timers or the multi-camera benchmark scripts for end-to-end measurements.

## License

This project is licensed under the [GNU V3 License](LICENSE).

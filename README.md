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

## Project Structure

- `synapse_core`: Contains the core Python library for Synapse.
- `synapse_net`: Contains the networking library for the runtime, including NetworkTables and socket communication, as well as Protocol Buffers message definitions.
- `synapse_lib` Contains the vendordep library for the robot to communicate with the Synapse runtime.
- `synapse_ui`: Contains the graphical user interface (UI) for interacting with the Synapse runtime.
- `image_builder`: Builds signed Synapse images for coprocessors with the runtime and a sample project preinstalled.
- `synapse_gradle_plugin`: GradleRIO plugin that deploys the Synapse coprocessor project with robot code and runs Synapse simulation alongside robot simulation. Published through [JitPack](https://jitpack.io/#DanPeled/Synapse); see [its README](synapse_gradle_plugin/README.md).

## Direct coprocessor connection

On boards with a device-mode USB-C port (Raspberry Pi 4/5, CM4/CM5, Orange Pi 5
/ 5 Plus, ROCK 5B, Cubie A5E), the Synapse image runs a USB-C Ethernet gadget
(CDC-NCM, with RNDIS as a fallback configuration). Connect the board to a
computer with a USB data cable: the board is `10.12.194.1/28` and runs a DHCP
server on that link, so the computer gets an address automatically and SSH,
deploy, and the dashboard work with no driver installs or network setup on
Windows 11, macOS 15 or later, and Linux. Open http://10.12.194.1:3000 if mDNS
is unavailable. Log in with `root`/`root` or `synapse`/`synapse`.

Boards without a device-mode USB-C port (ROCK 5C, Dragon Q6A/Q8B)
can be connected straight to a computer's Ethernet port instead: with no DHCP
server both ends pick IPv4 link-local addresses, and the board tries
`169.254.194.1` first on its built-in Ethernet. Open http://synapse.local:3000,
or http://169.254.194.1:3000 if mDNS is unavailable.
See [the image builder hardware notes](image_builder/HARDWARE.md#ethernet-and-usb-c)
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

## Linux images

The [Linux image builder](image_builder/README.md) creates Synapse images from
the latest supported Armbian Debian CLI minimal releases for Raspberry Pi 4/5,
Radxa Dragon Q6A, Orange Pi 5 and Orange Pi 5 Plus. The **Synapse Linux images**
GitHub Actions workflow builds selected boards on demand, and builds every
board and attaches the images to the GitHub release on `v*` tags.

## JavaScript development

Use Bun 1.4.5, pinned in `.bun-version` and each frontend's `packageManager`.
In `synapse_ui`, `synapse_sim`, or `synapse_manager`, run
`bun install --frozen-lockfile` followed by `bun run build` or `bun run dev`.
The frontend scripts explicitly use Bun's runtime; a separate Node.js or npm
installation is not required for these project commands. Bun text lockfiles
replace the previous npm and pnpm lockfiles.

CI follows [Bun's official GitHub Actions guide](https://bun.com/guides/runtime/cicd)
using `oven-sh/setup-bun@v2`. GitHub's JavaScript actions retain their own
GitHub-managed runtime; their versions have been updated to use Node.js 24
instead of the deprecated Node.js 20 runtime.

Pi 4 and Pi 5 use one shared `rpi4b` image, as declared in
[Armbian's official reusable-board configuration](https://github.com/armbian/armbian.github.io/blob/main/release-targets/reusable.yml).
The default image workflow builds four artifacts covering the five boards.
Selecting Pi 5 explicitly resolves to the same shared Pi artifact.

## License

This project is licensed under the [GNU V3 License](LICENSE).

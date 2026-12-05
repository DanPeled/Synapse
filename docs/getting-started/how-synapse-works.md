---
description: The big picture of how a Synapse project, runtime, pipelines, and robot code fit together.
icon: diagram-project
---

# How Synapse Works

Synapse is split into a few pieces that talk to each other over your robot's network. You do not need to understand every piece to get started, but knowing the flow makes debugging much easier.

## The big picture

```mermaid
flowchart LR
    A[Camera] --> B[Synapse runtime]
    B --> C[Pipeline]
    C --> D[Results]
    D --> E[NetworkTables]
    E --> F[Robot code / SynapseLib]
    B --> G[Web UI]
    B --> H[Camera stream]
    H --> G
```

1. A **camera** connected to the coprocessor produces frames.
2. The **Synapse runtime** reads those frames and passes each one to the camera's active **pipeline**.
3. The pipeline processes the frame, optionally draws on it, and produces **results**.
4. Results are published to **NetworkTables** (and to the web UI).
5. Your **robot code** reads them through **SynapseLib**.

## The runtime

The runtime is the program that runs on the coprocessor. It is installed as a systemd service called `synapse-runtime`, so it starts automatically when the device boots.

The runtime is responsible for:

- Opening configured cameras.
- Discovering pipeline classes in your project's `pipelines/` folder.
- Running the selected pipeline for each camera.
- Serving the web UI on port `3000`.
- Streaming camera feeds through CameraServer.
- Publishing results and metadata to NetworkTables.
- Saving settings when you change them in the UI.
- Answering UDP discovery pings on port `45454`, so Synapse Manager and `device add` can find the device.

Start it manually with the project's `main.py`:

```bash
python main.py
```

Or pass one of the runtime flags:

```bash
python main.py --sim          # use simulated cameras
python main.py --server       # start a local NetworkTables server
python main.py --headless     # skip the terminal UI
```

{% hint style="info" %}
`--headless` only hides the terminal status display. The web UI and camera streaming still run.
{% endhint %}

### Stopping the runtime

Press `Ctrl+C`, or stop the `synapse-runtime` service, to shut down cleanly. The runtime releases resources in reverse startup order: the runtime (cameras and pipelines), NetworkTables, the UDP device responder, the file server, and finally the WebSocket server. Each step is logged, and a failure in one step does not stop the rest. Most thread joins have a timeout, but the file server's join currently has none, so a stuck file server can still delay shutdown. Python code can call `Synapse.kInstance.shutdown()` to run the same path; `close()` and `cleanup()` are aliases.

## Projects

A **Synapse project** is a normal folder on your development computer. It holds your camera configuration, your pipelines, and the `main.py` that starts the runtime.

```text
my-synapse-project/
├── .synapseproject        # project name and deploy device list
├── main.py                # starts the runtime
├── pyproject.toml         # project metadata
├── pipelines/             # your custom pipeline files
├── deploy/                # extra files copied to the coprocessor
│   └── fmap.json          # AprilTag field map (seeded by the installer; path set by field_map_file)
└── config/                # created by the runtime
    ├── settings.yml
    └── camera_0/
        ├── camera_configs.yml
        └── pipeline_settings.yml
```

When you deploy, the installer:

1. Verifies the device's SSH host key and validates the packaged archives.
2. Uploads your project (Python files and everything inside `deploy/`) and extracts it into a staging folder on the coprocessor.
3. Stops `synapse-runtime`, preserves the existing `~/Synapse/config` folder, and swaps the new deployment into place.
4. Sets up or restarts the `synapse-runtime` service and waits for it to become active.
5. Restores the previous deployment and restarts it if the new one fails to start.

The previous deployment is kept at `~/.synapse-backup-<timestamp>-<pid>` on the device until the next successful deploy.

The `config/` folder is created by the runtime the first time it starts, not by the project creation command.

New projects are seeded with an example `deploy/fmap.json`. The AprilTag pipeline reads the file selected by its **Field Map File** setting (`field_map_file`), which defaults to that path. If the file is missing, the pipeline logs a warning and runs without field poses rather than failing to start.

## Pipelines

A pipeline is a Python class that receives frames and returns a processed frame plus optional results. Every camera has a list of pipelines and one active pipeline at a time.

```mermaid
flowchart LR
    F[Frame] --> P[Pipeline.processFrame]
    P --> V[Frame to display / stream]
    P --> R[Results to NetworkTables]
```

Synapse ships with:

- **AprilTag pipeline** — detects AprilTags and estimates camera/robot pose.
- **Color pipeline** — finds colored objects using HSV thresholds.
- **Object-detection pipeline (YOLO)** — detects objects with an Ultralytics-compatible model; available when the optional extra is installed with `pip install "synapsefrc[yolo]"`.
- **Calibration pipeline** — used internally by the camera calibration screen.

You can add your own by creating a `*_pipeline.py` file in `pipelines/`. Synapse finds it automatically. See [Custom Pipelines](../usage/custom-pipelines/README.md).

## Settings

Pipeline settings are defined in Python with the Settings API. Because the UI is generated from those definitions, a new setting appears in the dashboard without any UI changes.

Settings are validated when they are changed, whether the change comes from:

- The web UI.
- NetworkTables.
- Robot code through SynapseLib.

Settings are saved to `config/camera_<index>/pipeline_settings.yml`.

## Results

There are two kinds of results:

| Kind | How it is sent | Where to read it |
| --- | --- | --- |
| **Final results** | MessagePack frame envelope (`sequence`, `timestamp`, `data`) under `<camera>/data/results` | `SynapseCamera.getAllUnreadResults(...)` for every frame, or `getResults(...)` / `getLatestResults(...)` for the newest |
| **Auxiliary values** | Plain primitive values under `<camera>/data/<key>` | The `<camera>/data` table in NetworkTables, or the UI |

Final results are compact and typed. Every processed frame produces an envelope, including frames with no detections; those have an empty `data` payload. Auxiliary values are human-readable in NetworkTables and useful for debugging.

## Robot code

Robot code never talks to the runtime directly. It talks to NetworkTables through **SynapseLib**:

```java
SynapseCamera camera = new SynapseCamera("camera0", "Synapse");

for (var frame : camera.getAllUnreadResults(SynapsePipelineType.kApriltag)) {
  frame.data.ifPresent(result -> {
    // frame.sequence and frame.timestamp describe the frame
  });
}
```

SynapseLib also lets you change settings and read latency values. See [SynapseLib](../robot-interfacing/synapse-bridge/README.md).

## Network layout

```mermaid
flowchart TB
    subgraph Robot
        R[Robot controller<br/>NetworkTables server]
        C[Coprocessor<br/>Synapse runtime]
        CAM[Cameras]
    end
    L[Laptop<br/>Web UI + Synapse Manager]
    CAM --> C
    C <-->|NetworkTables| R
    L <-->|HTTP port 3000 / WebSocket 8765| C
    L <-->|SSH / deploy| C
    L <-->|UDP 45454 discovery| C
```

- The **robot controller** (SystemCore in the 2027 examples) hosts the NetworkTables server during a match.
- The **coprocessor** connects to that server using its team number.
- Your **laptop** opens the web UI at `http://<coprocessor-ip>:3000`.

When you work without a robot, use `--server` to start a local NetworkTables server, or `--sim` to connect to the WPILib simulation server. See [Working without a robot](../usage/working-without-a-robot.md).

## Next steps

- [Installing Software](installing-software.md)
- [Quick Start](quick-start/README.md)
- [Project Management](../usage/project-management/README.md)
- [UI Interaction](../usage/built-in-pipelines-1/README.md)

---
icon: server
---

# NetworkTables API

Synapse publishes everything over NetworkTables. SynapseLib wraps this API, but you can also read the tables directly from a dashboard, a logging tool, or your own code.

{% hint style="warning" %}
The raw API is stable enough for reading, but some values are binary. Use [SynapseLib](../robot-interfacing/synapse-bridge/README.md) for typed results, automatic MessagePack decoding, and type-safe settings.
{% endhint %}

## Table layout

Everything lives under the root table configured on the **Settings** page. The default is `Synapse`.

```text
Synapse/
├── version              string
├── web_ui               string
├── metrics              double[]
└── <camera-name>/
    ├── pipeline         int
    ├── pipeline_type    string
    ├── record           bool
    ├── view_id          string
    ├── captureLatency   double
    ├── processLatency   double
    ├── data/
    │   ├── results      raw (MessagePack frame envelope)
    │   └── <key>        any supported value
    └── settings/
        ├── <key>        setting value
        └── ...
```

`<camera-name>` is the camera nickname from the dashboard. Renaming a camera changes this subtable.

## Root keys

| Key | Type | Description |
| --- | --- | --- |
| `version` | `string` | Synapse runtime version |
| `web_ui` | `string` | Dashboard address as `<ip>:3000` |
| `metrics` | `double[]` | Hardware metrics, updated periodically |

### Metrics array

| Index | Metric | Unit |
| --- | --- | --- |
| `0` | CPU temperature | °C |
| `1` | CPU usage | % |
| `2` | Total memory | MB |
| `3` | Uptime | seconds |
| `4` | GPU memory split | MB (`0` when unavailable) |
| `5` | Used RAM | MB |
| `6` | Used disk | % |
| `7` | NPU usage | % (`0` when unavailable) |

Unsupported metrics report `0`, `-1`, or `0.0` depending on the platform. See the [Settings Page](../usage/built-in-pipelines-1/settings-page.md) for the same values in the dashboard.

## Camera keys

| Key | Type | Description |
| --- | --- | --- |
| `pipeline` | `int` | Active pipeline index. Write to switch pipelines. |
| `pipeline_type` | `string` | Pipeline type name, such as `ApriltagPipeline` or `MyPipeline` |
| `record` | `bool` | Recording state. Write to start or stop recording. |
| `view_id` | `string` | Dashboard view selector |
| `captureLatency` | `double` | Time from the camera timestamp until the runtime picks up the frame, in seconds |
| `processLatency` | `double` | Pipeline processing time in seconds |
| `data/results` | `raw` | MessagePack frame envelope `{sequence, timestamp, data}` for every processed frame |
| `data/<key>` | Any | Auxiliary value published with `setDataValue` |
| `settings/<key>` | Any | Setting value, only when settings publishing is enabled |

`captureLatency` and `processLatency` are separate. Capture latency covers the wait between the camera capturing a frame and the runtime starting work on it. Process latency is only the time the pipeline spent on that frame. Add them for a rough idea of how old the result is when robot code reads it.

Each camera subtable is created from the camera nickname. For example, a camera named `camera0` publishes under `Synapse/camera0`.

For the AprilTag pipeline, `data/tag_id` is the ID of the tag selected by `target_strategy`. It is written only when the selected target changes, and it is set to `-1` when there is no target. Do not expect it to be re-published on every frame. The selected tag's screen-space data is also included as `target` in the result payload.

## Reading values

{% tabs %}
{% tab title="Java" %}
```java
import edu.wpi.first.networktables.NetworkTableInstance;

var root = NetworkTableInstance.getDefault().getTable("Synapse");
var camera = root.getSubTable("camera0");

long pipeline = camera.getEntry("pipeline").getInteger(-1);
String type = camera.getEntry("pipeline_type").getString("unknown");
double latency = camera.getEntry("processLatency").getDouble(0.0);
boolean recording = camera.getEntry("record").getBoolean(false);

boolean hasResults = camera
    .getSubTable("data")
    .getEntry("hasResults")
    .getBoolean(false);
```
{% endtab %}

{% tab title="Python" %}
```python
from ntcore import NetworkTableInstance

root = NetworkTableInstance.getDefault().getTable("Synapse")
camera = root.getSubTable("camera0")

pipeline = camera.getEntry("pipeline").getInteger(-1)
pipeline_type = camera.getEntry("pipeline_type").getString("unknown")
latency = camera.getEntry("processLatency").getDouble(0.0)
recording = camera.getEntry("record").getBoolean(False)

has_results = (
    camera.getSubTable("data")
    .getEntry("hasResults")
    .getBoolean(False)
)
```
{% endtab %}
{% endtabs %}

Always pass a default. Before the runtime publishes a key, the entry exists but has no value of that type.

## Reading final results

`data/results` is a `raw` entry. Every processed frame publishes one MessagePack **envelope** with three keys:

| Key | Type | Meaning |
| --- | --- | --- |
| `sequence` | `int` | Per-camera frame counter. It increases for every processed frame, so gaps mean frames were dropped |
| `timestamp` | `float` | Frame **capture time**, in seconds |
| `data` | any or `null` | The pipeline payload, or `null` for a frame with no result |

The runtime publishes an envelope for every frame, including frames where the pipeline found nothing. A frame with no detections has `data: null`; it is not an empty result object, and `data/results` is not cleared.

NetworkTables stores only the latest value per topic. To read every frame, use a queued subscriber or SynapseLib, which subscribes with a queue. Reading the entry with `getRaw` gives you the newest envelope only.

`camera.getResults(...)` (Java) and `getLatestResults(...)` (Python) decode the newest envelope and return its `data` payload. `getAllUnreadResults(...)` drains the queued envelopes and returns a frame result with `sequence`, `timestamp`, and decoded `data` for each one.

To decode an envelope by hand:

{% tabs %}
{% tab title="Java" %}
```java
import com.fasterxml.jackson.core.type.TypeReference;
import java.util.Map;

byte[] raw = camera
    .getSubTable("data")
    .getEntry("results")
    .getRaw(new byte[0]);

if (raw.length > 0) {
  var mapper = new com.fasterxml.jackson.databind.ObjectMapper(
      new org.msgpack.jackson.dataformat.MessagePackFactory());

  Map<String, Object> envelope = mapper.readValue(
      raw, new TypeReference<Map<String, Object>>() {});

  long sequence = ((Number) envelope.get("sequence")).longValue();
  double timestamp = ((Number) envelope.get("timestamp")).doubleValue();
  Object payload = envelope.get("data"); // null when there was no result
}
```

In practice, use `camera.getResults(...)` or `camera.getAllUnreadResults(...)` rather than decoding by hand.
{% endtab %}

{% tab title="Python" %}
```python
import msgpack

raw = camera.getSubTable("data").getEntry("results").getRaw(b"")
if raw:
    envelope = msgpack.loads(raw, raw=False)
    sequence = envelope["sequence"]
    timestamp = envelope["timestamp"]  # capture time, in seconds
    payload = envelope["data"]         # None when there was no result
```

In practice, use `camera.getLatestResults(...)` or `camera.getAllUnreadResults(...)` rather than decoding by hand.
{% endtab %}
{% endtabs %}

{% hint style="info" %}
Older raw payloads without an envelope still decode through SynapseLib. The libraries detect whether the MessagePack value has `sequence`/`timestamp`/`data` keys and fall back to treating the whole value as the result.
{% endhint %}

{% hint style="info" %}
MessagePack fields that could not be computed may be `null`. In AprilTag results, `target` is `null` when no target is selected, `cameraEstimate_fieldSpace` is `null` when field-pose publishing is disabled or no pose estimate is available, and `reprojection_error` is `0.0` in that case. Decode those fields as optional and check them before converting to a WPILib pose. Other pipelines may also publish nullable fields, such as object-detection `position3D`.
{% endhint %}

## Writing values

NetworkTables writes are picked up by the runtime:

| Key | Effect |
| --- | --- |
| `<camera>/pipeline` | Switch the active pipeline |
| `<camera>/record` | Start or stop recording |
| `<camera>/settings/<key>` | Change a setting, when settings publishing is enabled |

Settings writes are validated by the runtime. Invalid values are rejected. Changes are applied immediately but are only saved to disk when you press **Save** in the dashboard.

{% hint style="warning" %}
The dashboard and NetworkTables can both change settings. If you write settings from robot code every loop, you will fight the dashboard and any other writer. Write only when the value actually needs to change.
{% endhint %}

## When to use SynapseLib instead

| Task | Raw NetworkTables | SynapseLib |
| --- | --- | --- |
| Read a quick flag | Fine | Fine |
| Decode AprilTag results | Error-prone | `getResults(...)` / `getAllUnreadResults(...)` |
| Read every frame | Queued subscriber required | `getAllUnreadResults(...)` |
| Read latency | Fine | `getProcessLatency()` |
| Change a pipeline | Fine | `setPipeline(...)` |
| Type-safe settings | Manual typing | `getSetting(Setting<T>)` |
| Recording control | Fine | `setRecordStatus(...)` |

## Next steps

- [SynapseLib](../robot-interfacing/synapse-bridge/README.md)
- [Custom Pipeline Data](../robot-interfacing/synapse-bridge/custom-pipeline-data.md)
- [Sending Results](../usage/custom-pipelines/sending-results.md)
- [Known Issues](known-issues.md)

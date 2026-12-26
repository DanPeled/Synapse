# Synapse Example Project

A ready-to-run Synapse project. Start it with:

```bash
python main.py
```

Pipelines in `pipelines/*_pipeline.py` are discovered automatically and can be
selected in the Synapse UI.

## Conditional settings example

`pipelines/bounded_settings_pipeline.py` demonstrates
`Setting.disabledIf(bounded=[...], check=...)`:

```python
sweep_speed = settingField(
    NumberConstraint(10, 200, 5),
    default=60,
    category="Bounded Settings",
).disabledIf(
    bounded=[mode],
    check=lambda api: int(api.getValue(mode)) != SWEEP,
)
```

`check` receives the current `SettingsAPI` and returns `True` when the setting
should be disabled. Dependencies can be `Setting` objects or setting keys, and
can include more than one setting:

```python
fast_sweep_warning = settingField(
    BooleanConstraint(),
    default=True,
    category="Bounded Settings",
).disabledIf(
    bounded=[mode, sweep_speed],
    check=lambda api: (
        int(api.getValue(mode)) != SWEEP
        or int(api.getValue(sweep_speed)) <= 100
    ),
)
```

Disabled settings are re-evaluated whenever a setting changes and are hidden
from the UI (also reported in `PipelineProto.disabled_settings`). Select
`BoundedSettingsExamplePipeline` and switch `mode` between `Static` and `Sweep`
to see the dependent settings appear and disappear.

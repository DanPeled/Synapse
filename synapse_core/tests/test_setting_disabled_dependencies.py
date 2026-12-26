# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import importlib.util
from pathlib import Path

from synapse.core.pipeline import Pipeline, pipelineToProto
from synapse.core.results_api import PipelineResult
from synapse.core.settings_api import (
    BooleanConstraint,
    NumberConstraint,
    PipelineSettings,
    SettingsAPI,
    settingField,
)
from synapse_net.generated.messages.v1 import (
    MessageProto,
    MessageTypeProto,
    PipelineProto,
    SetDisabledSettingsMessageProto,
)
from synapse_net.socketServer import createMessage


class DependentSettings(PipelineSettings):
    setting1 = settingField(NumberConstraint(0, 10), 1)
    setting2 = settingField(NumberConstraint(0, 10), 2)
    mySetting = settingField(BooleanConstraint(), True).disabledIf(
        bounded=[setting1, setting2],
        check=lambda api: (
            api.getValue(DependentSettings.setting1)
            == api.getValue(DependentSettings.setting2)
        ),
    )
    secondDependent = settingField(BooleanConstraint(), True).disabledIf(
        bounded=["setting2"],
        check=lambda api: api.getValue("setting2") == 2,
    )


class DependentPipeline(Pipeline[DependentSettings, PipelineResult]):
    def __init__(self, settings: DependentSettings):
        super().__init__(settings)

    def processFrame(self, img, timestamp: float):
        return None


def test_disabled_if_disables_when_check_matches_and_recomputes_on_change():
    settings = DependentSettings()

    # 1 != 2 initially, so only secondDependent is disabled.
    assert settings.getDisabledSettings() == ["secondDependent"]

    settings.setSetting("setting1", 2)
    assert settings.getDisabledSettings() == ["mySetting", "secondDependent"]

    settings.setSetting("setting2", 3)
    assert settings.getDisabledSettings() == []

    settings.setSetting("setting2", 2)
    assert settings.getDisabledSettings() == ["mySetting", "secondDependent"]

    # Loading from a config map must also produce the correct disabled state.
    loaded = DependentSettings({"setting1": 2, "setting2": 2})
    assert loaded.getDisabledSettings() == ["mySetting", "secondDependent"]

    loaded.resetToDefaults()
    assert loaded.getDisabledSettings() == ["secondDependent"]


def test_disabled_if_skips_missing_dependencies_and_survives_check_errors():
    api = SettingsAPI()
    target = settingField(BooleanConstraint(), True)
    target.key = "target"
    target.disabledIf(
        bounded=["missing"],
        check=lambda _: True,
    )
    api.addSetting(target)
    assert api.getDisabledSettings() == []

    target.disabledIf(bounded=["target"], check=lambda _: bool(1 / 0))
    api.addSetting(target)
    assert api.getDisabledSettings() == []


def test_pipeline_proto_and_disabled_settings_message_carry_disabled_keys():
    settings = DependentSettings({"setting1": 2, "setting2": 2})
    pipeline = DependentPipeline(settings)

    proto = pipelineToProto(pipeline, 3, 4)
    assert isinstance(proto, PipelineProto)
    assert proto.disabled_settings == ["mySetting", "secondDependent"]

    # Wire round-trip matches the TypeScript codec field numbers.
    assert PipelineProto().parse(bytes(proto)).disabled_settings == [
        "mySetting",
        "secondDependent",
    ]

    settings.setSetting("setting2", 5)
    assert pipelineToProto(pipeline, 3, 4).disabled_settings == []

    raw = createMessage(
        MessageTypeProto.SET_DISABLED_SETTINGS,
        SetDisabledSettingsMessageProto(
            pipeline_index=3,
            cameraid=4,
            disabled_settings=["mySetting"],
        ),
    )
    message = MessageProto().parse(raw)
    assert message.type == MessageTypeProto.SET_DISABLED_SETTINGS
    assert message.set_disabled_settings.pipeline_index == 3
    assert message.set_disabled_settings.cameraid == 4
    assert message.set_disabled_settings.disabled_settings == ["mySetting"]


def test_bounded_settings_example_pipeline():
    example = (
        Path(__file__).resolve().parents[2]
        / "examples/synapseproject/pipelines/bounded_settings_pipeline.py"
    )
    spec = importlib.util.spec_from_file_location(
        "bounded_settings_pipeline_example", example
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    settings = module.BoundedSettingsExampleSettings()
    assert settings.getDisabledSettings() == ["sweep_speed", "fast_sweep_warning"]

    settings.setSetting("mode", 1)  # SWEEP
    assert settings.getDisabledSettings() == [
        "fast_sweep_warning",
        "draw_center_crosshair",
    ]

    settings.setSetting("sweep_speed", 120)
    assert settings.getDisabledSettings() == ["draw_center_crosshair"]

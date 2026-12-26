# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

from pathlib import Path
from unittest.mock import MagicMock, patch

from synapse.core.pipeline import Pipeline, pipelineToProto
from synapse.core.pipeline_handler import PipelineHandler
from synapse.core.results_api import PipelineResult
from synapse.core.runtime_handler import RuntimeManager
from synapse.core.settings_api import (
    BooleanConstraint,
    CameraSettings,
    NumberConstraint,
    PipelineSettings,
    settingField,
    settingValueToProto,
)
from synapse.core.synapse import Synapse
from synapse_net.generated.messages.v1 import (
    MessageProto,
    MessageTypeProto,
    PipelineProto,
    SetPipelineTypeMessageProto,
    SetPipleineSettingMessageProto,
)
from synapse_net.socketServer import createMessage


class OldSettings(PipelineSettings):
    old_flag = settingField(BooleanConstraint(), False)


class NewSettings(PipelineSettings):
    mode = settingField(NumberConstraint(0, 1), 0)
    dependent = settingField(BooleanConstraint(), True).disabledIf(
        bounded=[mode],
        check=lambda api: int(api.getValue("mode")) == 0,
    )


class OldPipeline(Pipeline[OldSettings, PipelineResult]):
    def __init__(self, settings: OldSettings):
        super().__init__(settings)

    def processFrame(self, img, timestamp: float):
        return None


class NewPipeline(Pipeline[NewSettings, PipelineResult]):
    def __init__(self, settings: NewSettings):
        super().__init__(settings)

    def processFrame(self, img, timestamp: float):
        return None


def _makeHandler() -> PipelineHandler:
    handler = PipelineHandler(Path("."))
    handler.pipelineTypesViaName = {
        "OldPipeline": OldPipeline,
        "NewPipeline": NewPipeline,
    }
    oldSettings = OldSettings({"old_flag": True})
    oldPipeline = OldPipeline(oldSettings)
    oldPipeline.name = "My Pipeline"
    oldPipeline.pipelineIndex = 2
    oldPipeline.cameraIndex = 0
    cameraSettings = CameraSettings()
    oldPipeline.cameraSettings = cameraSettings

    handler.pipelineInstanceBindings[0] = {2: oldPipeline}
    handler.pipelineSettings[0] = {2: oldSettings}
    handler.pipelineTypeNames[0] = {2: "OldPipeline"}
    handler.pipelineNames[0] = {2: "My Pipeline"}
    handler.cameraPipelineSettings[0] = {2: cameraSettings}
    return handler


def test_set_pipeline_type_replaces_settings_and_notifies_ui():
    handler = _makeHandler()
    old = handler.getPipeline(2, 0)
    assert old is not None
    cameraSettings = old.getCameraSettings()
    events = []
    handler.onAddPipeline.add(lambda idx, inst, cam: events.append((idx, inst, cam)))

    new = handler.setPipelineType(2, 0, "NewPipeline")

    assert isinstance(new, NewPipeline)
    assert isinstance(handler.getPipelineSettings(2, 0), NewSettings)
    assert handler.pipelineTypeNames[0][2] == "NewPipeline"
    assert new.name == "My Pipeline"
    assert new.pipelineIndex == 2
    assert new.cameraIndex == 0
    assert new.getCameraSettings() is cameraSettings
    assert events == [(2, new, 0)]

    proto = pipelineToProto(new, 2, 0)
    assert proto.type == "NewPipeline"
    assert proto.disabled_settings == ["dependent"]
    assert "old_flag" not in proto.settings_values

    # Updating the new setting broadcasts the updated disabled state.
    new.settings.setSetting("mode", 1)
    assert pipelineToProto(new, 2, 0).disabled_settings == []


def test_set_pipeline_type_ignores_invalid_requests_and_keeps_identical_type():
    handler = _makeHandler()
    old = handler.getPipeline(2, 0)
    events = []
    handler.onAddPipeline.add(lambda idx, inst, cam: events.append((idx, inst, cam)))

    assert handler.setPipelineType(2, 0, "DoesNotExist") is None
    assert handler.setPipelineType(99, 0, "NewPipeline") is None
    assert handler.setPipelineType(2, 0, "OldPipeline") is old
    assert events == []
    assert handler.getPipeline(2, 0) is old


def test_update_setting_targets_requested_pipeline():
    with patch("synapse.core.runtime_handler.CameraHandler", return_value=MagicMock()):
        manager = RuntimeManager(Path("."))

    targetPipeline = MagicMock()
    targetPipeline.pipelineIndex = 5
    targetPipeline.getCameraSettings.return_value = CameraSettings()
    targetSettings = NewSettings({"mode": 1})
    activePipeline = MagicMock()
    activePipeline.pipelineIndex = 2
    activePipeline.getCameraSettings.return_value = CameraSettings()

    manager.pipelineBindings = {0: 2}
    manager.pipelineHandler.getPipeline = MagicMock(
        side_effect=lambda idx, cam: {2: activePipeline, 5: targetPipeline}[idx]
    )
    manager.pipelineHandler.getPipelineSettings = MagicMock(
        side_effect=lambda idx, cam: {2: OldSettings(), 5: targetSettings}[idx]
    )
    setattr(manager, "_RuntimeManager__sendSettingsInNT", True)
    changes = []
    manager.onSettingChanged.add(
        lambda prop, value, camera, pipeline: changes.append(
            (prop, value, camera, pipeline)
        )
    )
    with patch("synapse.core.runtime_handler.getCameraTable") as getTable:
        manager.updateSetting("mode", 0, 0, pipelineIndex=5)

    targetPipeline.setSetting.assert_called_once_with("mode", 0)
    targetPipeline.onSettingChanged.assert_called_once()
    activePipeline.setSetting.assert_not_called()
    getTable.assert_not_called()
    assert changes == [("mode", 0, 0, 5)]


def test_on_setting_changed_broadcasts_disabled_settings_for_target_pipeline():
    synapse = object.__new__(Synapse)
    synapse.runtimeHandler = MagicMock()
    synapse.runtimeHandler.pipelineBindings = {0: 2}
    synapse.ntClient = MagicMock()
    synapse.websocket = MagicMock()
    pipeline = NewPipeline(NewSettings({"mode": 0}))
    synapse.runtimeHandler.pipelineHandler.getPipeline.return_value = pipeline

    with patch.object(Synapse, "kInstance", synapse, create=True):
        synapse.setupRuntimeCallbacks()
        callback = synapse.runtimeHandler.onSettingChanged.add.call_args.args[0]
        callback("mode", 1, 0, 5)

    synapse.runtimeHandler.pipelineHandler.getPipeline.assert_called_once_with(5, 0)
    message = MessageProto().parse(synapse.websocket.sendToAllSync.call_args.args[0])
    assert message.type == MessageTypeProto.SET_DISABLED_SETTINGS
    assert message.set_disabled_settings.pipeline_index == 5
    assert message.set_disabled_settings.cameraid == 0
    assert message.set_disabled_settings.disabled_settings == ["dependent"]


def test_handle_message_routes_type_change_and_setting_to_pipeline_index():
    synapse = object.__new__(Synapse)
    synapse.runtimeHandler = MagicMock()
    synapse.runtimeHandler.pipelineBindings = {0: 2}

    with patch.object(Synapse, "kInstance", synapse, create=True):
        synapse.handleMessage(
            None,
            MessageProto(
                type=MessageTypeProto.SET_TYPE_FOR_PIPELINE,
                set_pipeline_type=SetPipelineTypeMessageProto(
                    new_type="NewPipeline", pipeline_index=2, cameraid=0
                ),
            ),
        )
        synapse.runtimeHandler.pipelineHandler.setPipelineType.assert_called_once_with(
            2, 0, "NewPipeline"
        )
        synapse.runtimeHandler.setPipelineByIndex.assert_called_once_with(0, 2)
        synapse.runtimeHandler.save.assert_called_once()

        synapse.handleMessage(
            None,
            MessageProto(
                type=MessageTypeProto.SET_SETTING,
                set_pipeline_setting=SetPipleineSettingMessageProto(
                    setting="mode",
                    value=settingValueToProto(1),
                    pipeline_index=5,
                    cameraid=0,
                ),
            ),
        )
        synapse.runtimeHandler.updateSetting.assert_called_once()
        assert synapse.runtimeHandler.updateSetting.call_args.args == ("mode", 0, 1)
        assert synapse.runtimeHandler.updateSetting.call_args.kwargs == {
            "pipelineIndex": 5
        }


def test_add_pipeline_wire_message_round_trip():
    raw = createMessage(
        MessageTypeProto.ADD_PIPELINE,
        PipelineProto(
            index=2,
            cameraid=0,
            name="My Pipeline",
            type="NewPipeline",
            disabled_settings=["dependent"],
        ),
    )
    message = MessageProto().parse(raw)
    assert message.type == MessageTypeProto.ADD_PIPELINE
    assert message.pipeline_info.disabled_settings == ["dependent"]

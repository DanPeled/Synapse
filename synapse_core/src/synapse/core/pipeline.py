# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import lru_cache
from typing import (
    Any,
    Callable,
    Dict,
    Generic,
    Hashable,
    Iterable,
    List,
    Optional,
    Tuple,
    Type,
    TypeVar,
    Union,
    cast,
    overload,
)

from ntcore import GenericPublisher, NetworkTable, Value
from synapse_net.generated.messages.v1 import (
    MessageTypeProto,
    PipelineProto,
    PipelineResultProto,
)
from synapse_net.socketServer import WebSocketServer

from ..log import createMessage, err, warn
from ..stypes import CameraID, Frame, PipelineID, Resolution, ResolutionString
from .camera.synapse_camera import SynapseCamera
from .camera_factory import CalibrationData, CameraConfig
from .global_settings import GlobalSettings
from .results_api import (
    PipelineResult,
    parsePipelineResult,
    serializeEmptyResultEnvelope,
    serializePipelineResult,
)
from .settings_api import (
    CameraSettings,
    PipelineSettings,
    Setting,
    SettingsAPI,
    SettingsValue,
    TConstraintType,
    TSettingValueType,
    settingValueToProto,
)

FrameResult = Optional[Frame]


def _makeNtValue(value: Any, isMsgpack: bool) -> Value:
    if isMsgpack:
        return Value.makeRaw(value)

    if isinstance(value, bool):
        return Value.makeBoolean(value)
    if isinstance(value, int):
        return Value.makeInteger(value)
    if isinstance(value, float):
        return Value.makeDouble(value)
    if isinstance(value, str):
        return Value.makeString(value)
    if isinstance(value, bytes):
        return Value.makeRaw(value)
    if isinstance(value, tuple) or isinstance(value, list):
        if all(isinstance(x, float) for x in value):
            return Value.makeDoubleArray(list(value))
        if all(isinstance(x, int) for x in value):
            return Value.makeIntegerArray(list(value))
        if all(isinstance(x, bool) for x in value):
            return Value.makeBooleanArray(list(value))
        if all(isinstance(x, str) for x in value):
            return Value.makeStringArray(list(value))

    raise TypeError(f"Unsupported NT value type: {type(value)}")


def isFrameResult(value: object) -> bool:
    if value is None or isinstance(value, Frame):
        return True
    if isinstance(value, Iterable):
        return all(isinstance(f, Frame) for f in value)
    return False


TSettingsType = TypeVar("TSettingsType", bound=PipelineSettings)
TResultType = TypeVar("TResultType", bound=PipelineResult)

PipelineProcessFrameResult = FrameResult

DataTableKey = "data"
ResultsTopicKey = "results"


class Pipeline(ABC, Generic[TSettingsType, TResultType]):
    __is_enabled__ = True
    ntTable: Optional[NetworkTable] = None

    _ntDataTable: Optional[NetworkTable] = None
    _ntPublishers: Dict[str, GenericPublisher] = {}

    @abstractmethod
    def __init__(self, settings: TSettingsType):
        self.settings: TSettingsType = settings
        self.cameraSettings: CameraSettings = CameraSettings()
        self.cameraIndex: CameraID = -1
        self.pipelineIndex: PipelineID = -1
        self.name: str = "new pipeline"

        self._ntDataTable = None
        self._ntPublishers = {}
        self._wsCoalesceKeys: Dict[str, tuple[int, int, Hashable]] = {}
        self._resolutionCache: Optional[Tuple[str, Resolution]] = None
        # Camera workers publish results while the command/NT threads rebind
        # pipelines and clear these caches. One reentrant lock keeps publisher
        # creation, close and use serialized without blocking message encoding.
        self._ntLock = threading.RLock()

        # Per-frame result metadata. The runtime updates these before each
        # processFrame() call so setResults() can wrap every published result in
        # a sequence/timestamp envelope, and publish every frame even when the
        # pipeline reports no detections.
        self._frameSequence: int = 0
        self._frameTimestamp: float = 0.0
        self._resultPublishedThisFrame: bool = False

    def bind(self, cameraIndex: CameraID, camera: SynapseCamera):
        self.invalidateCachedEntries()
        self.cameraIndex = cameraIndex

        self.cameraSettings.fromCamera(camera)

    @abstractmethod
    def processFrame(self, img, timestamp: float) -> PipelineProcessFrameResult:
        pass

    def _beginFrame(self, timestamp: float, sequence: int) -> None:
        """Reset per-frame result state before ``processFrame`` runs.

        The runtime calls this for every frame. Pipelines may call
        ``setResults(None)`` to explicitly publish an empty result, but if they
        publish nothing at all the runtime will emit an empty-frame envelope so
        consumers can distinguish "no detections" from "no new data".
        """
        self._frameTimestamp = timestamp
        self._frameSequence = sequence
        self._resultPublishedThisFrame = False

    def _finalizeFrameResult(self) -> None:
        """Publish an empty envelope if the pipeline produced no result."""
        if not self._resultPublishedThisFrame:
            self._publishResultEnvelope(None)

    def close(self) -> None:
        """Release resources owned by this pipeline.

        Pipelines that hold native resources should override this method and
        call ``super().close()`` after releasing them.
        """
        self.invalidateCachedEntries()

    def invalidateCachedEntries(self) -> None:
        with self._ntLock:
            publishers = list(self._ntPublishers.values())
            self._ntPublishers.clear()
            self._ntDataTable = None
            self._wsCoalesceKeys.clear()
            for pub in publishers:
                try:
                    close = getattr(pub, "close", None)
                    if close is not None:
                        close()
                except Exception:
                    pass

    def _getDataTable(self) -> Optional[NetworkTable]:
        if not self.ntTable:
            return None
        if self._ntDataTable is None:
            self._ntDataTable = self.ntTable.getSubTable(DataTableKey)
        return self._ntDataTable

    def _ntTypeString(self, value: Any, isMsgpack: bool) -> str:
        if isMsgpack:
            return "raw"
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, int):
            return "int"
        if isinstance(value, float):
            return "double"
        if isinstance(value, str):
            return "string"
        if isinstance(value, bytes):
            return "raw"
        if isinstance(value, tuple) or isinstance(value, list):
            if all(isinstance(x, float) for x in value):
                return "double[]"
            if all(isinstance(x, int) for x in value):
                return "int[]"
            if all(isinstance(x, bool) for x in value):
                return "boolean[]"
            if all(isinstance(x, str) for x in value):
                return "string[]"
        raise TypeError(f"Unsupported NT type: {type(value)}")

    def _getPublisherLocked(
        self, key: str, typeString: str
    ) -> Optional[GenericPublisher]:
        """Return a publisher with ``_ntLock`` already held by the caller."""
        pub = self._ntPublishers.get(key)
        if pub:
            return pub

        table = self._getDataTable()
        if not table:
            return None

        topic = table.getTopic(key)
        pub = topic.genericPublish(typeString)
        self._ntPublishers[key] = pub
        return pub

    def _getPublisher(self, key: str, typeString: str) -> Optional[GenericPublisher]:
        with self._ntLock:
            return self._getPublisherLocked(key, typeString)

    def setDataValue(self, key: str, value: Any, isMsgpack: bool = False) -> None:
        if isinstance(value, bytes):
            # Result envelopes arrive already msgpack-encoded. Parsing them
            # would allocate an intermediate tree that is immediately discarded.
            parsed = value
        elif isinstance(value, (int, float, str, bool)):
            parsed = value
        elif isinstance(value, (list, tuple)):
            parsed = tuple(value)
        else:
            parsed = parsePipelineResult(value)

        typeString = self._ntTypeString(parsed, isMsgpack)
        ws = WebSocketServer.kInstance

        with self._ntLock:
            pub = self._getPublisherLocked(key, typeString)
            if pub:
                pub.set(_makeNtValue(parsed, isMsgpack=isMsgpack))

            hasClients = bool(ws and ws.hasClients)
            cameraid = max(self.cameraIndex, 0)
            pipelineIndex = self.pipelineIndex
            coalesceKey: Optional[Hashable] = None
            if hasClients:
                cachedKey = self._wsCoalesceKeys.get(key)
                if (
                    cachedKey is not None
                    and cachedKey[0] == cameraid
                    and cachedKey[1] == pipelineIndex
                ):
                    coalesceKey = cachedKey[2]
                else:
                    coalesceKey = (
                        MessageTypeProto.SET_PIPELINE_RESULT,
                        cameraid,
                        pipelineIndex,
                        key,
                    )
                    self._wsCoalesceKeys[key] = (cameraid, pipelineIndex, coalesceKey)

        if ws and hasClients and coalesceKey is not None:
            try:
                # Build the protobuf only if this value survives coalescing.
                # Results can be produced much faster than the UI can consume
                # them; serializing every superseded value would burn CPU without
                # changing what the UI displays.
                def buildMessage() -> bytes:
                    return createMessage(
                        MessageTypeProto.SET_PIPELINE_RESULT,
                        PipelineResultProto(
                            is_msgpack=isMsgpack,
                            key=key,
                            value=settingValueToProto(parsed),
                            pipeline_index=pipelineIndex,
                            cameraid=cameraid,
                        ),
                    )

                ws.sendToAllSync(buildMessage, coalesce_key=coalesceKey)
            except Exception:
                pass

    def _publishResultEnvelope(self, value: Any) -> None:
        """Publish one frame result envelope to NT and the UI websocket.

        Every processed frame produces an envelope, including frames with zero
        detections. The envelope carries capture timestamp and sequence number so
        clients can queue unread results and reject stale measurements.
        """
        if value is None:
            # No caller data to retain: patch a private copy of an immutable
            # template, keeping the exact wire format of the general serializer.
            payload = serializeEmptyResultEnvelope(
                self._frameSequence, self._frameTimestamp
            )
        else:
            envelope = {
                "sequence": int(self._frameSequence),
                "timestamp": float(self._frameTimestamp),
                "data": value,
            }
            payload = serializePipelineResult(cast(PipelineResult, envelope))
        self.setDataValue(ResultsTopicKey, payload, isMsgpack=True)
        # Only mark the frame as published after the write succeeds, so a
        # failed publish still gets an explicit empty frame from finalization.
        self._resultPublishedThisFrame = True

    def setResults(self, value: TResultType | None) -> None:
        """Publish the current frame's result immediately.

        Results are wrapped in a per-frame envelope containing capture timestamp,
        sequence number, and the pipeline payload. NetworkTables keeps only the
        latest value per topic, but SynapseLib reads it via a queued subscriber so
        every frame can be consumed.
        """
        self._publishResultEnvelope(value)

    @overload
    def getSetting(self, setting: str) -> Optional[Any]: ...
    @overload
    def getSetting(
        self, setting: Setting[TConstraintType, TSettingValueType]
    ) -> TSettingValueType: ...

    def getSetting(self, setting: Union[Setting, str]) -> Optional[Any]:
        return self.settings.getSetting(setting)

    def setSetting(self, setting: Union[Setting, str], value: SettingsValue) -> None:
        settingObj = (
            setting
            if isinstance(setting, Setting)
            else self.settings.getAPI().getSetting(setting)
        )
        if settingObj:
            self.settings.setSetting(settingObj, value)
            self.onSettingChanged(settingObj, self.getSetting(setting))
        elif setting in CameraSettings():
            collection = self.getCameraSettings()
            assert collection is not None
            collection.setSetting(setting, value)
        else:
            err(f"Setting {setting} was not found for pipeline {self.pipelineIndex}")

    def toDict(self, type_: str, cameraIndex: int) -> dict:
        settingsDict = self.settings.toDict()
        settingsDict.update(self.cameraSettings.toDict())
        return {
            "name": self.name,
            "type": type_,
            "settings": settingsDict,
        }

    @staticmethod
    def _parseResolutionKey(resolution: object) -> Tuple[int, int]:
        if isinstance(resolution, str):
            parts = resolution.lower().replace("*", "x").split("x")
            if len(parts) != 2:
                raise ValueError(f"Invalid resolution: {resolution}")
            return int(parts[0]), int(parts[1])

        if isinstance(resolution, (tuple, list)) and len(resolution) == 2:
            return int(resolution[0]), int(resolution[1])

        raise TypeError(f"Invalid resolution: {resolution}")

    @classmethod
    def _selectCalibration(
        cls, camConfig: CameraConfig, currRes: ResolutionString
    ) -> Optional[Tuple[CalibrationData, ResolutionString]]:
        """Resolve one calibration for the current resolution.

        An exact match wins; otherwise the largest calibrated resolution is
        used. Both the camera matrix and distortion coefficients use this
        resolver so they cannot select different calibrations.
        """
        calib = camConfig.calibration
        exact = calib.get(currRes)
        if exact is not None:
            return exact, currRes

        if not calib:
            return None

        def resolutionArea(resolution: object) -> int:
            width, height = cls._parseResolutionKey(resolution)
            return width * height

        try:
            bestRes = max(calib, key=resolutionArea)
            cls._parseResolutionKey(bestRes)
            return calib[bestRes], bestRes
        except (KeyError, TypeError, ValueError):
            return None

    def getCameraMatrix(self, cameraIndex: CameraID) -> Optional[List[List[float]]]:
        camConfig = GlobalSettings.getCameraConfig(cameraIndex)
        if not camConfig:
            err("No camera matrix found, may result in invalid results")
            return None

        currRes = self.getCameraSetting(CameraSettings.resolution)
        if not currRes:
            return None

        selection = self._selectCalibration(camConfig, currRes)
        if selection is None:
            if not camConfig.calibration:
                warn(f"No calibrations found for camera {self.cameraIndex}")
            else:
                err(f"Failed to select calibration for camera {self.cameraIndex}")
            return None

        matrixData, selectedRes = selection
        matrix = matrixData.matrix
        if selectedRes == currRes:
            return [matrix[i : i + 3] for i in range(0, 9, 3)]

        # Fallback: scale the largest available calibration to the active
        # resolution. Distortion coefficients are resolution independent and
        # are deliberately left to getDistCoeffs().
        try:
            currW, currH = self._parseResolutionKey(currRes)
            baseW, baseH = self._parseResolutionKey(selectedRes)
            fx, _, cx, _, fy, cy, _, _, _ = matrix

            sx = currW / baseW
            sy = currH / baseH

            scaled = [
                fx * sx,
                0.0,
                cx * sx,
                0.0,
                fy * sy,
                cy * sy,
                0.0,
                0.0,
                1.0,
            ]

            warn(f"Camera resolution {currRes} not calibrated, scaling from {selectedRes}")

            return [scaled[i : i + 3] for i in range(0, 9, 3)]

        except (TypeError, ValueError, ZeroDivisionError) as e:
            err(f"Failed to scale camera matrix: {e}")
            return None

    def getResolution(self) -> Resolution:
        resString = self.getCameraSetting(CameraSettings.resolution)
        cached = self._resolutionCache
        if cached is not None and cached[0] == resString:
            return cached[1]

        split = resString.split("x")
        resolution = (int(split[0]), int(split[1]))
        self._resolutionCache = (resString, resolution)
        return resolution

    def _getCalibrationForCurrentResolution(
        self, cameraIndex: CameraID
    ) -> Optional[CalibrationData]:
        data = GlobalSettings.getCameraConfig(cameraIndex)
        if not data:
            return None

        currRes = self.getCameraSetting(CameraSettings.resolution)
        if not currRes:
            return None

        selection = self._selectCalibration(data, currRes)
        if selection is None:
            return None
        return selection[0]

    def getDistCoeffs(self, cameraIndex: CameraID) -> Optional[List[float]]:
        """Return distortion coefficients for the current camera resolution.

        Distortion coefficients are in normalized image coordinates, so when
        only a different calibrated resolution is available we reuse that
        calibration's coefficients (the same shared resolver and fallback used
        for the camera matrix, which is scaled separately).
        """
        calibration = self._getCalibrationForCurrentResolution(cameraIndex)
        if calibration is None:
            return None
        distCoeff = calibration.distCoeff
        return list(distCoeff) if distCoeff else None

    @overload
    def getCameraSetting(self, setting: str) -> Optional[Any]: ...
    @overload
    def getCameraSetting(
        self, setting: Setting[TConstraintType, TSettingValueType]
    ) -> TSettingValueType: ...

    def getCameraSetting(self, setting: Union[str, Setting]) -> Optional[Any]:
        return self.cameraSettings.getSetting(setting)

    def setCameraSetting(
        self, setting: Union[str, Setting], value: SettingsValue
    ) -> None:
        collection = self.getCameraSettings()
        assert collection is not None
        collection.setSetting(setting, value)

    def getCameraSettings(self) -> CameraSettings:
        return self.cameraSettings

    def onSettingChanged(self, setting: Setting, value: SettingsValue) -> None:
        pass


def disabled(cls):
    cls.__is_enabled__ = False
    return cls


def pipelineToProto(inst: Pipeline, index: int, cameraId: CameraID) -> PipelineProto:
    api: SettingsAPI = inst.settings.getAPI()
    settingsValues = {
        key: setting.valueToProto(api.getValue(key))
        for key, setting in api.settings.items()
    }

    cameraAPI: Optional[SettingsAPI] = None
    cameraSettings = inst.getCameraSettings()
    if cameraSettings:
        cameraAPI = cameraSettings.getAPI()
        settingsValues.update(
            {
                key: setting.valueToProto(cameraAPI.getValue(key))
                for key, setting in cameraAPI.settings.items()
            }
        )

    disabledSettings = set(api.getDisabledSettings())
    if cameraAPI is not None:
        disabledSettings.update(cameraAPI.getDisabledSettings())

    return PipelineProto(
        name=inst.name,
        index=index,
        type=type(inst).__name__,
        settings_values=settingsValues,
        cameraid=cameraId,
        disabled_settings=sorted(disabledSettings),
    )


TClass = TypeVar("TClass")


def pipelineName(name: str) -> Callable[[Type[TClass]], Type[TClass]]:
    def wrap(cls: Type[TClass]) -> Type[TClass]:
        setattr(cls, "__typename", name)
        return cls

    return wrap


def systemPipeline(
    name: Optional[str] = None,
) -> Callable[[Type[TClass]], Type[TClass]]:
    def wrap(cls: Type[TClass]) -> Type[TClass]:
        resultingName = f"$${name or cls.__name__}$$"
        setattr(cls, "__typename", resultingName)
        return cls

    return wrap


def pipelineResult(cls):
    new_cls = type(cls.__name__, (PipelineResult, cls), dict(cls.__dict__))
    return dataclass(new_cls)


def pipelineSettings(cls):
    return type(cls.__name__, (PipelineSettings, cls), dict(cls.__dict__))


@lru_cache(maxsize=128)
def getPipelineTypename(pipelineType: Type[Pipeline]) -> str:
    if hasattr(pipelineType, "__typename"):
        return getattr(pipelineType, "__typename")
    if hasattr(pipelineType, "__name__"):
        return pipelineType.__name__
    return str(pipelineType)

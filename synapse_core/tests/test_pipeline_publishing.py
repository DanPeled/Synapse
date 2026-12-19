# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import threading
from typing import Callable, cast
from unittest.mock import MagicMock, patch

import msgpack
from synapse.core.pipeline import Pipeline, PipelineResult, PipelineSettings
from synapse.core.settings_api import CameraSettings
from synapse_net.generated.messages.v1 import MessageProto, MessageTypeProto
from synapse_net.socketServer import WebSocketServer


class DummyPipeline(Pipeline[PipelineSettings, PipelineResult]):
    def __init__(self) -> None:
        super().__init__(PipelineSettings())
        self.cameraIndex = 2
        self.pipelineIndex = 3

    def processFrame(self, img, timestamp: float):
        return None


def test_results_are_published_immediately() -> None:
    pipeline = DummyPipeline()

    with (
        patch(
            "synapse.core.pipeline.serializePipelineResult", return_value=b"x"
        ) as serialize,
        patch.object(pipeline, "setDataValue") as setDataValue,
    ):
        for _ in range(5):
            pipeline.setResults(PipelineResult())

        assert serialize.call_count == 5
        assert setDataValue.call_count == 5

        # A "no results" transition publishes an explicit empty frame envelope
        # so consumers can distinguish "no detections" from "no new data".
        pipeline.setResults(None)
        assert setDataValue.call_count == 6
        published = setDataValue.call_args.args[1]
        assert isinstance(published, (bytes, bytearray))
        assert len(published) > 0


def test_frame_envelope_contains_sequence_and_timestamp() -> None:
    pipeline = DummyPipeline()
    pipeline._beginFrame(12.5, 7)

    with patch.object(pipeline, "setDataValue") as setDataValue:
        pipeline.setResults(None)

    published = setDataValue.call_args.args[1]
    envelope = msgpack.loads(published, raw=False)
    assert envelope == {"sequence": 7, "timestamp": 12.5, "data": None}


def test_empty_result_uses_the_pre_serialized_envelope() -> None:
    pipeline = DummyPipeline()
    pipeline._beginFrame(12.5, 7)

    with (
        patch("synapse.core.pipeline.serializePipelineResult") as serialize,
        patch.object(pipeline, "setDataValue") as setDataValue,
    ):
        pipeline.setResults(None)

    serialize.assert_not_called()
    published = setDataValue.call_args.args[1]
    assert isinstance(published, bytes)
    assert msgpack.loads(published, raw=False) == {
        "sequence": 7,
        "timestamp": 12.5,
        "data": None,
    }


def test_pre_encoded_results_are_not_parsed_again() -> None:
    pipeline = DummyPipeline()
    ws = MagicMock()
    ws.hasClients = False

    with (
        patch.object(WebSocketServer, "kInstance", ws),
        patch("synapse.core.pipeline.parsePipelineResult") as parse,
        patch.object(pipeline, "setDataValue", wraps=pipeline.setDataValue),
    ):
        pipeline.setDataValue("results", b"\x81\xa1a\x01", isMsgpack=True)

    parse.assert_not_called()


def test_concurrent_empty_results_do_not_share_buffers() -> None:
    pipelines = [DummyPipeline() for _ in range(2)]
    published: list[list[bytes]] = [[], []]
    start = threading.Barrier(2)
    framesPerCamera = 200

    def publish(cameraIndex: int) -> None:
        pipeline = pipelines[cameraIndex]

        def capture(key: str, value: object, isMsgpack: bool = False) -> None:
            published[cameraIndex].append(value)  # type: ignore[arg-type]

        pipeline.setDataValue = capture  # type: ignore[method-assign]
        start.wait()
        firstSequence = cameraIndex * 1000
        for sequence in range(firstSequence, firstSequence + framesPerCamera):
            pipeline._beginFrame(float(sequence), sequence)
            pipeline._finalizeFrameResult()

    threads = [threading.Thread(target=publish, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()

    for cameraIndex in range(2):
        firstSequence = cameraIndex * 1000
        assert len(published[cameraIndex]) == framesPerCamera
        for sequence, payload in enumerate(published[cameraIndex], start=firstSequence):
            assert msgpack.loads(payload, raw=False) == {
                "sequence": sequence,
                "timestamp": float(sequence),
                "data": None,
            }


def test_failed_result_publish_is_retried_as_an_empty_frame() -> None:
    pipeline = DummyPipeline()
    pipeline._beginFrame(1.0, 3)

    with patch.object(
        pipeline, "setDataValue", side_effect=[ValueError("publish failed"), None]
    ) as setDataValue:
        try:
            pipeline.setResults(PipelineResult())
        except ValueError:
            pass
        pipeline._finalizeFrameResult()

    assert setDataValue.call_count == 2
    finalEnvelope = msgpack.loads(setDataValue.call_args.args[1], raw=False)
    assert finalEnvelope == {"sequence": 3, "timestamp": 1.0, "data": None}


def test_result_messages_carry_camera_id_and_coalesce_key() -> None:
    pipeline = DummyPipeline()
    ws = MagicMock()
    ws.hasClients = True

    with patch.object(WebSocketServer, "kInstance", ws):
        pipeline.setDataValue("results", b"\x01", isMsgpack=True)

    payload = ws.sendToAllSync.call_args.args[0]
    assert callable(payload)
    message = MessageProto().parse(cast(Callable[[], bytes], payload)())
    result = message.pipeline_result

    assert result.cameraid == 2
    assert result.pipeline_index == 3
    assert result.key == "results"
    assert result.is_msgpack is True
    assert ws.sendToAllSync.call_args.kwargs["coalesce_key"] == (
        MessageTypeProto.SET_PIPELINE_RESULT,
        2,
        3,
        "results",
    )


def test_websocket_message_is_built_lazily() -> None:
    pipeline = DummyPipeline()
    ws = MagicMock()
    ws.hasClients = True

    with (
        patch.object(WebSocketServer, "kInstance", ws),
        patch("synapse.core.pipeline.createMessage", return_value=b"encoded") as build,
    ):
        pipeline.setDataValue("results", b"\x01", isMsgpack=True)
        build.assert_not_called()

        payload = ws.sendToAllSync.call_args.args[0]
        assert callable(payload)
        assert cast(Callable[[], bytes], payload)() == b"encoded"
        build.assert_called_once()


def test_no_websocket_message_is_built_without_clients() -> None:
    pipeline = DummyPipeline()
    ws = MagicMock()
    ws.hasClients = False

    with (
        patch.object(WebSocketServer, "kInstance", ws),
        patch("synapse.core.pipeline.createMessage") as createMessage,
    ):
        pipeline.setDataValue("results", b"\x01", isMsgpack=True)

    createMessage.assert_not_called()
    ws.sendToAllSync.assert_not_called()


def test_resolution_parsing_is_cached_until_the_setting_changes() -> None:
    pipeline = DummyPipeline()

    assert pipeline.getResolution() == (1920, 1080)
    cached = pipeline._resolutionCache
    assert pipeline.getResolution() == (1920, 1080)
    assert pipeline._resolutionCache is cached

    pipeline.setCameraSetting(CameraSettings.resolution, "640x480")

    assert pipeline.getResolution() == (640, 480)
    assert pipeline._resolutionCache is not cached


def test_publisher_cache_survives_concurrent_rebinds() -> None:
    pipeline = DummyPipeline()
    pipeline.ntTable = MagicMock()
    errors: list[Exception] = []
    start = threading.Barrier(2)

    def publish() -> None:
        try:
            start.wait()
            for index in range(200):
                pipeline.setDataValue(f"key{index % 8}", index)
        except Exception as e:
            errors.append(e)

    def rebind() -> None:
        try:
            start.wait()
            for _ in range(200):
                pipeline.invalidateCachedEntries()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=publish), threading.Thread(target=rebind)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()

    assert errors == []
    assert set(pipeline._ntPublishers).issubset({f"key{i}" for i in range(8)})

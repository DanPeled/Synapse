# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import cast
from unittest.mock import patch

import cv2
import numpy as np
from synapse.core.camera.synapse_camera import SynapseCamera
from synapse.core.settings_api import FileConstraint
from synapse.pipelines.apriltag.apriltag_detector import (
    TAG_BORDER_GREEN,
    TAG_BORDER_RED,
    TAG_ID_BLUE,
    AprilTagDetection,
    AprilTagDetector,
    ApriltagPoseEstimate,
    CameraPoseEstimate,
    drawTagDetectionMarker,
    drawTagDetectionOverlays,
    makeCorners,
)
from synapse.pipelines.apriltag.apriltag_napa import NapaApriltagDetector
from synapse.pipelines.apriltag.apriltag_pipeline import (
    DEFAULT_FIELD_MAP_FILE,
    ApriltagPipeline,
    ApriltagPipelineSettings,
    filterTagsByIds,
)
from synapse.pipelines.apriltag.field_loader import ApriltagFieldJson
from synapse.pipelines.apriltag.pnp_pose_estimator import (
    PnPPoseEstimator,
    openCvPoseToWpilib,
    wpilibTranslationToOpenCv,
)
from typing_extensions import Buffer
from wpimath import Pose3d, Rotation3d, Transform3d, Translation3d

FIELD_JSON = {
    "tags": [
        {
            "ID": 1,
            "pose": {
                "translation": {"x": 1.0, "y": 2.0, "z": 3.0},
                "rotation": {"quaternion": {"W": 1.0, "X": 0.0, "Y": 0.0, "Z": 0.0}},
            },
        }
    ],
    "field": {"length": 16.0, "width": 8.0},
}


def _fieldJson(tagId: int, length: float) -> dict:
    return {
        "tags": [
            {
                "ID": tagId,
                "pose": {
                    "translation": {"x": 1.0, "y": 2.0, "z": 3.0},
                    "rotation": {
                        "quaternion": {"W": 1.0, "X": 0.0, "Y": 0.0, "Z": 0.0}
                    },
                },
            }
        ],
        "field": {"length": length, "width": 8.0},
    }


def _detection(tagId: int, left: int, top: int, size: int = 40) -> AprilTagDetection:
    return AprilTagDetection(
        tagID=tagId,
        homography=(1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0),
        hamming=0,
        corners=makeCorners(
            left, top, left + size, top, left + size, top + size, left, top + size
        ),
        center=(left + size // 2, top + size // 2),
    )


def _hasColor(img: np.ndarray, color: tuple[int, int, int]) -> bool:
    return bool(np.any(np.all(img == np.asarray(color, dtype=np.uint8), axis=2)))


def _pipelineWithFieldMap(monkeypatch, root: Path, value: str) -> ApriltagPipeline:
    monkeypatch.setattr("synapse.core.settings_api._getSettingsRoot", lambda: root)
    monkeypatch.setattr(
        "synapse.pipelines.apriltag.apriltag_pipeline._projectRoot", lambda: root
    )

    settings = ApriltagPipelineSettings()
    result = settings.getAPI().setValue("field_map_file", value)
    assert result.isValid, result.errorMessage

    with patch("synapse.pipelines.apriltag.apriltag_pipeline.NapaApriltagDetector"):
        return ApriltagPipeline(settings)


def test_apriltag_settings_expose_field_map_file_setting():
    settings = ApriltagPipelineSettings()
    setting = settings.getAPI().getSetting("field_map_file")

    assert setting is not None
    assert isinstance(setting.constraint, FileConstraint)
    assert setting.defaultValue == DEFAULT_FIELD_MAP_FILE
    assert setting.constraint.fileTypes == {".json"}


def test_pipeline_loads_field_map_from_setting_and_reloads(tmp_path, monkeypatch):
    (tmp_path / "first.json").write_text(json.dumps(_fieldJson(1, 16.0)))
    (tmp_path / "second.json").write_text(json.dumps(_fieldJson(2, 17.0)))

    pipeline = _pipelineWithFieldMap(monkeypatch, tmp_path, "first.json")

    assert pipeline.fmap.getTagPose(1) is not None
    assert pipeline.fmap.getTagPose(2) is None

    pipeline.setSetting(pipeline.settings.field_map_file, "second.json")

    assert pipeline.fmap.getTagPose(2) is not None
    assert pipeline.fmap.getTagPose(1) is None


def test_pipeline_handles_missing_field_map_without_crashing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "synapse.pipelines.apriltag.apriltag_pipeline._projectRoot", lambda: tmp_path
    )

    with patch("synapse.pipelines.apriltag.apriltag_pipeline.NapaApriltagDetector"):
        pipeline = ApriltagPipeline(ApriltagPipelineSettings())

    assert pipeline.fmap.fieldMap == {}


class _FakeCalibrationCamera:
    def getPropertyMeta(self):
        return None

    def getProperties(self):
        return []

    def getSupportedResolutions(self):
        return [(640, 480), (320, 240)]


def _pipelineWithoutCalibration() -> ApriltagPipeline:
    with patch("synapse.pipelines.apriltag.apriltag_pipeline.NapaApriltagDetector"):
        return ApriltagPipeline(ApriltagPipelineSettings())


def _bindFakeCamera(pipeline: ApriltagPipeline) -> None:
    with (
        patch.object(pipeline, "getCameraMatrix", return_value=None),
        patch.object(pipeline, "getDistCoeffs", return_value=None),
    ):
        pipeline.bind(0, cast(SynapseCamera, _FakeCalibrationCamera()))


def test_bind_refreshes_pose_estimator_calibration():
    pipeline = _pipelineWithoutCalibration()
    camera = _FakeCalibrationCamera()
    matrix = [[800.0, 0.0, 320.0], [0.0, 800.0, 240.0], [0.0, 0.0, 1.0]]
    dist = [0.1, -0.2, 0.0, 0.0, 0.05]

    with (
        patch.object(pipeline, "getCameraMatrix", return_value=matrix),
        patch.object(pipeline, "getDistCoeffs", return_value=dist),
    ):
        pipeline.bind(0, cast(SynapseCamera, camera))

    np.testing.assert_allclose(
        pipeline.poseEstimator.config.cameraMatrix, np.asarray(matrix)
    )
    np.testing.assert_allclose(pipeline.poseEstimator.config.distCoeffs, dist)


def test_camera_resolution_change_refreshes_pose_estimator_calibration():
    from synapse.core.settings_api import CameraSettings

    pipeline = _pipelineWithoutCalibration()
    _bindFakeCamera(pipeline)
    pipeline.cameraSettings.setSetting(CameraSettings.resolution, "640x480")

    def matrixForResolution(_cameraIndex):
        if pipeline.getCameraSetting(CameraSettings.resolution) == "320x240":
            return [[400.0, 0.0, 160.0], [0.0, 400.0, 120.0], [0.0, 0.0, 1.0]]
        return [[800.0, 0.0, 320.0], [0.0, 800.0, 240.0], [0.0, 0.0, 1.0]]

    with (
        patch.object(pipeline, "getCameraMatrix", side_effect=matrixForResolution),
        patch.object(pipeline, "getDistCoeffs", return_value=[0.0] * 5),
    ):
        pipeline.setCameraSetting(CameraSettings.resolution, "320x240")

    np.testing.assert_allclose(
        pipeline.poseEstimator.config.cameraMatrix,
        np.asarray([[400.0, 0.0, 160.0], [0.0, 400.0, 120.0], [0.0, 0.0, 1.0]]),
    )


def test_crop_setting_change_updates_pose_estimator_principal_point():
    from synapse.core.settings_api import CameraSettings

    pipeline = _pipelineWithoutCalibration()
    _bindFakeCamera(pipeline)
    pipeline.cameraSettings.setSetting(CameraSettings.resolution, "640x480")
    matrix = [[800.0, 0.0, 320.0], [0.0, 800.0, 240.0], [0.0, 0.0, 1.0]]

    with (
        patch.object(pipeline, "getCameraMatrix", return_value=matrix),
        patch.object(pipeline, "getDistCoeffs", return_value=[0.0] * 5),
    ):
        pipeline.setSetting(pipeline.settings.crop_x, [-0.5, 1.0])
        pipeline.setSetting(pipeline.settings.crop_y, [-0.25, 1.0])

    np.testing.assert_allclose(
        pipeline.poseEstimator.config.cameraMatrix,
        np.asarray([[800.0, 0.0, 160.0], [0.0, 800.0, 60.0], [0.0, 0.0, 1.0]]),
    )

    with (
        patch.object(pipeline, "getCameraMatrix", return_value=matrix),
        patch.object(pipeline, "getDistCoeffs", return_value=[0.0] * 5),
    ):
        pipeline.setSetting(pipeline.settings.crop_x, [-1.0, 1.0])
        pipeline.setSetting(pipeline.settings.crop_y, [-1.0, 1.0])

    np.testing.assert_allclose(
        pipeline.poseEstimator.config.cameraMatrix, np.asarray(matrix)
    )


def test_unrelated_camera_setting_does_not_refresh_calibration():
    from synapse.core.settings_api import CameraSettings

    pipeline = _pipelineWithoutCalibration()
    _bindFakeCamera(pipeline)

    with patch.object(pipeline, "_refreshPoseEstimatorCalibration") as refresh:
        pipeline.setCameraSetting(CameraSettings.brightness, 75)

    refresh.assert_not_called()


class TestApriltagFieldJson(unittest.TestCase):
    def test_loadFieldCached_reuses_loaded_field(self):
        ApriltagFieldJson.loadFieldCached.cache_clear()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fmap.json"
            path.write_text(json.dumps(FIELD_JSON))

            with patch(
                "synapse.pipelines.apriltag.field_loader.json.load",
                wraps=json.load,
            ) as json_load:
                first = ApriltagFieldJson.loadFieldCached(path)
                second = ApriltagFieldJson.loadFieldCached(path)

        self.assertIs(first, second)
        json_load.assert_called_once()
        tagPose = first.getTagPose(1)
        self.assertIsNotNone(tagPose)
        if tagPose is not None:
            self.assertEqual(tagPose.translation().x, 1.0)


class TestDrawTagDetectionMarker(unittest.TestCase):
    def test_draws_boundary_and_center(self):
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        tag = AprilTagDetection(
            tagID=7,
            homography=(1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0),
            hamming=0,
            corners=makeCorners(10, 10, 40, 10, 40, 40, 10, 40),
            center=(25, 25),
        )

        drawTagDetectionMarker(tag, img)

        # Boundary is drawn green, center is drawn red.
        self.assertTrue(np.any(img[:, :, 1]))
        self.assertTrue(np.any(img[:, :, 2]))
        self.assertTrue(np.any(img[40, 10:41, 1]))


def test_draw_tag_detection_overlays_colors_borders_and_ids():
    processed = [_detection(1, 200, 100)]
    rejected = [_detection(2, 400, 100)]
    img = np.zeros((720, 1280, 3), dtype=np.uint8)

    drawTagDetectionOverlays(img, processed + rejected, processed)

    assert tuple(img[100, 200]) == TAG_BORDER_GREEN
    assert tuple(img[100, 400]) == TAG_BORDER_RED
    assert _hasColor(img, TAG_ID_BLUE)


def test_pipeline_draws_rejected_and_unusable_tags_in_red(tmp_path, monkeypatch):
    (tmp_path / "field.json").write_text(json.dumps(_fieldJson(1, 16.0)))
    pipeline = _pipelineWithFieldMap(monkeypatch, tmp_path, "field.json")
    pipeline.setSetting("tag_filter", [1, 3])

    detections = [
        _detection(1, 100, 100),
        _detection(2, 200, 100),
        _detection(3, 300, 100),
    ]
    cameraPose = Pose3d(Translation3d(0.0, 0.0, 0.0), Rotation3d(0.0, 0.0, 0.0))
    img = np.zeros((720, 1280, 3), dtype=np.uint8)

    with (
        patch.object(pipeline.apriltagDetector, "detect", return_value=detections),
        patch.object(
            pipeline.poseEstimator,
            "estimate",
            return_value=CameraPoseEstimate(0.0, cameraPose),
        ),
        patch.object(pipeline, "setDataValue"),
        patch.object(pipeline, "setResults"),
    ):
        assert pipeline.processFrame(img, 0.0) is img

    assert tuple(img[100, 100]) == TAG_BORDER_GREEN
    assert tuple(img[100, 200]) == TAG_BORDER_RED
    assert tuple(img[100, 300]) == TAG_BORDER_RED
    assert _hasColor(img, TAG_ID_BLUE)


def test_pipeline_publishes_detections_in_full_frame_coordinates(tmp_path, monkeypatch):
    (tmp_path / "field.json").write_text(json.dumps(_fieldJson(1, 16.0)))
    pipeline = _pipelineWithFieldMap(monkeypatch, tmp_path, "field.json")
    pipeline.setSetting("crop_x", [-0.5, 1.0])

    detections = [_detection(1, 10, 10)]
    cameraPose = Pose3d(Translation3d(0.0, 0.0, 0.0), Rotation3d(0.0, 0.0, 0.0))
    img = np.zeros((480, 640, 3), dtype=np.uint8)

    with (
        patch.object(pipeline.apriltagDetector, "detect", return_value=detections),
        patch.object(
            pipeline.poseEstimator,
            "estimate",
            return_value=CameraPoseEstimate(0.0, cameraPose),
        ),
        patch.object(pipeline, "setDataValue"),
        patch.object(pipeline, "setResults") as setResults,
    ):
        assert pipeline.processFrame(img, 0.0) is img

    payload = setResults.call_args.args[0]
    assert payload["tags"][0]["tagPose_screenSpace"] == (190, 30)
    assert payload["target"]["tagPose_screenSpace"] == (190, 30)
    assert tuple(img[10, 170]) == TAG_BORDER_GREEN
    assert tuple(img[10, 10]) != TAG_BORDER_GREEN


def test_detection_coordinate_translation_includes_homography():
    detection = AprilTagDetection(
        tagID=1,
        homography=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
        hamming=0,
        corners=makeCorners(0, 0, 10, 0, 10, 10, 0, 10),
        center=(5, 5),
    )

    translated = ApriltagPipeline._detectionInFrameCoordinates(detection, 160, 20)

    assert translated.center == (165, 25)
    assert translated.corners == makeCorners(160, 20, 170, 20, 170, 30, 160, 30)
    np.testing.assert_allclose(
        np.asarray(translated.homography).reshape(3, 3),
        [[1.0, 0.0, 160.0], [0.0, 1.0, 20.0], [0.0, 0.0, 1.0]],
    )


class _FakeNapaDetector:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        _FakeNapaDetector.instances.append(self)

    def detect(self, image):
        return [
            types.SimpleNamespace(
                tag_id=7,
                corners=np.array(
                    [[10.0, 20.0], [30.0, 40.0], [50.0, 60.0], [70.0, 80.0]]
                ),
                hamming=1,
                center=np.array([1.4, 2.6]),
                homography=np.array(
                    [[10.0, 0.0, 1.4], [0.0, 10.0, 2.6], [0.0, 0.0, 1.0]]
                ),
            )
        ]

    def close(self):
        self.closed = True


class TestNapaApriltagDetector(unittest.TestCase):
    def setUp(self):
        _FakeNapaDetector.instances.clear()
        module = types.ModuleType("napa_vision")
        setattr(module, "NapaDetector", _FakeNapaDetector)
        self.patcher = patch.dict(sys.modules, {"napa_vision": module})
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_detects_and_converts_napa_results(self):
        detector = NapaApriltagDetector()

        frame = cast(Buffer, np.zeros((100, 100), dtype=np.uint8))

        detections = detector.detect(frame)

        self.assertEqual(len(detections), 1)
        detection = detections[0]
        self.assertEqual(detection.tagID, 7)
        self.assertEqual(detection.hamming, 1)
        self.assertEqual(detection.center, (1, 3))
        self.assertEqual(
            detection.corners,
            makeCorners(30, 40, 10, 20, 70, 80, 50, 60),
        )
        self.assertEqual(
            detection.homography,
            (10.0, 0.0, 1.4, 0.0, 10.0, 2.6, 0.0, 0.0, 1.0),
        )

        kwargs = _FakeNapaDetector.instances[0].kwargs
        self.assertEqual(kwargs["family"], "tag36h11")
        self.assertEqual(kwargs["min_tag_px"], 32)
        self.assertIsNone(kwargs["max_hamming"])
        self.assertFalse(kwargs["fit_tag_edges"])
        self.assertIsNone(kwargs["camera_gamma"])

    def test_setConfig_rebuilds_detector_with_napa_settings(self):
        detector = NapaApriltagDetector()
        oldDetector = _FakeNapaDetector.instances[0]

        detector.setConfig(
            AprilTagDetector.Config(
                minTagPx=16,
                maxHamming=2,
                minContrast=30,
                minBorderCells=10,
                sharpening=0.5,
                maxDetections=12,
                fitTagEdges=True,
                cameraGamma=2.2,
            )
        )

        self.assertTrue(oldDetector.closed)
        kwargs = _FakeNapaDetector.instances[-1].kwargs
        self.assertEqual(kwargs["min_tag_px"], 16)
        self.assertEqual(kwargs["max_hamming"], 2)
        self.assertEqual(kwargs["min_contrast"], 30)
        self.assertEqual(kwargs["min_border_cells"], 10)
        self.assertEqual(kwargs["sharpening"], 0.5)
        self.assertEqual(kwargs["max_detections"], 12)
        self.assertTrue(kwargs["fit_tag_edges"])
        self.assertEqual(kwargs["camera_gamma"], 2.2)

    def test_setFamily_rebuilds_detector(self):
        detector = NapaApriltagDetector()
        oldDetector = _FakeNapaDetector.instances[0]

        detector.setFamily("tag16h5")

        self.assertTrue(oldDetector.closed)
        self.assertEqual(_FakeNapaDetector.instances[-1].kwargs["family"], "tag16h5")

    def test_edge_fit_is_only_enabled_for_tag36h11(self):
        detector = NapaApriltagDetector(
            config=AprilTagDetector.Config(fitTagEdges=True)
        )
        self.assertTrue(_FakeNapaDetector.instances[-1].kwargs["fit_tag_edges"])

        detector.setFamily("tag16h5")
        self.assertFalse(_FakeNapaDetector.instances[-1].kwargs["fit_tag_edges"])

    def test_camera_gamma_is_only_passed_for_tag36h11(self):
        detector = NapaApriltagDetector(config=AprilTagDetector.Config(cameraGamma=2.2))
        self.assertEqual(_FakeNapaDetector.instances[-1].kwargs["camera_gamma"], 2.2)

        detector.setFamily("tag16h5")
        self.assertIsNone(_FakeNapaDetector.instances[-1].kwargs["camera_gamma"])

    def test_pipeline_fit_tag_edges_setting_controls_detector_and_disabled_state(self):
        settings = ApriltagPipelineSettings()
        self.assertNotIn("fit_tag_edges", settings.getDisabledSettings())
        self.assertTrue(settings.getSetting(settings.fit_tag_edges))

        pipeline = ApriltagPipeline(settings)
        self.assertTrue(_FakeNapaDetector.instances[-1].kwargs["fit_tag_edges"])

        settings.setSetting(settings.fit_tag_edges, False)
        pipeline.onSettingChanged(settings.fit_tag_edges, False)
        self.assertFalse(_FakeNapaDetector.instances[-1].kwargs["fit_tag_edges"])

        settings.setSetting(settings.tag_family, "tag16h5")
        pipeline.onSettingChanged(settings.tag_family, "tag16h5")
        self.assertEqual(_FakeNapaDetector.instances[-1].kwargs["family"], "tag16h5")
        self.assertFalse(_FakeNapaDetector.instances[-1].kwargs["fit_tag_edges"])
        self.assertIn("fit_tag_edges", settings.getDisabledSettings())
        settings.setSetting(settings.tag_family, "tag36h11")
        self.assertNotIn("fit_tag_edges", settings.getDisabledSettings())
        loaded = ApriltagPipelineSettings({"tag_family": "tag16h5"})
        self.assertIn("fit_tag_edges", loaded.getDisabledSettings())

    def test_pipeline_camera_gamma_setting_controls_detector_and_disabled_state(self):
        settings = ApriltagPipelineSettings()
        self.assertNotIn("camera_gamma", settings.getDisabledSettings())
        self.assertEqual(settings.getSetting(settings.camera_gamma), 0.0)

        pipeline = ApriltagPipeline(settings)
        self.assertIsNone(_FakeNapaDetector.instances[-1].kwargs["camera_gamma"])

        settings.setSetting(settings.camera_gamma, 2.2)
        pipeline.onSettingChanged(settings.camera_gamma, 2.2)
        self.assertEqual(_FakeNapaDetector.instances[-1].kwargs["camera_gamma"], 2.2)

        settings.setSetting(settings.tag_family, "tag16h5")
        pipeline.onSettingChanged(settings.tag_family, "tag16h5")
        self.assertIsNone(_FakeNapaDetector.instances[-1].kwargs["camera_gamma"])
        self.assertIn("camera_gamma", settings.getDisabledSettings())
        settings.setSetting(settings.tag_family, "tag36h11")
        self.assertNotIn("camera_gamma", settings.getDisabledSettings())
        loaded = ApriltagPipelineSettings({"tag_family": "tag16h5"})
        self.assertIn("camera_gamma", loaded.getDisabledSettings())


class TestFilterTagsByIds(unittest.TestCase):
    @staticmethod
    def makeDetection(tagID: int) -> AprilTagDetection:
        return AprilTagDetection(
            tagID=tagID,
            homography=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
            hamming=0,
            corners=makeCorners(0, 0, 1, 0, 1, 1, 0, 1),
            center=(0, 0),
        )

    def test_empty_filter_accepts_every_tag(self):
        tags = [self.makeDetection(1), self.makeDetection(2)]

        self.assertEqual(filterTagsByIds(tags, []), tags)
        self.assertEqual(filterTagsByIds(tags, None), tags)

    def test_filter_keeps_only_requested_ids(self):
        tags = [
            self.makeDetection(1),
            self.makeDetection(2),
            self.makeDetection(3),
        ]

        filtered = filterTagsByIds(tags, [2, 3])

        self.assertEqual([tag.tagID for tag in filtered], [2, 3])

    def test_filter_accepts_precomputed_set(self):
        tags = [
            self.makeDetection(1),
            self.makeDetection(2),
            self.makeDetection(3),
        ]

        filtered = filterTagsByIds(tags, frozenset({1, 3}))

        self.assertEqual([tag.tagID for tag in filtered], [1, 3])

    def test_filter_with_no_matches_returns_empty_list(self):
        tags = [self.makeDetection(1)]

        self.assertEqual(filterTagsByIds(tags, [7]), [])


def _cameraPoseToOpenCvVectors(
    cameraPose: Pose3d,
) -> tuple[np.ndarray, np.ndarray]:
    """Convert a WPILib field-space camera pose to OpenCV rvec/tvec."""
    axis = cameraPose.rotation().axis()
    angle = cameraPose.rotation().angle
    rvec = np.array(
        [[-axis[1] * angle], [-axis[2] * angle], [axis[0] * angle]],
        dtype=np.float64,
    )
    translation = cameraPose.translation()
    cameraInOpenCv = np.array(
        [[-translation.Y()], [-translation.Z()], [translation.X()]],
        dtype=np.float64,
    )
    cameraFromField, _ = cv2.Rodrigues(rvec)
    tvec = (-cameraFromField @ cameraInOpenCv).reshape(3, 1)
    return rvec, tvec


def _projectedTagDetection(
    tagPose: Pose3d,
    cameraPose: Pose3d,
    cameraMatrix: np.ndarray,
    tagSize: float,
) -> AprilTagDetection:
    """Build a detection from a known tag and camera pose."""
    halfSize = tagSize / 2.0
    detectorOrder = (
        (0.0, halfSize, -halfSize),
        (0.0, -halfSize, -halfSize),
        (0.0, -halfSize, halfSize),
        (0.0, halfSize, halfSize),
    )
    objectPoints = np.array(
        [
            wpilibTranslationToOpenCv(
                (
                    tagPose + Transform3d(Translation3d(*corner), Rotation3d())
                ).translation()
            )
            for corner in detectorOrder
        ],
        dtype=np.float64,
    )
    rvec, tvec = _cameraPoseToOpenCvVectors(cameraPose)
    imagePoints = cv2.projectPoints(
        objectPoints, rvec, tvec, cameraMatrix, np.zeros(5)
    )[0].reshape(4, 2)
    center = imagePoints.mean(axis=0)
    return AprilTagDetection(
        tagID=1,
        homography=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
        hamming=0,
        corners=makeCorners(*imagePoints.flatten().tolist()),
        center=(int(center[0]), int(center[1])),
    )


def test_open_cv_pose_to_wpilib_matches_upstream_convention():
    rvec = np.array([[0.0], [-np.pi], [0.0]])
    tvec = np.array([[-2.0], [0.5], [5.0]])

    fieldToCamera = openCvPoseToWpilib(tvec, rvec)

    np.testing.assert_allclose(
        [fieldToCamera.X(), fieldToCamera.Y(), fieldToCamera.Z()],
        [5.0, 2.0, -0.5],
    )
    assert abs(fieldToCamera.rotation().angle - np.pi) < 1e-9

    cameraPose = Transform3d(
        fieldToCamera.translation(), fieldToCamera.rotation()
    ).inverse()
    np.testing.assert_allclose(
        [
            cameraPose.translation().X(),
            cameraPose.translation().Y(),
            cameraPose.translation().Z(),
        ],
        [5.0, 2.0, 0.5],
    )


def test_single_tag_pose_estimate_uses_upstream_detector_corner_order():
    cameraMatrix = np.array([[500.0, 0.0, 640.0], [0.0, 500.0, 360.0], [0.0, 0.0, 1.0]])
    tagSize = 0.1651
    tagPose = Pose3d(Translation3d(3.0, 2.0, 0.5), Rotation3d(0.0, 0.0, np.pi))
    cameraPose = Pose3d(Translation3d(5.0, 2.0, 0.5), Rotation3d(0.0, 0.0, np.pi))
    detection = _projectedTagDetection(tagPose, cameraPose, cameraMatrix, tagSize)
    estimator = PnPPoseEstimator(
        PnPPoseEstimator.Config(tagSize, cameraMatrix, np.zeros(5))
    )

    result = estimator.estimate([detection], lambda _: tagPose)

    assert result is not None
    estimate = result.cameraPoseEstimate
    np.testing.assert_allclose(
        [estimate.X(), estimate.Y(), estimate.Z()], [5.0, 2.0, 0.5], atol=1e-6
    )
    assert abs(estimate.rotation().angle - np.pi) < 1e-6
    assert result.reprojectionError < 1e-3


def test_pose_estimate_uses_single_tag_solver_when_only_one_tag_is_usable():
    cameraMatrix = np.array([[500.0, 0.0, 640.0], [0.0, 500.0, 360.0], [0.0, 0.0, 1.0]])
    tagSize = 0.1651
    tagPose = Pose3d(Translation3d(3.0, 2.0, 0.5), Rotation3d(0.0, 0.0, np.pi))
    cameraPose = Pose3d(Translation3d(5.0, 2.0, 0.5), Rotation3d(0.0, 0.0, np.pi))
    detection = _projectedTagDetection(tagPose, cameraPose, cameraMatrix, tagSize)
    unknownDetection = AprilTagDetection(
        tagID=2,
        homography=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
        hamming=0,
        corners=makeCorners(0, 0, 10, 0, 10, 10, 0, 10),
        center=(5, 5),
    )
    estimator = PnPPoseEstimator(
        PnPPoseEstimator.Config(tagSize, cameraMatrix, np.zeros(5))
    )

    with patch(
        "synapse.pipelines.apriltag.pnp_pose_estimator.cv2.solvePnPGeneric",
        wraps=cv2.solvePnPGeneric,
    ) as solvePnPGeneric:
        result = estimator.estimate(
            [detection, unknownDetection],
            lambda tagId: tagPose if tagId == 1 else None,
        )

    assert result is not None
    np.testing.assert_allclose(
        [result.cameraPoseEstimate.X(), result.cameraPoseEstimate.Y()],
        [5.0, 2.0],
        atol=1e-6,
    )
    assert solvePnPGeneric.call_args.kwargs["flags"] == cv2.SOLVEPNP_SQPNP
    assert solvePnPGeneric.call_args.args[0].shape == (4, 3)


def test_pose_estimate_returns_none_when_no_tags_have_field_poses():
    estimator = PnPPoseEstimator(
        PnPPoseEstimator.Config(0.1651, np.eye(3), np.zeros(5))
    )
    unknownDetections = [
        AprilTagDetection(
            tagID=tagId,
            homography=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
            hamming=0,
            corners=makeCorners(0, 0, 10, 0, 10, 10, 0, 10),
            center=(5, 5),
        )
        for tagId in (1, 2)
    ]

    with patch(
        "synapse.pipelines.apriltag.pnp_pose_estimator.cv2.solvePnPGeneric",
        wraps=cv2.solvePnPGeneric,
    ) as solvePnPGeneric:
        result = estimator.estimate(unknownDetections, lambda _tagId: None)

    assert result is None
    solvePnPGeneric.assert_not_called()


class TestApriltagTargetSelection(unittest.TestCase):
    def _det(self, tag_id: int, center, area_corners):
        # axis-aligned rectangle corners: tl,tr,br,bl
        x0, y0, x1, y1 = area_corners
        corners = makeCorners(x0, y0, x1, y0, x1, y1, x0, y1)
        return AprilTagDetection(
            tagID=tag_id,
            homography=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            hamming=0,
            corners=corners,
            center=center,
        )

    def _res(self, tag_id: int, center, area_corners, ts: float = 0.0):
        from synapse.pipelines.apriltag.apriltag_pipeline import ApriltagDetectionResult

        return ApriltagDetectionResult(self._det(tag_id, center, area_corners), ts)

    def test_select_target_strategies(self):
        from synapse.pipelines.apriltag.apriltag_pipeline import TargetChoosingStrategy

        tags = [
            self._res(1, (10, 10), (0, 0, 10, 10)),  # area 100, top-left
            self._res(2, (50, 40), (40, 30, 60, 50)),  # area 400, near center
            self._res(
                3, (90, 70), (80, 60, 100, 80)
            ),  # area 400? 20x20=400, bottom-right
        ]
        # make tag 2 uniquely largest
        tags[1] = self._res(2, (50, 40), (35, 25, 65, 55))  # 30x30 = 900

        frame_center = (50.0, 40.0)

        self.assertIsNone(
            ApriltagPipeline.selectTarget(
                [], TargetChoosingStrategy.LargestArea, frame_center
            )
        )
        self.assertIsNone(
            ApriltagPipeline.selectTarget(
                tags, TargetChoosingStrategy.NoTarget, frame_center
            )
        )

        largest = ApriltagPipeline.selectTarget(
            tags, TargetChoosingStrategy.LargestArea, frame_center
        )
        closest = ApriltagPipeline.selectTarget(
            tags, TargetChoosingStrategy.ClosestCenter, frame_center
        )
        highest = ApriltagPipeline.selectTarget(
            tags, TargetChoosingStrategy.Highest, frame_center
        )
        lowest = ApriltagPipeline.selectTarget(
            tags, TargetChoosingStrategy.Lowest, frame_center
        )

        assert largest is not None
        assert closest is not None
        assert highest is not None
        assert lowest is not None
        self.assertEqual(largest.detection.tagID, 2)
        self.assertEqual(closest.detection.tagID, 2)
        self.assertEqual(highest.detection.tagID, 1)
        self.assertEqual(lowest.detection.tagID, 3)

    def test_apriltag_result_serializes_target_and_clears_tag_id(self):
        from synapse.pipelines.apriltag.apriltag_pipeline import (
            ApriltagResult,
            ApriltagsJson,
        )

        target = self._res(7, (50, 40), (35, 25, 65, 55), ts=1.0)
        other = self._res(3, (10, 10), (0, 0, 10, 10), ts=1.0)
        result = ApriltagResult(None, [other, target], target)

        payload = ApriltagsJson.toDict(result)
        self.assertEqual(payload["tags"][1]["tag_id"], 7)
        target_payload = payload["target"]
        assert isinstance(target_payload, dict)
        self.assertEqual(target_payload["tag_id"], 7)
        self.assertEqual(target_payload["tagPose_screenSpace"], (50, 40))
        self.assertIn("hamming", target_payload)

        no_target_payload = ApriltagsJson.toDict(ApriltagResult(None, [other], None))
        self.assertIsNone(no_target_payload["target"])

        # processTarget publishes selected id and clears to -1 when no target.
        published: list[tuple[str, object]] = []
        pipeline = ApriltagPipeline.__new__(ApriltagPipeline)
        setattr(pipeline, "_ApriltagPipeline__lastTagID", None)
        setattr(
            pipeline,
            "setDataValue",
            lambda key, value, isMsgpack=False: published.append((key, value)),
        )

        pipeline.processTarget(target)
        pipeline.processTarget(target)  # no duplicate publish
        pipeline.processTarget(None)

        self.assertEqual(published, [("tag_id", 7), ("tag_id", -1)])


def test_pose_strategy_defaults_to_coprocessor_final_only():
    from synapse.pipelines.apriltag.apriltag_pipeline import ApriltagPoseStrategy

    settings = ApriltagPipelineSettings()
    assert settings.getSetting(settings.pose_estimation_strategy) == 0
    assert (
        ApriltagPoseStrategy.fromValue(0) == ApriltagPoseStrategy.kCoprocessorFinalOnly
    )
    assert (
        ApriltagPoseStrategy.fromValue(99) == ApriltagPoseStrategy.kCoprocessorFinalOnly
    )


def test_stick_to_ground_is_disabled_when_camera_pose_is_disabled():
    settings = ApriltagPipelineSettings()
    api = settings.getAPI()

    assert "stick_to_ground" not in api.getDisabledSettings()

    result = api.setValue("publish_camera_field_pose", False)
    assert result.isValid
    assert "stick_to_ground" in api.getDisabledSettings()

    result = api.setValue("publish_camera_field_pose", True)
    assert result.isValid
    assert "stick_to_ground" not in api.getDisabledSettings()


def test_final_only_strategy_publishes_combined_pose_without_tag_estimates(
    tmp_path, monkeypatch
):
    (tmp_path / "field.json").write_text(json.dumps(_fieldJson(1, 16.0)))
    pipeline = _pipelineWithFieldMap(monkeypatch, tmp_path, "field.json")

    detections = [_detection(1, 100, 100)]
    cameraPose = Pose3d(Translation3d(5.0, 2.0, 0.5), Rotation3d(0.0, 0.0, 0.0))
    img = np.zeros((720, 1280, 3), dtype=np.uint8)

    with (
        patch.object(pipeline.apriltagDetector, "detect", return_value=detections),
        patch.object(
            pipeline.poseEstimator,
            "estimate",
            return_value=CameraPoseEstimate(0.25, cameraPose),
        ) as estimate,
        patch.object(pipeline, "setDataValue"),
        patch.object(pipeline, "setResults") as setResults,
    ):
        assert pipeline.processFrame(img, 0.0) is img

    estimate.assert_called_once()
    payload = setResults.call_args.args[0]
    assert payload["cameraEstimate_fieldSpace"] is cameraPose
    assert payload["reprojection_error"] == 0.25
    assert len(payload["tags"]) == 1
    assert set(payload["tags"][0]) == {"tag_id", "hamming", "tagPose_screenSpace"}


def test_tag_pose_estimate_uses_tag_local_coordinates():
    cameraMatrix = np.array([[500.0, 0.0, 640.0], [0.0, 500.0, 360.0], [0.0, 0.0, 1.0]])
    tagSize = 0.1651
    # Tag faces -X (front toward smaller X); camera sits in front of it facing +X.
    tagPose = Pose3d(Translation3d(3.0, 2.0, 0.5), Rotation3d(0.0, 0.0, np.pi))
    cameraPose = Pose3d(Translation3d(1.0, 2.0, 0.5), Rotation3d(0.0, 0.0, 0.0))
    detection = _projectedTagDetection(tagPose, cameraPose, cameraMatrix, tagSize)
    estimator = PnPPoseEstimator(
        PnPPoseEstimator.Config(tagSize, cameraMatrix, np.zeros(5))
    )

    estimates = estimator.estimateTagPoses([detection], lambda _: tagPose)

    assert 1 in estimates
    estimate = estimates[1]
    # Camera is 2m directly in front of the tag.
    np.testing.assert_allclose(
        [
            estimate.acceptedPose.X(),
            estimate.acceptedPose.Y(),
            estimate.acceptedPose.Z(),
        ],
        [2.0, 0.0, 0.0],
        atol=1e-4,
    )
    assert 0.0 <= estimate.ambiguity <= 1.0
    assert estimate.acceptedError >= 0.0


def test_all_tag_estimates_strategy_publishes_per_tag_pose(tmp_path, monkeypatch):
    (tmp_path / "field.json").write_text(json.dumps(_fieldJson(1, 16.0)))
    pipeline = _pipelineWithFieldMap(monkeypatch, tmp_path, "field.json")
    pipeline.setSetting("pose_estimation_strategy", 1)  # kCoprocessorAllTagEstimates
    pipeline.setSetting("publish_tag_pose_3d", True)

    detections = [_detection(1, 100, 100)]
    cameraPose = Pose3d(Translation3d(5.0, 2.0, 0.5), Rotation3d(0.0, 0.0, 0.0))
    tagEstimate = ApriltagPoseEstimate(
        ambiguity=0.1,
        acceptedError=0.02,
        rejectedError=0.2,
        acceptedPose=Transform3d(Translation3d(1, 2, 3), Rotation3d()),
        rejectedPose=Transform3d(Translation3d(4, 5, 6), Rotation3d()),
    )
    img = np.zeros((720, 1280, 3), dtype=np.uint8)

    with (
        patch.object(pipeline.apriltagDetector, "detect", return_value=detections),
        patch.object(
            pipeline.poseEstimator,
            "estimate",
            return_value=CameraPoseEstimate(0.25, cameraPose),
        ),
        patch.object(
            pipeline.poseEstimator,
            "estimateTagPoses",
            return_value={1: tagEstimate},
        ),
        patch.object(pipeline, "setDataValue"),
        patch.object(pipeline, "setResults") as setResults,
    ):
        assert pipeline.processFrame(img, 0.0) is img

    payload = setResults.call_args.args[0]
    assert payload["cameraEstimate_fieldSpace"] is cameraPose
    tag = payload["tags"][0]
    assert tag["cameraPose_tagSpace"] is tagEstimate.acceptedPose
    assert tag["ambiguity"] == 0.1
    assert tag["tag_error"] == 0.02
    assert tag["alternate_cameraPose_tagSpace"] is tagEstimate.rejectedPose


def test_publish_tag_pose_3d_disabled_outside_all_tag_estimates():
    settings = ApriltagPipelineSettings()
    api = settings.getAPI()

    assert "publish_tag_pose_3d" in api.getDisabledSettings()  # default is final-only
    result = api.setValue("pose_estimation_strategy", 1)
    assert result.isValid
    assert "publish_tag_pose_3d" not in api.getDisabledSettings()


if __name__ == "__main__":
    unittest.main()

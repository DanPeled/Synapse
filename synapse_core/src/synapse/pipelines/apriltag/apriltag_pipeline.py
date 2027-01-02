# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import math
from dataclasses import dataclass, replace
from enum import Enum
from functools import cache
from pathlib import Path
from typing import Any, Dict, Final, Iterable, List, Optional, Set, Tuple, Union, cast

import cv2
import numpy as np
from synapse.core.config import Config
from synapse.core.pipeline import (
    FrameResult,
    Pipeline,
    PipelineSettings,
    Setting,
    SettingsValue,
    SynapseCamera,
    pipelineResult,
)
from synapse.core.settings_api import (
    BooleanConstraint,
    CameraSettings,
    EnumeratedConstraint,
    FileConstraint,
    ListConstraint,
    NumberConstraint,
    RangeConstraint,
    SettingsMap,
    settingField,
)
from synapse.log import warn
from synapse.pipelines.apriltag.apriltag_detector import (
    AprilTagDetection,
    AprilTagDetector,
    ApriltagPoseEstimate,
    CameraPoseEstimate,
    Corners,
    Homography,
    drawTagDetectionOverlays,
)
from synapse.pipelines.apriltag.apriltag_napa import NapaApriltagDetector
from synapse.pipelines.apriltag.field_loader import ApriltagFieldJson
from synapse.pipelines.apriltag.pnp_pose_estimator import PnPPoseEstimator
from synapse.stypes import CameraID
from typing_extensions import Buffer
from wpimath import Pose3d, Rotation3d, Translation3d, units


class ApriltagVerbosity(Enum):
    kPoseOnly = 0
    kTagDetails = 1
    kTagDetectionData = 2
    kAll = 3

    @classmethod
    def fromValue(cls, value: int) -> "ApriltagVerbosity":
        if value == cls.kPoseOnly.value:
            return cls.kPoseOnly
        if value == cls.kTagDetails.value:
            return cls.kTagDetails
        if value == cls.kTagDetectionData.value:
            return cls.kTagDetectionData
        if value == cls.kAll.value:
            return cls.kAll
        warn(f"Unknown apriltag verbosity: {value}, reverting to default (0)")
        return cls.kPoseOnly


class TargetChoosingStrategy(Enum):
    NoTarget = 0
    LargestArea = 1
    ClosestCenter = 2
    Highest = 3
    Lowest = 4


class ApriltagPoseStrategy(Enum):
    """Where and what pose data is produced from an AprilTag frame."""

    kCoprocessorFinalOnly = 0
    kCoprocessorAllTagEstimates = 1

    @classmethod
    def fromValue(cls, value: int) -> "ApriltagPoseStrategy":
        try:
            return cls(value)
        except ValueError:
            warn(f"Unknown apriltag pose strategy: {value}, reverting to default (0)")
            return cls.kCoprocessorFinalOnly


@cache
def getIgnoredDataByVerbosity(verbosity: ApriltagVerbosity) -> Optional[Set[str]]:
    if verbosity == ApriltagVerbosity.kAll:
        return None

    ignored: Set[str] = set()

    if verbosity.value <= ApriltagVerbosity.kTagDetectionData.value:
        ignored.update({"corners", "homography", "center"})
    if verbosity.value <= ApriltagVerbosity.kTagDetails.value:
        ignored.update({"pose_err", "decision_margin", ApriltagPipeline.kHammingKey})
    if verbosity.value <= ApriltagVerbosity.kPoseOnly.value:
        ignored.update(
            {ApriltagPipelineSettings.tag_family.key, ApriltagPipeline.kTagIDKey}
        )

    return ignored


def filterTagsByIds(
    tags: List[AprilTagDetection],
    tagIds: Optional[Iterable[int]],
) -> List[AprilTagDetection]:
    """Return only tags whose IDs are in tagIds.

    An empty or None tagIds collection means no filtering, so every tag is
    accepted. This keeps the default configuration backwards compatible.
    """
    if not tagIds:
        return tags

    allowedIds = tagIds if isinstance(tagIds, (set, frozenset)) else set(tagIds)
    return [tag for tag in tags if tag.tagID in allowedIds]


DEFAULT_FIELD_MAP_FILE: Final[str] = "deploy/fmap.json"


def _projectRoot() -> Path:
    """Resolve file setting values against the Synapse project root."""
    try:
        return Config.getInstance().path.parent.parent.resolve()
    except (AttributeError, TypeError, OSError):
        return Path.cwd().resolve()


def _resolveFieldMapPath(value: SettingsValue) -> Optional[Path]:
    """Resolve the field-map file setting to a filesystem path."""
    if isinstance(value, Path):
        valueStr = value.as_posix()
    elif isinstance(value, str):
        valueStr = value.strip()
    else:
        return None

    if not valueStr:
        return None

    path = Path(valueStr).expanduser()
    if not path.is_absolute():
        path = _projectRoot() / path
    return path


class ApriltagPipelineSettings(PipelineSettings):
    # WPILib detector options are no longer exposed. They are kept in the
    # detector implementation but are ignored when loading older configs.
    _retiredSettings = frozenset(
        {
            "detector_type",
            "num_threads",
            "refine_edges",
            "quad_decimate",
            "quad_sigma",
            "min_cluster_pixels",
            "max_num_maxima",
            "critical_angle",
            "max_line_fit_mse",
            "min_white_black_diff",
            "deglitch",
        }
    )
    _renamedSettings = {
        "napa_min_tag_px": "min_tag_px",
        "napa_max_hamming": "max_hamming",
        "napa_min_contrast": "min_contrast",
        "napa_min_border_cells": "min_border_cells",
        "napa_sharpening": "sharpening",
        "napa_max_detections": "max_detections",
    }

    def generateSettingsFromMap(self, settingsMap: SettingsMap) -> None:
        migrated = {
            self._renamedSettings[key]: value
            for key, value in settingsMap.items()
            if key in self._renamedSettings
            and self._renamedSettings[key] not in settingsMap
        }
        migrated.update(
            (key, value)
            for key, value in settingsMap.items()
            if key not in self._retiredSettings and key not in self._renamedSettings
        )
        super().generateSettingsFromMap(migrated)

    # ==================== Target ====================
    tag_size = settingField(
        NumberConstraint(minValue=0, maxValue=None),
        default=units.meters(0.1651),
        description="Physical size of the AprilTag in meters.",
        category="<Toolbox/> Target",
    )
    tag_family = settingField(
        EnumeratedConstraint(["tag36h11", "tag16h5"]),
        default="tag36h11",
        description="AprilTag family to detect.",
        category="<Toolbox/> Target",
    )
    target_strategy = settingField(
        EnumeratedConstraint.fromEnum(TargetChoosingStrategy),
        default=TargetChoosingStrategy.LargestArea.value,
        category="<Toolbox/> Target",
    )
    field_map_file = settingField(
        FileConstraint(path="deploy", fileTypes=["json"]),
        default=DEFAULT_FIELD_MAP_FILE,
        description="JSON field map used for tag poses and camera pose estimation.",
        category="<Toolbox/> Target",
    )

    # ==================== Detection ====================

    min_tag_px = settingField(
        NumberConstraint(minValue=8, maxValue=30000, step=1),
        default=32,
        description=(
            "Smallest tag side, in pixels, that is guaranteed to be sampled. "
            "Lower values find smaller/farther tags but cost more."
        ),
        category="<Toolbox/> Detection",
    )
    max_hamming = settingField(
        NumberConstraint(minValue=-1, maxValue=3, step=1),
        default=-1,
        description=(
            "Payload bits that may be corrected. -1 uses the tag family's default."
        ),
        category="<Toolbox/> Detection",
    )
    min_contrast = settingField(
        NumberConstraint(minValue=1, maxValue=255, step=1),
        default=20,
        description=(
            "Minimum grey-level difference between the tag and its white margin."
        ),
        category="<Toolbox/> Detection",
    )
    min_border_cells = settingField(
        NumberConstraint(minValue=0, maxValue=28, step=1),
        default=22,
        description=(
            "Border cells that must read dark before decoding, scaled for the "
            "selected family."
        ),
        category="<Toolbox/> Detection",
    )
    sharpening = settingField(
        NumberConstraint(minValue=0.0, maxValue=1.0),
        default=0.25,
        description="Cell sharpening applied before decoding.",
        category="<Toolbox/> Detection",
    )
    max_detections = settingField(
        NumberConstraint(minValue=1, maxValue=None, step=1),
        default=64,
        description="Maximum number of tags returned per frame.",
        category="<Toolbox/> Detection",
    )
    fit_tag_edges = settingField(
        BooleanConstraint(),
        default=True,
        description=(
            "Refine tag corners against interior cell edges and estimate blur, "
            "shift and clipping bias. Improves pose accuracy on blurred or "
            "overexposed frames at ~0.1-0.2 ms per tag; disable for an "
            "uncalibrated distorting lens."
        ),
        category="<Toolbox/> Detection",
    ).disabledIf(
        bounded=["tag_family"],
        check=lambda api: api.getValue("tag_family") != "tag36h11",
    )
    camera_gamma = settingField(
        NumberConstraint(minValue=0.0, maxValue=4.0),
        default=0.0,
        description=(
            "Gamma already applied to the camera's pixels before capture. 0 "
            "lets NAPA estimate a per-tag correction curve (recommended); set "
            "it above 1 only for gamma-encoded USB/sRGB cameras, using a value "
            "measured with napa_vision.estimate_camera_gamma on real footage. "
            "A wrong value makes corners worse on linear cameras."
        ),
        category="<Toolbox/> Detection",
    ).disabledIf(
        bounded=["tag_family"],
        check=lambda api: api.getValue("tag_family") != "tag36h11",
    )

    # ==================== Filtering ====================

    crop_x = settingField(
        RangeConstraint(minValue=-1, maxValue=1, step=0.01),
        default=[-1, 1],
        category="<Funnel/> Filtering",
    )
    crop_y = settingField(
        RangeConstraint(minValue=-1, maxValue=1, step=0.01),
        default=[-1, 1],
        category="<Funnel/> Filtering",
    )
    tag_filter = settingField(
        ListConstraint(itemType=int),
        default=[],
        description=(
            "Only report detections for these tag IDs. Leave empty to target every tag."
        ),
        category="<Funnel/> Filtering",
    )

    # ==================== Results ====================

    # iteration_count = settingField(
    #     NumberConstraint(minValue=1, maxValue=None, step=1),
    #     default=4,
    #     description="Number of iterations for pose estimation refinement.",
    #     category="<Activity/> Results",
    # )
    pose_estimation_strategy = settingField(
        EnumeratedConstraint.fromEnum(ApriltagPoseStrategy),
        default=ApriltagPoseStrategy.kCoprocessorFinalOnly.value,
        description=(
            "Where pose estimation runs and which pose results are published: "
            "the combined coprocessor MultiTag camera pose only, or that pose "
            "plus per-tag camera-to-tag estimates."
        ),
        category="<Activity/> Results",
    )
    publish_camera_field_pose = settingField(
        BooleanConstraint(),
        default=True,
        description="If True, estimate the camera's pose relative to the field coordinate frame.",
        category="<Activity/> Results",
    )
    stick_to_ground = settingField(
        BooleanConstraint(),
        default=False,
        description="If True, the detected pose will be constrained to the ground plane.",
        category="<Activity/> Results",
    ).disabledIf(
        bounded=["publish_camera_field_pose"],
        check=lambda api: not api.getValue("publish_camera_field_pose"),
    )
    publish_tag_pose_3d = settingField(
        BooleanConstraint(),
        default=False,
        description=(
            "If True, include each tag's camera-relative 3D pose estimate. "
            "Requires the coprocessor all-tag-estimates strategy."
        ),
        category="<Activity/> Results",
    ).disabledIf(
        bounded=["pose_estimation_strategy"],
        check=lambda api: (
            int(api.getValue("pose_estimation_strategy"))
            != ApriltagPoseStrategy.kCoprocessorAllTagEstimates.value
        ),
    )
    verbosity = settingField(
        EnumeratedConstraint.fromEnum(ApriltagVerbosity),
        default=ApriltagVerbosity.kPoseOnly.value,
        description="Level of logging and debug output.",
        category="<Activity/> Results",
    )


@dataclass(slots=True)
class ApriltagDetectionResult:
    detection: AprilTagDetection
    timestamp: float
    tagPoseEstimate: Optional[ApriltagPoseEstimate] = None


@pipelineResult
class ApriltagResult:
    cameraPoseEstimate: Optional[CameraPoseEstimate]
    tagDetections: List[ApriltagDetectionResult]
    target: Optional[ApriltagDetectionResult]


class ApriltagPipeline(Pipeline[ApriltagPipelineSettings, ApriltagResult]):
    kHammingKey: Final[str] = "hamming"
    kTagIDKey: Final[str] = "tag_id"
    kMeasuredMatrixResolutionKey: Final[str] = "measured_res"
    kCameraPoseFieldSpaceKey: Final[str] = "cameraPose_fieldSpace"
    kCameraPoseTagSpaceKey: Final[str] = "cameraPose_tagSpace"
    kAlternateCameraPoseTagSpaceKey: Final[str] = "alternate_cameraPose_tagSpace"
    kTagPoseEstimateKey: Final[str] = "tag_estimate"
    kTagAmbiguityKey: Final[str] = "ambiguity"
    kTagPoseEstimateErrorKey: Final[str] = "tag_error"
    kTagPoseFieldSpaceKey: Final[str] = "tagPose_fieldSpace"
    kTagCenterKey: Final[str] = "tagPose_screenSpace"
    kCameraPoseEstimateKey: Final[str] = "cameraEstimate_fieldSpace"
    kTagDetectionsKey: Final[str] = "tags"
    kReprojectionErrorKey: Final[str] = "reprojection_error"

    def __init__(self, settings: ApriltagPipelineSettings):
        super().__init__(settings)
        self.settings: ApriltagPipelineSettings = settings
        self.cameraMatrix = np.eye(3, dtype=np.float64).tolist()
        self.apriltagDetector: AprilTagDetector = NapaApriltagDetector()
        self.setDetectorConfig(self.cameraIndex)
        self.apriltagDetector.setFamily(
            self.settings.getSetting(self.settings.tag_family)
        )

        self.fmap: ApriltagFieldJson = ApriltagFieldJson.empty()
        self._loadedFieldMapValue = ""
        self._loadFieldMap()

        self.__hadResults: bool = False
        self.__lastTagID: Optional[int] = None
        self.__cropSignature: Optional[Tuple[int, int, Tuple, Tuple]] = None
        self.__cropBounds: Optional[Tuple[int, int, int, int]] = None
        self.__grayscaleBuffer: Optional[np.ndarray] = None
        self.__tagFilterValue: Optional[Tuple[int, ...]] = None
        self.__tagFilterSet: Optional[frozenset[int]] = None
        self.tagEstimates: List[ApriltagDetectionResult] = []
        self.poseEstimator: PnPPoseEstimator = PnPPoseEstimator(
            PnPPoseEstimator.Config(
                self.getSetting(self.settings.tag_size),
                np.eye(3, dtype=np.float64),
                np.zeros(5, dtype=np.float64),
            )
        )
        # Intrinsics are loaded in bind(), once a camera index and its
        # settings are available. Avoid looking up camera -1 during init.

    def _currentFieldMapValue(self) -> str:
        value = self.getSetting(self.settings.field_map_file)
        return value.strip() if isinstance(value, str) else ""

    def _loadFieldMap(self) -> None:
        """Load the field map selected by the file setting."""
        self._loadedFieldMapValue = self._currentFieldMapValue()
        path = _resolveFieldMapPath(self._loadedFieldMapValue)
        if path is None:
            self.fmap = ApriltagFieldJson.empty()
            return

        if not path.is_file():
            warn(f"Field map file not found: {path}")
            self.fmap = ApriltagFieldJson.empty()
            return

        try:
            self.fmap = ApriltagFieldJson.loadField(path)
        except (OSError, ValueError, KeyError, TypeError) as error:
            warn(f"Failed to load field map from '{path.name}': {error}")
            self.fmap = ApriltagFieldJson.empty()

    def close(self) -> None:
        """Release the native AprilTag detector."""
        self.apriltagDetector.close()
        super().close()

    def setDetectorConfig(self, cameraIndex: CameraID) -> None:
        detectorConfig = self.apriltagDetector.getConfig()

        maxHamming = int(self.getSetting(self.settings.max_hamming))
        detectorConfig.minTagPx = int(self.getSetting(self.settings.min_tag_px))
        detectorConfig.maxHamming = None if maxHamming < 0 else maxHamming
        detectorConfig.minContrast = int(self.getSetting(self.settings.min_contrast))
        detectorConfig.minBorderCells = int(
            self.getSetting(self.settings.min_border_cells)
        )
        detectorConfig.sharpening = float(self.getSetting(self.settings.sharpening))
        detectorConfig.maxDetections = int(
            self.getSetting(self.settings.max_detections)
        )
        detectorConfig.fitTagEdges = bool(self.getSetting(self.settings.fit_tag_edges))
        gamma = float(self.getSetting(self.settings.camera_gamma))
        detectorConfig.cameraGamma = None if gamma <= 0.0 else gamma

        self.apriltagDetector.setConfig(detectorConfig)

    def _refreshPoseEstimatorCalibration(self) -> None:
        """Reload intrinsics for the bound camera and active crop/resolution."""
        if self.cameraIndex < 0:
            return

        baseMatrix = np.array(
            self.getCameraMatrix(self.cameraIndex) or np.eye(3), dtype=np.float64
        )
        self.cameraMatrix = baseMatrix.tolist()

        width, height = self.getResolution()
        cropX = self.getSetting(self.settings.crop_x)
        cropY = self.getSetting(self.settings.crop_y)
        offsetX = int((min(cropX) + 1) * 0.5 * width) if cropX else 0
        offsetY = int((min(cropY) + 1) * 0.5 * height) if cropY else 0

        self.poseEstimator.config.cameraMatrix = baseMatrix.copy()
        self.poseEstimator.config.cameraMatrix[0, 2] -= offsetX
        self.poseEstimator.config.cameraMatrix[1, 2] -= offsetY
        self.poseEstimator.config.distCoeffs = np.array(
            self.getDistCoeffs(self.cameraIndex) or [0.0] * 5, dtype=np.float64
        )

    def setCameraSetting(
        self, setting: Union[str, Setting], value: SettingsValue
    ) -> None:
        key = setting if isinstance(setting, str) else setting.key
        super().setCameraSetting(setting, value)
        if key == CameraSettings.resolution.key:
            self._refreshPoseEstimatorCalibration()

    def bind(self, cameraIndex: CameraID, camera: SynapseCamera):
        super().bind(cameraIndex, camera)

        self._refreshPoseEstimatorCalibration()
        self.setDetectorConfig(cameraIndex)
        self.apriltagDetector.setFamily(self.getSetting(self.settings.tag_family))

    def onSettingChanged(self, setting: Setting, value: SettingsValue) -> None:
        if setting.key == self.settings.field_map_file.key:
            newValue = value.strip() if isinstance(value, str) else ""
            if newValue == getattr(self, "_loadedFieldMapValue", None):
                return
            self._loadFieldMap()
            return

        if setting.key in (self.settings.crop_x.key, self.settings.crop_y.key):
            self._refreshPoseEstimatorCalibration()
        if setting.key in [
            self.settings.min_tag_px.key,
            self.settings.max_hamming.key,
            self.settings.min_contrast.key,
            self.settings.min_border_cells.key,
            self.settings.sharpening.key,
            self.settings.max_detections.key,
            self.settings.fit_tag_edges.key,
            self.settings.camera_gamma.key,
            self.settings.tag_family.key,
        ]:
            self.setDetectorConfig(self.cameraIndex)
            self.apriltagDetector.setFamily(
                self.settings.getSetting(self.settings.tag_family)
            )
        elif setting.key == self.settings.tag_size.key:
            self.poseEstimator.config.tagSize = value

    def __calculateCropBounds(
        self, width: int, height: int, crop_x, crop_y
    ) -> Optional[Tuple[int, int, int, int]]:
        if (
            crop_x == self.settings.crop_x.defaultValue
            and crop_y == self.settings.crop_y.defaultValue
        ):  # No Crop needed
            return None

        x1 = min(crop_x)
        x2 = max(crop_x)
        y1 = min(crop_y)
        y2 = max(crop_y)

        x1 = int((x1 + 1) * 0.5 * width)
        x2 = int((x2 + 1) * 0.5 * width)
        y1 = int((y1 + 1) * 0.5 * height)
        y2 = int((y2 + 1) * 0.5 * height)

        # Clamp
        x1 = max(0, min(x1, width))
        x2 = max(0, min(x2, width))
        y1 = max(0, min(y1, height))
        y2 = max(0, min(y2, height))

        # Fix corner ordering
        left = min(x1, x2)
        right = max(x1, x2)
        top = min(y1, y2)
        bottom = max(y1, y2)

        return (left, top, right, bottom)

    def cropImageToFit(self, img, drawOn):
        h, w = img.shape[:2]

        crop_x = self.getSetting(self.settings.crop_x)
        crop_y = self.getSetting(self.settings.crop_y)

        # The crop rectangle only depends on the image size and the crop
        # settings, so only recompute it when one of those changes.
        signature = (w, h, tuple(crop_x), tuple(crop_y))
        if signature != self.__cropSignature:
            self.__cropSignature = signature
            self.__cropBounds = self.__calculateCropBounds(w, h, crop_x, crop_y)

        bounds = self.__cropBounds
        if bounds is None:  # No Crop needed, return original image
            return img

        left, top, right, bottom = bounds

        cv2.rectangle(
            drawOn,
            (left, top),
            (right - 1, bottom - 1),
            (0, 255, 0),
            2,
        )

        return img[top:bottom, left:right]

    @staticmethod
    def _detectionInFrameCoordinates(
        detection: AprilTagDetection, offsetX: int, offsetY: int
    ) -> AprilTagDetection:
        """Translate a cropped detection back to output-frame coordinates.

        Corners and the center are shifted by the crop origin. The homography
        is pre-multiplied by that translation so it maps tag coordinates to
        the same output-frame coordinate space.
        """
        if offsetX == 0 and offsetY == 0:
            return detection

        corners = detection.corners
        translatedCorners = cast(
            Corners,
            tuple(
                corner + (offsetX if index % 2 == 0 else offsetY)
                for index, corner in enumerate(corners)
            ),
        )
        center = (detection.center[0] + offsetX, detection.center[1] + offsetY)

        translation = np.array(
            [[1.0, 0.0, offsetX], [0.0, 1.0, offsetY], [0.0, 0.0, 1.0]],
            dtype=np.float64,
        )
        homography = np.asarray(detection.homography, dtype=np.float64).reshape(3, 3)
        translatedHomography = cast(
            Homography,
            tuple(float(value) for value in (translation @ homography).reshape(-1)),
        )

        return replace(
            detection,
            corners=translatedCorners,
            center=center,
            homography=translatedHomography,
        )

    def __toGrayscale(self, img: np.ndarray) -> np.ndarray:
        height, width = img.shape[:2]

        buffer = self.__grayscaleBuffer
        if buffer is None or buffer.shape[0] != height or buffer.shape[1] != width:
            buffer = np.empty((height, width), dtype=np.uint8)
            self.__grayscaleBuffer = buffer

        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY, dst=buffer)

    @staticmethod
    def selectTarget(
        tags: List[ApriltagDetectionResult],
        strategy: TargetChoosingStrategy,
        frame_center: Tuple[float, float],
    ) -> Optional[ApriltagDetectionResult]:
        if not tags or strategy == TargetChoosingStrategy.NoTarget:
            return None

        match strategy:
            case TargetChoosingStrategy.LargestArea:
                return max(tags, key=lambda tag: tag.detection.area)
            case TargetChoosingStrategy.ClosestCenter:
                return min(
                    tags,
                    key=lambda tag: math.dist(tag.detection.center, frame_center),
                )
            case TargetChoosingStrategy.Highest:
                return min(tags, key=lambda tag: tag.detection.center[1])
            case TargetChoosingStrategy.Lowest:
                return max(tags, key=lambda tag: tag.detection.center[1])

        return None

    def getTarget(
        self, tags: List[ApriltagDetectionResult], strategy: TargetChoosingStrategy
    ) -> Optional[ApriltagDetectionResult]:
        resolution = self.getResolution()
        return self.selectTarget(tags, strategy, (resolution[0] / 2, resolution[1] / 2))

    def processFrame(self, img, timestamp: float) -> FrameResult:
        # Convert image to grayscale for detection
        #
        # TODO: Check equalizing histogram (white and black levels)
        cropped_color = self.cropImageToFit(img, img)
        cropped = self.__toGrayscale(cropped_color)

        bounds = self.__cropBounds
        offsetX, offsetY = (bounds[0], bounds[1]) if bounds is not None else (0, 0)

        detections = self.apriltagDetector.detect(cast(Buffer, cropped))
        tagFilter = self.getSetting(self.settings.tag_filter) or ()
        filterValue = tuple(tagFilter)
        if filterValue != self.__tagFilterValue:
            self.__tagFilterValue = filterValue
            self.__tagFilterSet = frozenset(filterValue) if filterValue else None
        tags = filterTagsByIds(detections, self.__tagFilterSet)

        self.tagEstimates.clear()
        for tag in tags:
            self.processTag(tag, timestamp)

        # Only tags present in the field map can contribute to a field pose.
        # Keep that set once so drawing and pose estimation agree on which
        # detections are usable without repeating field-map lookups per overlay.
        usableTags = [
            tag for tag in tags if self.fmap.getTagPose(tag.tagID) is not None
        ]

        poseStrategy = ApriltagPoseStrategy.fromValue(
            int(self.getSetting(self.settings.pose_estimation_strategy))
        )
        fieldposeEnabled = poseStrategy in (
            ApriltagPoseStrategy.kCoprocessorFinalOnly,
            ApriltagPoseStrategy.kCoprocessorAllTagEstimates,
        ) and self.getSetting(self.settings.publish_camera_field_pose)
        publishTagPoses = (
            poseStrategy == ApriltagPoseStrategy.kCoprocessorAllTagEstimates
        )
        tagPoseEstimates = (
            self.poseEstimator.estimateTagPoses(usableTags, self.fmap.getTagPose)
            if publishTagPoses
            else {}
        )
        for result in self.tagEstimates:
            result.tagPoseEstimate = tagPoseEstimates.get(result.detection.tagID)

        # PnP consumes cropped coordinates with an adjusted principal point.
        # Everything shown to callers (overlays, published centers, targeting)
        # uses output-frame coordinates instead.
        frameDetections = [
            self._detectionInFrameCoordinates(tag, offsetX, offsetY)
            for tag in detections
        ]
        frameUsableTags = [
            self._detectionInFrameCoordinates(tag, offsetX, offsetY)
            for tag in usableTags
        ]
        frameTagEstimates = [
            replace(
                result,
                detection=self._detectionInFrameCoordinates(
                    result.detection, offsetX, offsetY
                ),
            )
            for result in self.tagEstimates
        ]

        stickToGround = self.getSetting(self.settings.stick_to_ground)

        cameraPoseEstimate: Optional[CameraPoseEstimate] = (
            self.poseEstimator.estimate(usableTags, self.fmap.getTagPose)
            if fieldposeEnabled
            else None
        )

        if stickToGround:
            if cameraPoseEstimate is not None:
                cameraPoseEstimate.cameraPoseEstimate = Pose3d(
                    Translation3d(
                        cameraPoseEstimate.cameraPoseEstimate.X(),
                        cameraPoseEstimate.cameraPoseEstimate.Y(),
                        0,
                    ),
                    Rotation3d(
                        0, 0, cameraPoseEstimate.cameraPoseEstimate.rotation().Z()
                    ),
                )

        drawTagDetectionOverlays(
            img=img,
            tags=frameDetections,
            processedTags=frameUsableTags,
        )

        target = self.selectTarget(
            frameTagEstimates,
            TargetChoosingStrategy(self.getSetting(self.settings.target_strategy)),
            (img.shape[1] / 2, img.shape[0] / 2),
        )
        self.processTarget(target)

        if not self.tagEstimates:
            if self.__hadResults:
                self.__hadResults = False
                self.setDataValue("hasResults", False)
            self.setResults(None)
            return img

        if not self.__hadResults:
            self.__hadResults = True
            self.setDataValue("hasResults", True)

        result = ApriltagResult(
            cameraPoseEstimate,
            frameTagEstimates,
            target,
        )
        self.setResults(ApriltagsJson.toDict(result))  # TODO: Rate Limit NT

        return img

    def processTag(
        self,
        tag: AprilTagDetection,
        timestamp: float,
    ) -> None:
        if tag.tagID < 0 or tag.tagID not in self.fmap.fieldMap:
            warn(f"Invalid tagID: {tag.tagID}")
            return

        self.tagEstimates.append(ApriltagDetectionResult(tag, timestamp))

    def processTarget(self, target: Optional[ApriltagDetectionResult]) -> None:
        tagID = target.detection.tagID if target is not None else -1

        # Only publish when the value actually changes; this key would otherwise
        # be re-sent (and serialized to NetworkTables + the UI) for every tag on
        # every frame. Publish -1 when no target is selected so stale IDs are cleared.
        if tagID != self.__lastTagID:
            self.__lastTagID = tagID
            self.setDataValue(self.kTagIDKey, tagID)


class ApriltagsJson:
    @classmethod
    def _tagToDict(cls, tag: ApriltagDetectionResult) -> Dict[str, Any]:
        data: Dict[str, Any] = {  # TODO: Expose settings to choose what values to send
            ApriltagPipeline.kTagIDKey: tag.detection.tagID,
            ApriltagPipeline.kHammingKey: tag.detection.hamming,
            ApriltagPipeline.kTagCenterKey: tag.detection.center,
        }
        estimate = tag.tagPoseEstimate
        if estimate is not None:
            data.update(
                {
                    ApriltagPipeline.kCameraPoseTagSpaceKey: estimate.acceptedPose,
                    ApriltagPipeline.kTagAmbiguityKey: estimate.ambiguity,
                    ApriltagPipeline.kTagPoseEstimateErrorKey: estimate.acceptedError,
                }
            )
            if estimate.rejectedError > 0.0:
                data[ApriltagPipeline.kAlternateCameraPoseTagSpaceKey] = (
                    estimate.rejectedPose
                )
        return data

    @classmethod
    def toDict(cls, result: ApriltagResult) -> Dict[str, Any]:
        tags: List[dict] = [cls._tagToDict(tag) for tag in result.tagDetections]

        return {
            "target": cls._tagToDict(result.target)
            if result.target is not None
            else None,
            ApriltagPipeline.kCameraPoseEstimateKey: result.cameraPoseEstimate.cameraPoseEstimate
            if result.cameraPoseEstimate is not None
            else None,
            ApriltagPipeline.kTagDetectionsKey: tags,
            ApriltagPipeline.kReprojectionErrorKey: result.cameraPoseEstimate.reprojectionError
            if result.cameraPoseEstimate is not None
            else 0.0,
        }

    @classmethod
    def empty(cls) -> List[Dict[str, Any]]:
        return []

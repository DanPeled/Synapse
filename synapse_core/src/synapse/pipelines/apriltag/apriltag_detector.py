# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Final, Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from synapse.stypes import Frame
from typing_extensions import Buffer
from wpimath import Pose3d, Rotation3d, Transform3d, Translation3d

Homography = Tuple[float, float, float, float, float, float, float, float, float]
Corners = Tuple[float, float, float, float, float, float, float, float]
Scalar = Sequence[float | int]
Color = Tuple[int, int, int]

TAG_BORDER_RED: Final[Color] = (0, 0, 255)
TAG_BORDER_GREEN: Final[Color] = (0, 255, 0)
TAG_ID_BLUE: Final[Color] = (255, 0, 0)


def makeCorners(
    x0: float = 0.0,
    y0: float = 0.0,
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
) -> Corners:
    """Constructs a Corners tuple with 8 float values.

    Args:
        x0 (float, optional): X coordinate of corner 0. Defaults to 0.0.
        y0 (float, optional): Y coordinate of corner 0. Defaults to 0.0.
        x1 (float, optional): X coordinate of corner 1. Defaults to 0.0.
        y1 (float, optional): Y coordinate of corner 1. Defaults to 0.0.
        x2 (float, optional): X coordinate of corner 2. Defaults to 0.0.
        y2 (float, optional): Y coordinate of corner 2. Defaults to 0.0.
        x3 (float, optional): X coordinate of corner 3. Defaults to 0.0.
        y3 (float, optional): Y coordinate of corner 3. Defaults to 0.0.

    Returns:
        Corners: Tuple of 8 floats representing the four (x, y) corners.
    """
    return (x0, y0, x1, y1, x2, y2, x3, y3)


@dataclass(frozen=True, slots=True)
class AprilTagDetection:
    """Represents the result of an AprilTag detection.

    Attributes:
        tagID (int): Unique identifier of the detected tag.
        homography (Homography): 3x3 homography matrix as a flat tuple.
        hamming (int): Hamming distance for error correction.
        corners (Corners): Flat tuple of 8 floats representing 4 (x, y) corners.
        center (Tuple[int, int]): Center pixel coordinates of the tag.
    """

    tagID: int
    homography: Homography
    hamming: int
    corners: Corners
    center: Tuple[int, int]

    @property
    def area(self) -> float:
        """Returns the area of the detected tag in pixels²."""
        points = self.corners
        return (
            abs(
                sum(
                    points[i] * points[(i + 3) % 8]
                    - points[(i + 1) % 8] * points[(i + 2) % 8]
                    for i in range(0, 8, 2)
                )
            )
            / 2
        )


@dataclass(frozen=True, slots=True)
class ApriltagPoseEstimate:
    """Represents an estimated 3D pose of an AprilTag.

    Attributes:
        ambiguity (float): Ambiguity score of the pose estimate.
        error1 (float): Reprojection error for the first pose solution.
        error2 (float): Reprojection error for the second pose solution.
        pose1 (Transform3d): First possible 3D pose of the tag.
        pose2 (Transform3d): Second possible 3D pose of the tag.
    """

    ambiguity: float
    acceptedError: float
    rejectedError: float
    acceptedPose: Transform3d
    rejectedPose: Transform3d


class AprilTagDetector(ABC):
    """Abstract base class for AprilTag detectors."""

    @dataclass
    class Config:
        """Configuration for AprilTag detection.

        Attributes:
            numThreads (int): Number of threads used for detection. Defaults to 1.
            refineEdges (bool): Whether to refine tag edges. Defaults to True.
            quadDecimate (float): Decimation factor for image preprocessing. Defaults to 2.0.
            quadSigma (float): Sigma value for Gaussian blur. Defaults to 0.0.
        """

        numThreads: int = 1
        refineEdges: bool = True
        quadDecimate: float = 2.0
        quadSigma: float = 0.0
        minClusterPixels: int = 300
        maxNumMaxima: int = 10
        criticalAngle: float = math.radians(45)
        minWhiteBlackDiff: int = 3
        maxLineFitMSE: float = 10.0
        deglitch: bool = False

        # Detector-specific tuning. Backends that do not support a parameter
        # ignore it. These defaults match NAPA's own defaults.
        minTagPx: int = 32
        maxHamming: Optional[int] = None
        minContrast: int = 20
        minBorderCells: int = 22
        sharpening: float = 0.25
        maxDetections: int = 64
        fitTagEdges: bool = False
        # None (or 1.0) lets NAPA estimate a per-tag correction curve; a value
        # above 1 tells it the gamma already encoded into the camera's pixels.
        cameraGamma: Optional[float] = None

    @abstractmethod
    def detect(self, frame: Buffer) -> List[AprilTagDetection]:
        """Detect AprilTags in a given frame.

        Args:
            frame (Buffer): Input image buffer.

        Returns:
            List[AprilTagDetection]: List of detected AprilTags.
        """
        ...

    @abstractmethod
    def setFamily(self, fam: str) -> None:
        """Set the AprilTag family to detect.

        Args:
            fam (str): The tag family name (e.g., "tag36h11").
        """
        ...

    @abstractmethod
    def setConfig(self, config: Config) -> None:
        """Set the detector configuration.

        Args:
            config (Config): Detection configuration.
        """
        ...

    @abstractmethod
    def getConfig(self) -> Config: ...

    def close(self) -> None:
        """Release any resources held by the detector.

        Detectors that do not own native resources can leave this as a no-op.
        """
        pass


def _fillTagBorderPoints(tag: AprilTagDetection, points: np.ndarray) -> np.ndarray:
    """Fill a reusable (4, 2) buffer with one tag's corners."""
    corners = tag.corners
    points[0, 0], points[0, 1] = round(corners[0]), round(corners[1])
    points[1, 0], points[1, 1] = round(corners[2]), round(corners[3])
    points[2, 0], points[2, 1] = round(corners[4]), round(corners[5])
    points[3, 0], points[3, 1] = round(corners[6]), round(corners[7])
    return points


def _tagBorderContours(tags: Sequence[AprilTagDetection]) -> List[np.ndarray]:
    """Build one contiguous points array and return per-tag views into it."""
    # OpenCV accepts non-owning ndarray views, so this replaces one allocation
    # per tag with a single allocation per draw call. The buffer is bounded by
    # the number of detections already produced for this frame.
    points = np.empty((len(tags), 4, 2), dtype=np.int32)
    for index, tag in enumerate(tags):
        _fillTagBorderPoints(tag, points[index])
    return [points[index] for index in range(len(tags))]


def drawTagBorders(
    img: Frame,
    tags: Iterable[AprilTagDetection],
    color: Scalar = TAG_BORDER_GREEN,
    thickness: int = 2,
) -> None:
    """Draw all tag borders with one OpenCV call."""
    tagList = tags if isinstance(tags, Sequence) else list(tags)
    contours = _tagBorderContours(tagList)
    if contours:
        cv2.polylines(img, contours, True, color, thickness)


def drawTagIds(
    img: Frame,
    tags: Iterable[AprilTagDetection],
    color: Scalar = TAG_ID_BLUE,
) -> None:
    """Draw each tag's ID in blue over the tag center by default."""
    font = cv2.FONT_HERSHEY_SIMPLEX
    fontScale = 1.5
    thickness = 2
    for tag in tags:
        label = str(tag.tagID)
        (textWidth, textHeight), _ = cv2.getTextSize(label, font, fontScale, thickness)
        centerX, centerY = tag.center
        cv2.putText(
            img,
            label,
            (int(centerX - textWidth / 2), int(centerY + textHeight / 2)),
            font,
            fontScale,
            color,
            thickness,
            cv2.LINE_AA,
        )


def drawTagDetectionOverlays(
    img: Frame,
    tags: Iterable[AprilTagDetection],
    processedTags: Iterable[AprilTagDetection],
) -> None:
    """Draw color-coded tag borders and IDs for processed tags.

    Red borders mark detections excluded by the tag filter or missing a field
    pose; green borders mark detections with a usable field pose. Tag IDs are
    drawn in blue on every detection.
    """
    allTags = list(tags)
    usableTags = list(processedTags)
    usableIds = {tag.tagID for tag in usableTags}
    rejectedTags = [tag for tag in allTags if tag.tagID not in usableIds]

    drawTagBorders(img, rejectedTags, TAG_BORDER_RED, thickness=3)
    drawTagBorders(img, usableTags, TAG_BORDER_GREEN, thickness=3)
    drawTagIds(img, allTags)


def drawTagDetectionMarker(
    tag: AprilTagDetection,
    img: Frame,
    color: Scalar = (255, 255, 0),
) -> None:
    """Draw a standalone 2D border, center, and ID for an AprilTag."""
    drawTagBorders(img, (tag,), TAG_BORDER_GREEN)

    corners = tag.corners
    centerX = int((corners[0] + corners[2] + corners[4] + corners[6]) / 4)
    centerY = int((corners[1] + corners[3] + corners[5] + corners[7]) / 4)
    cv2.circle(img, (centerX, centerY), radius=4, color=TAG_BORDER_RED, thickness=-1)

    drawTagIds(img, (tag,), color)


def opencvToWPI(opencv: Transform3d) -> Transform3d:
    """Convert an OpenCV-style Transform3d to a WPILib-style Transform3d.

    Args:
        opencv (Transform3d): OpenCV-style transform.

    Returns:
        Transform3d: WPILib-compatible transform.
    """
    return Transform3d(  # NOTE: Should be correct
        translation=Translation3d(
            x=opencv.X(),
            y=opencv.Z(),
            z=opencv.Y(),
        ),
        rotation=Rotation3d(
            roll=opencv.rotation().Z(),
            pitch=opencv.rotation().X(),
            yaw=opencv.rotation().Y(),
        ),
    )


@dataclass
class CameraPoseEstimate:
    """Estimated camera pose in field coordinates."""

    reprojectionError: float
    cameraPoseEstimate: Pose3d

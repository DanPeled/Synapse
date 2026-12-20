# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, List, Optional, Tuple, cast

import cv2
import numpy as np
from synapse.pipelines.apriltag.apriltag_detector import CameraPoseEstimate
from synapse.pipelines.apriltag.apriltag_robotpy import AprilTagDetection
from synapse.pipelines.apriltag.field_loader import TagId
from wpimath import Pose3d, Quaternion, Rotation3d, Transform3d, Translation3d, units

_ObjectPointsKey = Tuple[int, float, float, float, float, float, float, float]


@lru_cache(maxsize=64)
def _objectPointsForPose(
    tagId: TagId,
    tagSize: float,
    x: float,
    y: float,
    z: float,
    quaternionW: float,
    quaternionX: float,
    quaternionY: float,
    quaternionZ: float,
) -> Tuple[Tuple[float, float, float], ...]:
    """Build the four field-space corners for one stable tag pose."""
    norm = math.sqrt(
        quaternionW**2 + quaternionX**2 + quaternionY**2 + quaternionZ**2
    )
    if norm == 0:
        norm = 1.0
    pose = Pose3d(
        Translation3d(x, y, z),
        Rotation3d(
            Quaternion(
                quaternionW / norm,
                quaternionX / norm,
                quaternionY / norm,
                quaternionZ / norm,
            )
        ),
    )
    halfSize = tagSize / 2.0
    corners = (
        (0.0, halfSize, -halfSize),
        (0.0, -halfSize, -halfSize),
        (0.0, -halfSize, halfSize),
        (0.0, halfSize, halfSize),
    )
    return tuple(
        cast(Tuple[float, float, float], tuple(wpilibTranslationToOpenCv(
            (
                pose + Transform3d(Translation3d(*corner), Rotation3d())
            ).translation()
        )))
        for corner in corners
    )


class PnPPoseEstimator:
    @dataclass(slots=True)
    class Config:
        tagSize: units.meters
        cameraMatrix: np.ndarray
        distCoeffs: np.ndarray
        method: int = cv2.SOLVEPNP_SQPNP

    def __init__(self, config: Config) -> None:
        self.config = config

    def __getObjectPoints(
        self,
        tagPose: Pose3d,
        tagSize: units.meters,
        tagId: TagId,
    ) -> List:
        """Return field corners in upstream AprilTag order.

        Detections expose corners as bottom-left, bottom-right, top-right,
        top-left. In WPILib tag-local coordinates, +Y points left and +Z points
        up, so bottom-left is at positive local Y and negative local Z.
        """
        translation = tagPose.translation()
        quaternion = tagPose.rotation().getQuaternion()
        return list(
            _objectPointsForPose(
                tagId,
                float(tagSize),
                translation.X(),
                translation.Y(),
                translation.Z(),
                quaternion.W(),
                quaternion.X(),
                quaternion.Y(),
                quaternion.Z(),
            )
        )

    def setConfig(self, config: Config) -> None:
        self.config = config

    def estimate(
        self,
        tags: List[AprilTagDetection],
        getTagPose: Callable[[TagId], Pose3d | None],
    ) -> Optional[CameraPoseEstimate]:
        objectPoints = []
        imagePoints = []
        usableTagCount = 0

        if len(tags) == 0:
            return None

        for tag in tags:
            tagPose = getTagPose(tag.tagID)

            if tagPose is None:
                continue

            usableTagCount += 1
            objectPoints.extend(
                self.__getObjectPoints(tagPose, self.config.tagSize, tag.tagID)
            )

            imagePoints.extend(tag.corners)

        if usableTagCount == 0:
            return None

        if len(objectPoints) < 4:
            return None

        objectPoints = np.asarray(objectPoints, dtype=np.float64).reshape(-1, 3)
        imagePoints = np.asarray(imagePoints, dtype=np.float64).reshape(-1, 2)

        # IPPE_SQUARE expects a centred square in object space. The object
        # points here are absolute field coordinates and may be rotated with
        # the tag, so it produces an incorrect pose for a single tag. SQPNP
        # handles that case without an initial estimate.
        flags = (
            cv2.SOLVEPNP_SQPNP
            if usableTagCount == 1
            else cv2.SOLVEPNP_ITERATIVE
        )
        _, rvecs, tvecs, errors = cv2.solvePnPGeneric(
            objectPoints,
            imagePoints,
            self.config.cameraMatrix,
            self.config.distCoeffs,
            flags=flags,
        )

        errorArray = np.asarray(errors).reshape(-1)
        best = int(np.argmin(errorArray))

        # openCvPoseToWpilib returns the field-to-camera transform; invert it
        # to publish the camera pose in field coordinates.
        fieldToCamera = openCvPoseToWpilib(tvecs[best], rvecs[best])
        cameraPose = Transform3d(
            fieldToCamera.translation(), fieldToCamera.rotation()
        ).inverse()
        return CameraPoseEstimate(
            float(errorArray[best]),
            Pose3d(cameraPose.translation(), cameraPose.rotation()),
        )


def openCvPoseToWpilib(tvec: np.ndarray, rvec: np.ndarray) -> Pose3d:
    """Convert an OpenCV field-to-camera transform to WPILib coordinates."""
    return Pose3d(
        Translation3d(tvec[2][0], -tvec[0][0], -tvec[1][0]),
        Rotation3d(
            np.array([rvec[2][0], -rvec[0][0], -rvec[1][0]]),
            math.sqrt(rvec[0][0] ** 2 + rvec[1][0] ** 2 + rvec[2][0] ** 2),
        ),
    )


def wpilibTranslationToOpenCv(translation: Translation3d) -> List[float]:
    return [-translation.Y(), -translation.Z(), translation.X()]

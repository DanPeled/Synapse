# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Tuple, cast

import cv2
import numpy as np
from synapse.pipelines.apriltag.apriltag_detector import (
    ApriltagPoseEstimate,
    CameraPoseEstimate,
)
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
    norm = math.sqrt(quaternionW**2 + quaternionX**2 + quaternionY**2 + quaternionZ**2)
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
        cast(
            Tuple[float, float, float],
            tuple(
                wpilibTranslationToOpenCv(
                    (
                        pose + Transform3d(Translation3d(*corner), Rotation3d())
                    ).translation()
                )
            ),
        )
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
        flags = cv2.SOLVEPNP_SQPNP if usableTagCount == 1 else cv2.SOLVEPNP_ITERATIVE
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

    def estimateTagPoses(
        self,
        tags: List[AprilTagDetection],
        getTagPose: Callable[[TagId], Pose3d | None],
    ) -> Dict[TagId, ApriltagPoseEstimate]:
        """Estimate camera-to-tag transforms for every tag present in the field map.

        Object points are expressed in tag-local coordinates, so each solution
        is a camera-to-tag ``Transform3d`` in WPILib coordinates regardless of
        where the tag is mounted on the field. Planar tags yield two candidate
        poses; ``ambiguity`` is derived from their reprojection errors (0.0 =
        equally good solutions, 1.0 = a single good solution).
        """
        if not tags:
            return {}

        objectPoints = np.asarray(
            _objectPointsForPose(
                0, float(self.config.tagSize), 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0
            ),
            dtype=np.float64,
        )
        estimates: Dict[TagId, ApriltagPoseEstimate] = {}
        for tag in tags:
            if getTagPose(tag.tagID) is None:
                continue

            _, rvecs, tvecs, errors = cv2.solvePnPGeneric(
                objectPoints,
                np.asarray(tag.corners, dtype=np.float64).reshape(-1, 2),
                self.config.cameraMatrix,
                self.config.distCoeffs,
                flags=cv2.SOLVEPNP_SQPNP,
            )
            errorArray = np.asarray(errors).reshape(-1)
            if errorArray.size == 0:
                continue

            order = np.argsort(errorArray)
            acceptedError = float(errorArray[order[0]])
            acceptedPose = _cameraToTagTransform(tvecs[order[0]], rvecs[order[0]])
            if order.size > 1:
                rejectedError = float(errorArray[order[1]])
                ambiguity = min(
                    1.0,
                    max(
                        0.0,
                        (rejectedError - acceptedError)
                        / (rejectedError + acceptedError + 1e-9),
                    ),
                )
                rejectedPose = _cameraToTagTransform(tvecs[order[1]], rvecs[order[1]])
            else:
                rejectedError = 0.0
                ambiguity = 1.0
                rejectedPose = acceptedPose

            estimates[tag.tagID] = ApriltagPoseEstimate(
                ambiguity=ambiguity,
                acceptedError=acceptedError,
                rejectedError=rejectedError,
                acceptedPose=acceptedPose,
                rejectedPose=rejectedPose,
            )
        return estimates


def _cameraToTagTransform(tvec: np.ndarray, rvec: np.ndarray) -> Transform3d:
    """Convert an OpenCV tag-to-camera pose to a WPILib camera-to-tag transform."""
    tagToCamera = openCvPoseToWpilib(tvec, rvec)
    return Transform3d(tagToCamera.translation(), tagToCamera.rotation()).inverse()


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

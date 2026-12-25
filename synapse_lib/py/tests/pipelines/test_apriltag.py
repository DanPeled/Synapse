# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import math
import unittest

from synapselib.pipelines.apriltag import ApriltagDetection, ApriltagResult


class TestApriltagClasses(unittest.TestCase):
    def test_detection_equality_and_hash(self):
        d1 = ApriltagDetection(
            1,
            0,
            [0, 0],
        )
        d2 = ApriltagDetection(1, 0, [0, 0])
        self.assertEqual(d1, d2)
        self.assertEqual(hash(d1), hash(d2))

    def test_result_equality_and_hash(self):
        detection = ApriltagDetection(1, 0, [0, 0])
        r1 = ApriltagResult(
            tags=[detection],
            cameraEstimate_fieldSpace=[0, 0, 0, 0, 0, 0],
            target=detection,
            reprojection_error=0.0,
        )
        r2 = ApriltagResult(
            tags=[detection],
            cameraEstimate_fieldSpace=[0, 0, 0, 0, 0, 0],
            target=detection,
            reprojection_error=0.0,
        )
        self.assertEqual(r1, r2)
        self.assertEqual(hash(r1), hash(r2))

    def test_result_without_camera_estimate(self):
        result = ApriltagResult(
            tags=[],
            cameraEstimate_fieldSpace=None,
            target=None,
            reprojection_error=0.0,
        )
        self.assertIsNone(result.cameraEstimate_fieldSpace3d)
        self.assertIsNone(result.target)
        self.assertIsInstance(hash(result), int)

    def test_camera_estimate_requires_six_values(self):
        result = ApriltagResult(
            tags=[],
            cameraEstimate_fieldSpace=[0, 0, 0],
            target=None,
            reprojection_error=0.0,
        )
        with self.assertRaises(ValueError):
            _ = result.cameraEstimate_fieldSpace3d

    def test_camera_to_target_helpers(self):
        detection = ApriltagDetection(
            1,
            0,
            [0, 0],
            cameraPose_tagSpace=[0.5, 0.25, 1.0, 0.0, 0.0, 90.0],
            alternate_cameraPose_tagSpace=[-0.5, -0.25, 1.0, 0.0, 0.0, -90.0],
            ambiguity=0.8,
            tag_error=0.02,
        )

        accepted = detection.cameraPose_tagSpace3d
        alternate = detection.alternateCameraPose_tagSpace3d
        assert accepted is not None
        assert alternate is not None
        self.assertAlmostEqual(accepted.translation().X(), 0.5)
        self.assertAlmostEqual(accepted.translation().Z(), 1.0)
        self.assertAlmostEqual(accepted.rotation().Z(), math.pi / 2)
        self.assertAlmostEqual(alternate.translation().X(), -0.5)
        self.assertAlmostEqual(alternate.rotation().Z(), -math.pi / 2)
        self.assertEqual(detection.ambiguity, 0.8)
        self.assertEqual(detection.tag_error, 0.02)

    def test_camera_to_target_helpers_without_estimates(self):
        detection = ApriltagDetection(1, 0, [0, 0])
        self.assertIsNone(detection.cameraPose_tagSpace3d)
        self.assertIsNone(detection.alternateCameraPose_tagSpace3d)

        malformed = ApriltagDetection(1, 0, [0, 0], cameraPose_tagSpace=[0, 0, 0])
        with self.assertRaises(ValueError):
            _ = malformed.cameraPose_tagSpace3d


if __name__ == "__main__":
    unittest.main()

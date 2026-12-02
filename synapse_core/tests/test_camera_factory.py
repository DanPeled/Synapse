# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import unittest
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch

from cscore import UsbCameraInfo, VideoMode
from synapse.core.camera.cscore_camera import CsCoreCamera
from synapse.core.camera_factory import CameraFactory


class TestCsCoreCamera(unittest.TestCase):
    @patch("synapse.core.camera.cscore_camera.UsbCamera")
    @patch("synapse.core.camera.cscore_camera.CameraServer.getVideo")
    def test_create_with_usb_index(self, mock_get_video, mock_usb_camera):
        camera_instance = MagicMock()
        camera_instance.getVideoMode.return_value = VideoMode()
        mock_usb_camera.return_value = camera_instance
        mock_get_video.return_value = MagicMock()
        camera_instance.enumerateProperties.return_value = []

        cam = CsCoreCamera.create(index=0, path="/dev/video0")

        self.assertIsInstance(cam, CsCoreCamera)
        mock_usb_camera.assert_called_once()
        mock_get_video.assert_called_once_with(camera_instance)

    def test_set_and_get_property_meta(self):
        cam = CsCoreCamera()
        cam._properties = {
            "brightness": MagicMock(
                getMin=lambda: 0, getMax=lambda: 100, getDefault=lambda: 50
            )
        }
        cam.propertyMeta = {"brightness": {"min": 0, "max": 100, "default": 50}}

        self.assertIn("brightness", cam.propertyMeta)
        self.assertEqual(cam.propertyMeta["brightness"]["default"], 50)

    @patch("synapse.core.camera.cscore_camera.CvSink")
    def test_grabFrame_logic(self, mock_sink):
        cam = CsCoreCamera()
        cam.sink = MagicMock()
        cam.sink.grabFrame.return_value = 10

        # Run a single iteration
        result = cam.sink.grabFrame()
        self.assertEqual(result, 10)

    def test_get_resolution(self):
        cam = CsCoreCamera()
        cam.camera = MagicMock()
        cam.camera.getVideoMode.return_value.width = 640
        cam.camera.getVideoMode.return_value.height = 480

        res = cam.getResolution()
        self.assertEqual(res, (640, 480))

    def test_get_max_fps(self):
        cam = CsCoreCamera()
        cam.camera = MagicMock()
        cam.camera.getVideoMode.return_value.fps = 30
        self.assertEqual(cam.getMaxFPS(), 30)


class TestCameraFactory(unittest.TestCase):
    def test_resolve_path_uses_macos_uuid(self):
        info = cast(UsbCameraInfo, SimpleNamespace(dev=0, path="camera-uuid"))

        with patch("synapse.core.camera_factory.sys.platform", "darwin"):
            path = CameraFactory.resolvePath(info)

        self.assertEqual(path, "camera-uuid")

    def test_resolve_path_uses_device_id_elsewhere(self):
        info = cast(UsbCameraInfo, SimpleNamespace(dev=2, path="/dev/video2"))

        with patch("synapse.core.camera_factory.sys.platform", "linux"):
            path = CameraFactory.resolvePath(info)

        self.assertEqual(path, 2)


if __name__ == "__main__":
    unittest.main()

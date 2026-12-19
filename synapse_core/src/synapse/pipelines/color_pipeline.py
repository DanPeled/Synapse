# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from synapse.core.pipeline import Pipeline, PipelineResult
from synapse.core.settings_api import (
    BooleanConstraint,
    EnumeratedConstraint,
    NumberConstraint,
    PipelineSettings,
    RangeConstraint,
    settingField,
)
from synapse.stypes import Frame


class ColorDetectSettings(PipelineSettings):
    """
    Settings for the Color Detection Pipeline.

    Attributes:
        h_lower, s_lower, v_lower: Lower bounds for HSV thresholding.
        h_upper, s_upper, v_upper: Upper bounds for HSV thresholding.
        morph_kernel: Kernel size for morphological operations.
        min_area: Minimum contour area to consider a detection.
        result_strategy: Strategy to select the primary detection.
        publish_all_detections: Whether to send all detections or only the main one.
    """

    h = settingField(
        RangeConstraint(0, 179),
        default=[0, 120],
        description="Lower bound for hue (0-179)",
        category="<Funnel/> Target",
    )
    s = settingField(
        RangeConstraint(0, 255),
        default=[0, 100],
        category="<Funnel/> Target",
    )
    v = settingField(
        RangeConstraint(0, 255),
        default=[100, 255],
        category="<Funnel/> Target",
    )
    morph_kernel = settingField(
        NumberConstraint(minValue=1, maxValue=20, step=1),
        default=5,
        description="Kernel size for morphological opening and closing",
        category="<Funnel/> Target",
    )
    min_area = settingField(
        NumberConstraint(minValue=0, maxValue=None),
        default=500,
        description="Minimum contour area to be considered a valid detection",
        category="<Funnel/> Filtering",
    )
    result_strategy = settingField(
        EnumeratedConstraint(
            options=["largest_area", "closest_to_center", "first_detected"]
        ),
        default="largest_area",
        description="Strategy to select the primary detection from all detections",
        category="<Funnel/> Filtering",
    )
    publish_all_detections = settingField(
        BooleanConstraint(),
        default=True,
        description="If True, all detections will be sent; otherwise, only the main detection is sent.",
        category="Results",
    )


@dataclass(slots=True)
class ColorDetection:
    """
    Represents a single color detection result.

    Attributes:
        bbox: Bounding box [x, y, w, h]
        center: Center of the detection [x, y]
        area: Area of the detected contour
    """

    bbox: List[float]
    center: List[float]
    area: float


@dataclass(slots=True)
class ColorResult(PipelineResult):
    """
    Holds all color detections for a single frame.

    Attributes:
        detections: List of ColorDetection objects
        main_detection: The selected primary detection (optional)
    """

    timestamp: float
    detections: List[ColorDetection]
    main_detection: Optional[ColorDetection] = None


class ColorPipeline(Pipeline[ColorDetectSettings, ColorResult]):
    """
    Pipeline for detecting objects of a specific color using HSV thresholds.
    """

    def __init__(self, settings: ColorDetectSettings):
        super().__init__(settings)
        self._scratchShape: Optional[Tuple[int, ...]] = None
        self._hsv: Optional[np.ndarray] = None
        self._mask: Optional[np.ndarray] = None
        self._output: Optional[np.ndarray] = None
        self._kernels: Dict[int, np.ndarray] = {}
        # Threshold bounds are rebuilt only when the HSV settings change.
        self._thresholdKey: Optional[Tuple[Tuple[float, ...], ...]] = None
        self._lower: Optional[np.ndarray] = None
        self._upper: Optional[np.ndarray] = None

    def _ensureScratch(self, img: Frame) -> None:
        shape = img.shape
        if self._scratchShape == shape and self._output is not None:
            return
        self._scratchShape = shape
        self._hsv = np.empty(shape, dtype=np.uint8)
        self._mask = np.empty(shape[:2], dtype=np.uint8)
        self._output = np.empty(shape, dtype=img.dtype)

    def _thresholds(self) -> Tuple[np.ndarray, np.ndarray]:
        """Return cached HSV bounds, rebuilding them only when settings change."""
        h = self.getSetting(self.settings.h)
        s = self.getSetting(self.settings.s)
        v = self.getSetting(self.settings.v)
        key = (tuple(h), tuple(s), tuple(v))

        if key != self._thresholdKey or self._lower is None or self._upper is None:
            self._thresholdKey = key
            self._lower = np.array(
                [min(h), min(s), min(v)],
                dtype=np.uint8,
            )
            self._upper = np.array(
                [max(h), max(s), max(v)],
                dtype=np.uint8,
            )

        return self._lower, self._upper

    def _createMask(self, hsv: np.ndarray) -> np.ndarray:
        """Apply HSV thresholding and morphological operations to generate a mask."""
        lower, upper = self._thresholds()

        assert self._mask is not None
        mask = cv2.inRange(hsv, lower, upper, dst=self._mask)
        k = int(self.getSetting(self.settings.morph_kernel))
        kernel = self._kernels.get(k)
        if kernel is None:
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
            self._kernels[k] = kernel
        cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, dst=mask)
        cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, dst=mask)
        return mask

    def _findDetections(self, mask: np.ndarray) -> List[ColorDetection]:
        """Find contours in the mask and convert them into ColorDetection objects."""
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = self.getSetting(self.settings.min_area)
        detections = []

        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < min_area:
                continue
            x, y, w, h = cv2.boundingRect(cnt)
            center = [x + w / 2, y + h / 2]
            detections.append(
                ColorDetection(bbox=[x, y, w, h], center=center, area=area)
            )

        return detections

    def _selectMainDetection(
        self, detections: List[ColorDetection], frame_shape
    ) -> Optional[ColorDetection]:
        """Select the main detection based on the chosen strategy."""
        if not detections:
            return None

        strategy = self.getSetting(self.settings.result_strategy)
        if strategy == "largest_area":
            return max(detections, key=lambda d: d.area)
        elif strategy == "closest_to_center":
            frame_center = (frame_shape[1] / 2, frame_shape[0] / 2)
            return min(
                detections,
                key=lambda d: (
                    (d.center[0] - frame_center[0]) ** 2
                    + (d.center[1] - frame_center[1]) ** 2
                ),
            )
        elif strategy == "first_detected":
            return detections[0]

        return None

    def processFrame(self, img: Frame, timestamp: float) -> Frame:
        """
        Processes a frame to detect objects and returns an annotated frame.

        Args:
            img: Input frame (BGR format)
            timestamp: Frame timestamp

        Returns:
            Annotated frame with bounding boxes.
        """
        self._ensureScratch(img)
        assert self._hsv is not None and self._output is not None
        cv2.cvtColor(img, cv2.COLOR_BGR2HSV, dst=self._hsv)
        mask = self._createMask(self._hsv)
        detections = self._findDetections(mask)
        main_detection = self._selectMainDetection(detections, img.shape)
        publish_all = self.getSetting(self.settings.publish_all_detections)

        # Publish results before deciding whether the frame needs annotation.
        result = ColorResult(
            timestamp=timestamp,
            detections=detections
            if publish_all
            else ([main_detection] if main_detection else []),
            main_detection=main_detection,
        )
        self.setResults(result)

        # Nothing to draw: return the captured frame directly instead of
        # copying a full-resolution image for an unchanged output.
        if not detections or (not publish_all and main_detection is None):
            return img

        # Draw detections into a reusable destination instead of allocating a
        # full frame copy per result.
        np.copyto(self._output, img)
        output = self._output
        if publish_all:
            for det in detections:
                color = (0, 255, 0) if det is main_detection else (0, 0, 255)
                x, y, w, h = det.bbox
                cv2.rectangle(
                    output, (int(x), int(y)), (int(x + w), int(y + h)), color, 2
                )
        else:
            assert main_detection is not None
            x, y, w, h = main_detection.bbox
            cv2.rectangle(output, (int(x), int(y)), (int(x + w), int(y + h)), (0, 255, 0), 2)

        return output

# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Example pipeline demonstrating conditional settings with ``disabledIf``.

``Setting.disabledIf(bounded=[...], check=...)`` declares which settings control
the availability of another setting. ``bounded`` lists the controlling settings
(as ``Setting`` objects or string keys), and ``check`` receives the current
``SettingsAPI`` and returns ``True`` when this setting should be disabled. The
check is re-evaluated whenever any setting changes; disabled settings are
omitted from the Synapse UI and reported in ``PipelineProto.disabled_settings``.

This pipeline draws a marker on the frame:

- ``mode`` selects ``Static`` (marker centered) or ``Sweep`` (marker moves
  horizontally across the frame).
- ``sweep_speed`` is only shown in ``Sweep`` mode.
- ``fast_sweep_warning`` depends on both ``mode`` and ``sweep_speed`` and is
  only shown when sweeping faster than 100 px/s.
- ``draw_center_crosshair`` is only shown in ``Static`` mode.

Try switching ``mode`` in the Synapse UI and watch the dependent settings
appear and disappear.
"""

from dataclasses import dataclass

import cv2
from synapse import Pipeline, PipelineSettings
from synapse.core.pipeline import PipelineResult
from synapse.core.settings_api import (
    BooleanConstraint,
    EnumeratedConstraint,
    EnumeratedOption,
    NumberConstraint,
    settingField,
)
from synapse.stypes import Frame

STATIC = 0
SWEEP = 1
FAST_SWEEP_THRESHOLD = 100


# ---------------- Settings ---------------- #
class BoundedSettingsExampleSettings(PipelineSettings):
    mode = settingField(
        EnumeratedConstraint(
            [
                EnumeratedOption("Static", STATIC),
                EnumeratedOption("Sweep", SWEEP),
            ]
        ),
        default=STATIC,
        description="Draw the marker at the center or sweep it across the frame",
        category="Bounded Settings",
    )
    sweep_speed = settingField(
        NumberConstraint(10, 200, 5),
        default=60,
        description="Horizontal sweep speed in pixels per second",
        category="Bounded Settings",
    ).disabledIf(
        bounded=[mode],
        check=lambda api: int(api.getValue("mode")) != SWEEP,
    )
    fast_sweep_warning = settingField(
        BooleanConstraint(),
        default=True,
        description="Draw a warning when sweeping faster than 100 px/s",
        category="Bounded Settings",
    ).disabledIf(
        bounded=[mode, sweep_speed],
        check=lambda api: (
            int(api.getValue("mode")) != SWEEP
            or int(api.getValue("sweep_speed")) <= FAST_SWEEP_THRESHOLD
        ),
    )
    draw_center_crosshair = settingField(
        BooleanConstraint(),
        default=False,
        description="Draw a crosshair at the center of the frame",
        category="Bounded Settings",
    ).disabledIf(
        bounded=[mode],
        check=lambda api: int(api.getValue("mode")) == SWEEP,
    )


# ---------------- Results ---------------- #
@dataclass
class BoundedSettingsExampleResult(PipelineResult):
    mode: int
    marker_x: float
    sweep_speed: float
    fast_sweep: bool


# ---------------- Pipeline ---------------- #
class BoundedSettingsExamplePipeline(
    Pipeline[BoundedSettingsExampleSettings, BoundedSettingsExampleResult]
):
    def __init__(self, settings: BoundedSettingsExampleSettings):
        super().__init__(settings)

    def processFrame(self, img, timestamp: float) -> Frame:
        height, width = img.shape[:2]
        mode = int(self.getSetting(self.settings.mode))
        sweeping = mode == SWEEP
        speed = float(self.getSetting(self.settings.sweep_speed)) if sweeping else 0.0

        if sweeping:
            # Triangle wave keeps the marker moving back and forth across the frame.
            span = max(1, width - 1)
            position = (timestamp * speed) % (2 * span)
            markerX = position if position <= span else 2 * span - position
        else:
            markerX = width / 2

        fastSweep = sweeping and speed > FAST_SWEEP_THRESHOLD
        self.setResults(BoundedSettingsExampleResult(mode, markerX, speed, fastSweep))

        cv2.circle(img, (int(markerX), height // 2), 16, (0, 200, 0), 3)

        if fastSweep and self.getSetting(self.settings.fast_sweep_warning):
            cv2.putText(
                img,
                "FAST SWEEP",
                (int(markerX) + 24, height // 2 + 6),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 100, 255),
                2,
                cv2.LINE_AA,
            )

        if not sweeping and self.getSetting(self.settings.draw_center_crosshair):
            center = (width // 2, height // 2)
            cv2.line(
                img,
                (center[0] - 24, center[1]),
                (center[0] + 24, center[1]),
                (255, 200, 0),
                2,
            )
            cv2.line(
                img,
                (center[0], center[1] - 24),
                (center[0], center[1] + 24),
                (255, 200, 0),
                2,
            )

        return img

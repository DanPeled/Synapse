# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unprivileged CPU temperature access on macOS through IOHID sensors.

``psutil.sensors_temperatures`` is unavailable on macOS and ``powermetrics``
requires root. macOS does expose temperature sensors through the HID event
system, though: Apple Silicon reports CPU die sensors as ``PMU tdie*`` and
Intel Macs use similarly named CPU/PECI sensors. Reading those events needs
only CoreFoundation and IOKit from the system frameworks, so it adds no
dependency, no compilation, and no privilege escalation.

Every CoreFoundation object is released in a bounded ``ExitStack``. If the
HID service is missing or a sensor returns an implausible value, the caller
gets ``0.0`` instead of an exception.
"""

from __future__ import annotations

import ctypes as C
import math
import plistlib
import sys
from contextlib import ExitStack
from typing import Any, Final, List

_VOID_P: Final = C.c_void_p
_UINT32: Final = C.c_uint32
_ULONG: Final = C.c_ulong
_INT64: Final = C.c_int64
_INT32: Final = C.c_int32

_KCFSTRINGENCODINGUTF8: Final[int] = 0x08000100
_EVENT_TYPE_TEMPERATURE: Final = 15
_TEMPERATURE_LEVEL_FIELD: Final = _EVENT_TYPE_TEMPERATURE << 16
_MAX_SENSOR_SERVICES: Final = 128
_MAX_TEMPERATURE_C: Final = 150.0
_NAME_BUFFER_BYTES: Final = 256

_CPU_SENSOR_MARKERS: Final[tuple[str, ...]] = ("tdie", "pacc", "eacc", "cpu")
_MATCHING_PLIST: Final[bytes] = plistlib.dumps(
    {"PrimaryUsagePage": 0xFF00, "PrimaryUsage": 5}
)


def _bind(
    library: C.CDLL,
    name: str,
    restype: Any,
    argtypes: List[Any],
) -> Any:
    function = getattr(library, name)
    function.restype = restype
    function.argtypes = argtypes
    return function


def _retain(
    stack: ExitStack,
    release: Any,
    reference: Any,
    description: str,
) -> Any:
    if not reference:
        raise OSError(f"macOS HID {description} is unavailable")
    stack.callback(release, reference)
    return reference


def _cfStringText(cf: C.CDLL, reference: Any) -> str:
    if cf.CFGetTypeID(reference) != cf.CFStringGetTypeID():
        return ""
    buffer = C.create_string_buffer(_NAME_BUFFER_BYTES)
    if not cf.CFStringGetCString(
        reference, buffer, len(buffer), _KCFSTRINGENCODINGUTF8
    ):
        return ""
    return buffer.value.decode("utf-8", errors="replace")


def readCpuTemperature() -> float:
    """Return the average CPU die temperature in Celsius, or ``0.0``.

    This function is safe to call on any platform; it returns ``0.0`` outside
    macOS. It performs a bounded number of in-process IOKit calls and never
    prompts for credentials.
    """
    if sys.platform != "darwin":
        return 0.0

    cf = C.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    io = C.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")

    _bind(cf, "CFRelease", None, [_VOID_P])
    _bind(cf, "CFGetTypeID", _ULONG, [_VOID_P])
    _bind(cf, "CFStringGetTypeID", _ULONG, [])
    _bind(cf, "CFStringGetCString", C.c_bool, [_VOID_P, C.c_char_p, C.c_long, _UINT32])
    _bind(cf, "CFStringCreateWithCString", _VOID_P, [_VOID_P, C.c_char_p, _UINT32])
    _bind(cf, "CFDataCreate", _VOID_P, [_VOID_P, C.c_char_p, C.c_long])
    _bind(
        cf,
        "CFPropertyListCreateWithData",
        _VOID_P,
        [_VOID_P, _VOID_P, _ULONG, _VOID_P, _VOID_P],
    )
    _bind(cf, "CFArrayGetCount", C.c_long, [_VOID_P])
    _bind(cf, "CFArrayGetValueAtIndex", _VOID_P, [_VOID_P, C.c_long])

    _bind(io, "IOHIDEventSystemClientCreate", _VOID_P, [_VOID_P])
    _bind(io, "IOHIDEventSystemClientSetMatching", None, [_VOID_P, _VOID_P])
    _bind(io, "IOHIDEventSystemClientCopyServices", _VOID_P, [_VOID_P])
    _bind(io, "IOHIDServiceClientCopyProperty", _VOID_P, [_VOID_P, _VOID_P])
    _bind(
        io,
        "IOHIDServiceClientCopyEvent",
        _VOID_P,
        [_VOID_P, _INT64, _INT32, _INT64],
    )
    _bind(io, "IOHIDEventGetFloatValue", C.c_double, [_VOID_P, _UINT32])

    values: List[float] = []
    try:
        with ExitStack() as stack:
            client = _retain(
                stack,
                cf.CFRelease,
                io.IOHIDEventSystemClientCreate(None),
                "event client",
            )
            matchingData = _retain(
                stack,
                cf.CFRelease,
                cf.CFDataCreate(None, _MATCHING_PLIST, len(_MATCHING_PLIST)),
                "matching data",
            )
            matching = _retain(
                stack,
                cf.CFRelease,
                cf.CFPropertyListCreateWithData(None, matchingData, 0, None, None),
                "matching dictionary",
            )
            io.IOHIDEventSystemClientSetMatching(client, matching)
            services = _retain(
                stack,
                cf.CFRelease,
                io.IOHIDEventSystemClientCopyServices(client),
                "sensor services",
            )
            productKey = _retain(
                stack,
                cf.CFRelease,
                cf.CFStringCreateWithCString(
                    None, b"Product", _KCFSTRINGENCODINGUTF8
                ),
                "Product key",
            )

            count = min(int(cf.CFArrayGetCount(services)), _MAX_SENSOR_SERVICES)
            for index in range(count):
                service = cf.CFArrayGetValueAtIndex(services, index)
                if not service:
                    continue

                product = io.IOHIDServiceClientCopyProperty(service, productKey)
                if not product:
                    continue
                try:
                    name = _cfStringText(cf, product).casefold()
                finally:
                    cf.CFRelease(product)

                if not any(marker in name for marker in _CPU_SENSOR_MARKERS):
                    continue

                event = io.IOHIDServiceClientCopyEvent(
                    service, _EVENT_TYPE_TEMPERATURE, 0, 0
                )
                if not event:
                    continue
                try:
                    temperature = io.IOHIDEventGetFloatValue(
                        event, _TEMPERATURE_LEVEL_FIELD
                    )
                finally:
                    cf.CFRelease(event)

                if (
                    math.isfinite(temperature)
                    and 0.0 < temperature < _MAX_TEMPERATURE_C
                ):
                    values.append(temperature)
    except Exception:
        # A best-effort sensor must never break metrics collection.
        return 0.0

    if not values:
        return 0.0
    return sum(values) / len(values)

# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later

import struct
from dataclasses import fields, is_dataclass
from functools import lru_cache
from typing import Any, Callable, cast

import msgpack
import wpimath as geometry


class PipelineResult: ...


# -------------------
# Geometry serializers
# -------------------


def serializeTranslation2d(obj: geometry.Translation2d):
    return [obj.X(), obj.Y()]


def serializeTranslation3d(obj: geometry.Translation3d):
    return [obj.X(), obj.Y(), obj.Z()]


def serializeRotation2d(obj: geometry.Rotation2d):
    return obj.degrees()


def serializeRotation3d(obj: geometry.Rotation3d):
    return [obj.x_degrees, obj.y_degrees, obj.z_degrees]


def serializePose2d(obj: geometry.Pose2d):
    t = obj.translation()
    r = obj.rotation()
    return [t.X(), t.Y(), r.degrees()]


def serializePose3d(obj: geometry.Pose3d):
    return [
        obj.X(),
        obj.Y(),
        obj.Z(),
        obj.rotation().x_degrees,
        obj.rotation().y_degrees,
        obj.rotation().z_degrees,
    ]


def serializeTransform2d(obj: geometry.Transform2d):
    t = obj.translation()
    r = obj.rotation()
    return [t.X(), t.Y(), r.degrees()]


def serializeTransform3d(obj: geometry.Transform3d):
    t = obj.translation()
    r = obj.rotation()
    return [t.X(), t.Y(), t.Z(), r.x_degrees, r.y_degrees, r.z_degrees]


def serializeTwist2d(obj: geometry.Twist2d):
    return [obj.dx, obj.dy, obj.dtheta]


def serializeTwist3d(obj: geometry.Twist3d):
    return [obj.dx, obj.dy, obj.dz, obj.rx, obj.ry, obj.rz]


def parsePipelineResult(result: Any, _cache: dict[int, Any] | None = None) -> Any:
    if _cache is None:
        _cache = {}

    oid = id(result)
    if oid in _cache:
        return _cache[oid]

    # --- Primitive types ---
    if isinstance(result, (int, float, str, bool, type(None))):
        return result

    # --- Containers (checked before geometry: they are the most common result
    # shape and would otherwise pay for every geometry isinstance check) ---
    if isinstance(result, (list, tuple, set)):
        out = [parsePipelineResult(v, _cache) for v in result]
    elif isinstance(result, dict):
        out = {
            parsePipelineResult(k, _cache): parsePipelineResult(v, _cache)
            for k, v in result.items()
        }

    # --- Geometry types ---
    elif isinstance(result, geometry.Translation2d):
        out = serializeTranslation2d(result)
    elif isinstance(result, geometry.Translation3d):
        out = serializeTranslation3d(result)
    elif isinstance(result, geometry.Rotation2d):
        out = serializeRotation2d(result)
    elif isinstance(result, geometry.Rotation3d):
        out = serializeRotation3d(result)
    elif isinstance(result, geometry.Pose2d):
        out = serializePose2d(result)
    elif isinstance(result, geometry.Pose3d):
        out = serializePose3d(result)
    elif isinstance(result, geometry.Transform2d):
        out = serializeTransform2d(result)
    elif isinstance(result, geometry.Transform3d):
        out = serializeTransform3d(result)
    elif isinstance(result, geometry.Twist2d):
        out = serializeTwist2d(result)
    elif isinstance(result, geometry.Twist3d):
        out = serializeTwist3d(result)

    # --- Dataclasses ---
    elif is_dataclass(result):
        out = {
            f.name: parsePipelineResult(getattr(result, f.name), _cache)
            for f in fields(result)
        }

    # --- Other objects (including pybind / properties) ---
    else:
        out = {}
        for attr_name in dir(result):
            if attr_name.startswith("_"):
                continue  # skip internal/private
            try:
                attr_val = getattr(result, attr_name)
                if callable(attr_val):
                    continue
                out[attr_name] = parsePipelineResult(attr_val, _cache)
            except Exception:
                continue
        if not out:  # fallback
            out = str(result)  # or raw object if you prefer

    _cache[oid] = out
    return out


# -------------------
# Fast msgpack encoding
# -------------------

# Resolving the same types repeatedly for every frame is expensive. Cache one
# small, shallow conversion callable per result type instead.
_GEOMETRY_SERIALIZERS: tuple[tuple[type, Callable[[Any], Any]], ...] = (
    (geometry.Translation2d, serializeTranslation2d),
    (geometry.Translation3d, serializeTranslation3d),
    (geometry.Rotation2d, serializeRotation2d),
    (geometry.Rotation3d, serializeRotation3d),
    (geometry.Pose2d, serializePose2d),
    (geometry.Pose3d, serializePose3d),
    (geometry.Transform2d, serializeTransform2d),
    (geometry.Transform3d, serializeTransform3d),
    (geometry.Twist2d, serializeTwist2d),
    (geometry.Twist3d, serializeTwist3d),
)


def _objectToMapping(obj: Any) -> Any:
    """Fallback used for non-dataclass result objects (including pybind types)."""
    out: dict[str, Any] = {}
    for attrName in dir(obj):
        if attrName.startswith("_"):
            continue
        try:
            attrVal = getattr(obj, attrName)
            if callable(attrVal):
                continue
            out[attrName] = attrVal
        except Exception:
            continue
    return out or str(obj)


@lru_cache(maxsize=512)
def _serializerForType(cls: type) -> Callable[[Any], Any]:
    for base, serializer in _GEOMETRY_SERIALIZERS:
        if issubclass(cls, base):
            return serializer

    if is_dataclass(cls):
        fieldNames = tuple(f.name for f in fields(cls))
        return lambda obj: {name: getattr(obj, name) for name in fieldNames}

    return _objectToMapping


def _toMsgpackable(obj: Any) -> Any:
    """Shallow conversion hook used by msgpack's C encoder.

    Returning a plain dict/list/value here lets msgpack walk nested fields in C
    instead of building an entire intermediate object tree in Python first.
    """
    # msgpack's C encoder handles primitives, bytes, tuples, lists, and dicts
    # directly, including subclasses. Sets are the only builtin container it
    # cannot pack, so everything else here is a result/geometry object.
    if isinstance(obj, (set, frozenset)):
        return list(obj)

    return _serializerForType(type(obj))(obj)


def serializePipelineResult(result: PipelineResult) -> bytes:
    """Serialize a pipeline result to msgpack without building a parse tree.

    The wire format is identical to ``msgpack.packb(parsePipelineResult(...))``:
    dataclasses become maps keyed by field name, geometry becomes arrays, and
    dynamic result objects keep their public attributes. Builtin containers are
    encoded directly by msgpack, so only result objects are converted in Python.
    Raw ``bytes`` fields are now sent as msgpack binary instead of being
    stringified; no shipped result type uses them, and both Python and Java
    clients decode binary values natively. All existing NetworkTables and
    WebSocket consumers are unaffected.
    """
    return cast(bytes, msgpack.packb(result, default=_toMsgpackable, use_bin_type=True))


# -------------------
# Empty result envelopes
# -------------------

# Most frames publish no detections. Encoding the same three-key map with
# msgpack every frame allocates the envelope dict and a fresh packed buffer.
# Keep an immutable template per integer width instead; each call copies it and
# writes only the two changing fields. The cache is bounded (five widths) and
# holds no caller data, so concurrent camera workers cannot corrupt one
# another's results.
_SEQUENCE_KEY = cast(bytes, msgpack.packb("sequence", use_bin_type=True))
_TIMESTAMP_KEY = cast(bytes, msgpack.packb("timestamp", use_bin_type=True))
_DATA_KEY = cast(bytes, msgpack.packb("data", use_bin_type=True))
_SEQUENCE_MARKERS: dict[int, int] = {2: 0xCC, 3: 0xCD, 5: 0xCE, 9: 0xCF}
_SEQUENCE_FORMATS: dict[int, str] = {2: ">B", 3: ">H", 5: ">I", 9: ">Q"}
_MAX_UINT64 = (1 << 64) - 1


def _sequenceWidth(sequence: int) -> int:
    if sequence <= 0x7F:
        return 1
    if sequence <= 0xFF:
        return 2
    if sequence <= 0xFFFF:
        return 3
    if sequence <= 0xFFFFFFFF:
        return 5
    return 9


@lru_cache(maxsize=8)
def _emptyEnvelopeTemplate(width: int) -> tuple[bytes, int, int]:
    """Return ``(template, sequenceOffset, timestampOffset)`` for a width."""
    marker = _SEQUENCE_MARKERS.get(width)
    sequenceValue = bytes((marker,)) + bytes(width - 1) if marker else b"\x7f"
    template = (
        b"\x83"  # fixmap with three entries
        + _SEQUENCE_KEY
        + sequenceValue
        + _TIMESTAMP_KEY
        + b"\xcb"  # float64
        + struct.pack(">d", 0.0)
        + _DATA_KEY
        + b"\xc0"  # nil
    )
    sequenceOffset = 1 + len(_SEQUENCE_KEY)
    timestampOffset = (
        sequenceOffset + width + len(_TIMESTAMP_KEY) + 1  # float64 marker
    )
    return template, sequenceOffset, timestampOffset


def serializeEmptyResultEnvelope(sequence: int, timestamp: float) -> bytes:
    """Serialize a no-detection envelope without building a dict or parse tree.

    The result is byte-for-byte identical to::

        serializePipelineResult({"sequence": sequence, "timestamp": timestamp, "data": None})

    The cached template is immutable. Every call patches a private copy, so no
    mutable buffer is shared between frames or concurrent cameras. Unusual
    sequence values (negative or wider than uint64) fall back to the general
    serializer to keep its exact semantics.
    """
    if sequence < 0 or sequence > _MAX_UINT64:
        return serializePipelineResult(
            cast(
                PipelineResult,
                {"sequence": sequence, "timestamp": timestamp, "data": None},
            )
        )

    width = _sequenceWidth(sequence)
    template, sequenceOffset, timestampOffset = _emptyEnvelopeTemplate(width)
    payload = bytearray(template)
    if width == 1:
        payload[sequenceOffset] = sequence
    else:
        # Write into the private copy directly; no intermediate int/float
        # bytes objects are allocated per frame.
        struct.pack_into(
            _SEQUENCE_FORMATS[width], payload, sequenceOffset + 1, sequence
        )
    struct.pack_into(">d", payload, timestampOffset, float(timestamp))
    return bytes(payload)

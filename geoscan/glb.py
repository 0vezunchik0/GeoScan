from __future__ import annotations

import json
import math
import struct
from bisect import bisect_right
from pathlib import Path


def _align(data: bytes, fill: bytes = b"\0") -> bytes:
    return data + fill * ((4 - len(data) % 4) % 4)


def ecef(lon: float, lat: float, height: float) -> tuple[float, float, float]:
    a = 6378137.0
    e2 = 6.6943799901413165e-3
    lon_r, lat_r = math.radians(lon), math.radians(lat)
    sin_lat, cos_lat = math.sin(lat_r), math.cos(lat_r)
    radius = a / math.sqrt(1 - e2 * sin_lat * sin_lat)
    return (
        (radius + height) * cos_lat * math.cos(lon_r),
        (radius + height) * cos_lat * math.sin(lon_r),
        (radius * (1 - e2) + height) * sin_lat,
    )


def write_glb(path: Path, bounds: list[float], heights: list[list[float]], min_height: float, max_height: float) -> list[float]:
    west, south, east, north = bounds
    rows, cols = len(heights), len(heights[0])
    center = ecef((west + east) / 2, (south + north) / 2, 0)
    ordered = sorted(value for row in heights for value in row)
    rank_denominator = max(1, len(ordered) - 1)
    positions: list[tuple[float, float, float]] = []
    colors: list[tuple[float, float, float]] = []
    for row in range(rows):
        lat = north + (south - north) * row / max(1, rows - 1)
        for col in range(cols):
            lon = west + (east - west) * col / max(1, cols - 1)
            normalized = max(0.0, min(1.0, heights[row][col]))
            height = min_height + (max_height - min_height) * normalized
            xyz = ecef(lon, lat, height)
            local = (xyz[0] - center[0], xyz[1] - center[1], xyz[2] - center[2])
            # glTF uses Y-up while the 3D Tiles world frame is Z-up.
            positions.append((local[0], local[2], -local[1]))
            color_value = bisect_right(ordered, normalized) / rank_denominator
            colors.append((0.08 + 0.82 * color_value, 0.2 + 0.65 * (1 - abs(color_value - 0.5) * 2), 0.9 - 0.75 * color_value))

    indices: list[int] = []
    for row in range(rows - 1):
        for col in range(cols - 1):
            a = row * cols + col
            b, c, d = a + cols, a + 1, a + cols + 1
            indices.extend((a, b, c, c, b, d))

    binary = bytearray()
    views: list[dict] = []
    accessors: list[dict] = []

    def add_accessor(raw: bytes, component_type: int, kind: str, target: int, count: int, minimum=None, maximum=None) -> int:
        offset = len(binary)
        binary.extend(_align(raw))
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(raw), "target": target})
        accessor = {"bufferView": len(views) - 1, "componentType": component_type, "count": count, "type": kind}
        if minimum is not None:
            accessor["min"], accessor["max"] = minimum, maximum
        accessors.append(accessor)
        return len(accessors) - 1

    pos_raw = b"".join(struct.pack("<3f", *value) for value in positions)
    color_raw = b"".join(struct.pack("<3f", *value) for value in colors)
    index_type = 5123 if len(positions) <= 65535 else 5125
    index_raw = b"".join(struct.pack("<H" if index_type == 5123 else "<I", value) for value in indices)
    pos_accessor = add_accessor(pos_raw, 5126, "VEC3", 34962, len(positions), [min(v[i] for v in positions) for i in range(3)], [max(v[i] for v in positions) for i in range(3)])
    color_accessor = add_accessor(color_raw, 5126, "VEC3", 34962, len(colors))
    index_accessor = add_accessor(index_raw, index_type, "SCALAR", 34963, len(indices))

    gltf = {
        "asset": {"version": "2.0", "generator": "GeoScan"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": pos_accessor, "COLOR_0": color_accessor}, "indices": index_accessor, "material": 0}]}],
        "materials": [{"doubleSided": True, "extensions": {"KHR_materials_unlit": {}}, "pbrMetallicRoughness": {"metallicFactor": 0, "roughnessFactor": 1, "baseColorFactor": [1, 1, 1, 1]}}],
        "extensionsUsed": ["KHR_materials_unlit"],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": views,
        "accessors": accessors,
    }
    encoded = _align(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" ")
    body = struct.pack("<4sII", b"glTF", 2, 28 + len(encoded) + len(binary))
    body += struct.pack("<I4s", len(encoded), b"JSON") + encoded
    body += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return list(center)


def write_tileset(path: Path, bounds: list[float], origin: list[float], low_uri: str, high_uri: str, radius: float = 1000.0) -> None:
    tileset = {
        "asset": {"version": "1.1", "generator": "GeoScan"},
        "geometricError": radius,
        "root": {
            "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *origin, 1],
            "boundingVolume": {"sphere": [0, 0, 0, radius]},
            "geometricError": radius,
            "refine": "REPLACE",
            "content": {"uri": low_uri},
            "children": [{
                "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                "boundingVolume": {"sphere": [0, 0, 0, radius]},
                "geometricError": 0,
                "content": {"uri": high_uri},
            }],
        },
    }
    path.write_text(json.dumps(tileset, ensure_ascii=False, indent=2), encoding="utf-8")

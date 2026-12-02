from __future__ import annotations

import math
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


TYPE_INFO: dict[int, tuple[int, str]] = {
    1: (1, "B"),  # BYTE
    2: (1, "s"),  # ASCII
    3: (2, "H"),  # SHORT
    4: (4, "I"),  # LONG
    5: (8, "r"),  # RATIONAL
    6: (1, "b"),  # SBYTE
    7: (1, "B"),  # UNDEFINED
    8: (2, "h"),  # SSHORT
    9: (4, "i"),  # SLONG
    10: (8, "r"),  # SRATIONAL
    11: (4, "f"),  # FLOAT
    12: (8, "d"),  # DOUBLE
    16: (8, "Q"),  # LONG8
    17: (8, "q"),  # SLONG8
    18: (8, "q"),  # IFD8
}

TAG_NAMES = {
    254: "new_subfile_type",
    255: "subfile_type",
    256: "width",
    257: "height",
    258: "bits_per_sample",
    259: "compression",
    262: "photometric",
    266: "fill_order",
    270: "description",
    271: "make",
    272: "model",
    273: "strip_offsets",
    277: "samples",
    278: "rows_per_strip",
    279: "strip_byte_counts",
    282: "x_resolution",
    283: "y_resolution",
    284: "planar_config",
    296: "resolution_unit",
    305: "software",
    306: "datetime",
    317: "predictor",
    320: "color_map",
    322: "tile_width",
    323: "tile_height",
    324: "tile_offsets",
    325: "tile_byte_counts",
    330: "sub_ifds",
    338: "extra_samples",
    339: "sample_format",
    340: "s_min_sample_value",
    341: "s_max_sample_value",
    33550: "pixel_scale",
    33922: "tiepoint",
    34264: "transformation",
    34735: "geo_keys",
    34736: "geo_doubles",
    34737: "geo_ascii",
    42112: "gdal_metadata",
    42113: "nodata",
}

GEOTIFF_RASTER_TYPE = 1025
GEOTIFF_PIXEL_IS_POINT = 2


@dataclass
class RasterProfile:
    id: str
    name: str
    source: str
    width: int
    height: int
    bands: int
    bits_per_sample: list[int]
    sample_format: list[int]
    compression: int
    tiled: bool
    tile_size: list[int] | None
    crs: str | None
    crs_name: str | None
    bounds_native: list[float] | None
    bounds: list[float] | None
    pixel_size: list[float] | None
    nodata: float | None
    extra_samples: list[int]
    kind: str
    status: str
    message: str | None
    valid_percent: float | None
    statistics: dict[str, float] | None
    has_overviews: bool
    overview_count: int = 0
    preview_url: str | None = None
    tileset_url: str | None = None

    def public(self) -> dict[str, Any]:
        return asdict(self)


def _read_value(f, endian: str, typ: int, count: int, value_offset: int, inline: int):
    unit, fmt = TYPE_INFO.get(typ, (1, "B"))
    size = unit * count
    if size <= inline:
        raw = struct.pack(endian + ("Q" if inline == 8 else "I"), value_offset)[:size]
    else:
        current = f.tell()
        f.seek(value_offset)
        raw = f.read(size)
        f.seek(current)
    try:
        if typ == 2:
            return raw.rstrip(b"\0").decode("utf-8", "replace")
        if typ in (5, 10):
            pair_endian = "II" if typ == 5 else "ii"
            values = tuple(struct.unpack(endian + pair_endian, raw[i : i + 8]) for i in range(0, len(raw), 8))
        else:
            values = struct.unpack(endian + fmt * count, raw)
        return values[0] if len(values) == 1 else values
    except (struct.error, UnicodeDecodeError):
        return None


def _read_header(f) -> tuple[str, bool, int]:
    header = f.read(16)
    if len(header) < 8 or header[:2] not in (b"II", b"MM"):
        raise ValueError("Файл не является TIFF")
    endian = "<" if header[:2] == b"II" else ">"
    magic = struct.unpack(endian + "H", header[2:4])[0]
    if magic == 42:
        f.seek(4)
        return endian, False, struct.unpack(endian + "I", f.read(4))[0]
    if magic == 43:
        f.seek(8)
        return endian, True, struct.unpack(endian + "Q", f.read(8))[0]
    raise ValueError(f"Неизвестный TIFF magic {magic}")


def _read_ifd_at(f, offset: int, endian: str, big: bool) -> tuple[dict[str, Any], int]:
    entry_size, inline = (20, 8) if big else (12, 4)
    f.seek(offset)
    count_raw = f.read(8 if big else 2)
    if len(count_raw) != (8 if big else 2):
        raise ValueError("Повреждён TIFF: не удалось прочитать IFD")
    count = struct.unpack(endian + ("Q" if big else "H"), count_raw)[0]
    result: dict[str, Any] = {}
    for _ in range(count):
        raw = f.read(entry_size)
        if len(raw) != entry_size:
            break
        if big:
            tag, typ, amount, value_offset = struct.unpack(endian + "HHQQ", raw)
        else:
            tag, typ, amount, value_offset = struct.unpack(endian + "HHII", raw)
        name = TAG_NAMES.get(tag)
        if name:
            result[name] = _read_value(f, endian, typ, amount, value_offset, inline)
    next_raw = f.read(8 if big else 4)
    next_offset = struct.unpack(endian + ("Q" if big else "I"), next_raw)[0] if len(next_raw) == (8 if big else 4) else 0
    return result, next_offset


def read_ifds(path: Path) -> list[dict[str, Any]]:
    """Read the main IFD chain plus SubIFDs (overview levels)."""
    with path.open("rb") as f:
        endian, big, offset = _read_header(f)
        ifds: list[dict[str, Any]] = []
        seen: set[int] = set()
        pending = [offset] if offset else []
        while pending:
            current = pending.pop(0)
            if not current or current in seen:
                continue
            seen.add(current)
            tags, next_offset = _read_ifd_at(f, current, endian, big)
            ifds.append(tags)
            if next_offset:
                pending.append(next_offset)
            sub = tags.get("sub_ifds")
            for value in sub if isinstance(sub, tuple) else ([sub] if isinstance(sub, int) else []):
                if isinstance(value, int) and value and value not in seen:
                    pending.append(value)
        if not ifds:
            raise ValueError("В TIFF не найдено ни одного IFD")
        return ifds


def _read_ifd(path: Path) -> dict[str, Any]:
    return read_ifds(path)[0]


def _geo_key_values(tags: dict[str, Any]) -> dict[int, Any]:
    raw = tags.get("geo_keys")
    if not isinstance(raw, tuple) or len(raw) < 4:
        return {}
    doubles = tags.get("geo_doubles")
    if not isinstance(doubles, tuple):
        doubles = (doubles,) if doubles is not None else ()
    ascii_values = tags.get("geo_ascii") or ""
    if not isinstance(ascii_values, str):
        ascii_values = str(ascii_values)
    result: dict[int, Any] = {}
    for index in range(4, len(raw), 4):
        if index + 3 >= len(raw):
            break
        key, location, count, value = raw[index : index + 4]
        if location == 0:
            result[key] = value
        elif location == 34736 and isinstance(doubles, tuple):
            values = doubles[value : value + count]
            result[key] = values[0] if count == 1 and values else values
        elif location == 34737:
            result[key] = ascii_values[value : value + count].rstrip("|")
    return result


def _read_statistics(path: Path) -> tuple[dict[str, float] | None, float | None]:
    aux = Path(str(path) + ".aux.xml")
    if not aux.is_file():
        return None, None
    try:
        root = ET.parse(aux).getroot()
    except (OSError, ET.ParseError):
        return None, None
    band = root.find("PAMRasterBand")
    if band is None:
        return None, None
    values: dict[str, float] = {}
    metadata = band.find("Metadata")
    if metadata is not None:
        for item in metadata.findall("MDI"):
            key = item.attrib.get("key", "")
            if key.startswith("STATISTICS_"):
                try:
                    values[key.removeprefix("STATISTICS_").lower()] = float(item.text or "nan")
                except ValueError:
                    pass
    return values or None, values.get("valid_percent")


def _numeric(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _corners(tags: dict[str, Any], width: int, height: int) -> list[tuple[float, float]] | None:
    scale = tags.get("pixel_scale")
    tie = tags.get("tiepoint")
    if isinstance(scale, tuple) and len(scale) >= 2 and isinstance(tie, tuple) and len(tie) >= 6:
        sx, sy = float(scale[0]), float(scale[1])
        # A tiepoint maps a raster position (tie[0], tie[1]) to a model
        # position (tie[3], tie[4]). Most GeoTIFFs use (0, 0), but honoring
        # the raster offset keeps shifted rasters correct.
        origin_x = float(tie[3]) - float(tie[0]) * sx
        origin_y = float(tie[4]) + float(tie[1]) * sy
        return [
            (origin_x, origin_y),
            (origin_x + width * sx, origin_y),
            (origin_x + width * sx, origin_y - height * sy),
            (origin_x, origin_y - height * sy),
        ]
    matrix = tags.get("transformation")
    if isinstance(matrix, tuple) and len(matrix) >= 16:
        def transform(x: float, y: float) -> tuple[float, float]:
            return (
                matrix[0] * x + matrix[1] * y + matrix[3],
                matrix[4] * x + matrix[5] * y + matrix[7],
            )

        return [transform(0, 0), transform(width, 0), transform(width, height), transform(0, height)]
    return None


def _meridian_arc(latitude: float, a: float, e2: float) -> float:
    return a * (
        (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256) * latitude
        - (3 * e2 / 8 + 3 * e2**2 / 32 + 45 * e2**3 / 1024) * math.sin(2 * latitude)
        + (15 * e2**2 / 256 + 45 * e2**3 / 1024) * math.sin(4 * latitude)
        - (35 * e2**3 / 3072) * math.sin(6 * latitude)
    )


def _transverse_mercator_inverse(
    easting: float,
    northing: float,
    *,
    a: float = 6378137.0,
    inv_f: float = 298.257223563,
    lon0_deg: float = 0.0,
    lat0_deg: float = 0.0,
    k0: float = 0.9996,
    false_easting: float = 500000.0,
    false_northing: float = 0.0,
) -> tuple[float, float]:
    """Inverse Transverse Mercator (WGS84, UTM, MGI Balkans, custom GeoKeys)."""
    f = 1.0 / inv_f
    e2 = 2.0 * f - f * f
    ep2 = e2 / (1.0 - e2)
    lon0 = math.radians(lon0_deg)
    lat0 = math.radians(lat0_deg)
    m0 = _meridian_arc(lat0, a, e2)
    m = m0 + (northing - false_northing) / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
        + (1097 * e1**4 / 512) * math.sin(8 * mu)
    )
    sin_phi1, cos_phi1 = math.sin(phi1), math.cos(phi1)
    if abs(cos_phi1) < 1e-12:
        return math.degrees(lon0), math.degrees(phi1)
    tan_phi1 = math.tan(phi1)
    c1 = ep2 * cos_phi1**2
    t1 = tan_phi1**2
    n1 = a / math.sqrt(1 - e2 * sin_phi1**2)
    r1 = a * (1 - e2) / (1 - e2 * sin_phi1**2) ** 1.5
    d = (easting - false_easting) / (n1 * k0)
    latitude = phi1 - (n1 * tan_phi1 / r1) * (
        d**2 / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ep2 - 3 * c1**2) * d**6 / 720
    )
    longitude = lon0 + (
        d
        - (1 + 2 * t1 + c1) * d**3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ep2 + 24 * t1**2) * d**5 / 120
    ) / cos_phi1
    return math.degrees(longitude), math.degrees(latitude)


def _utm_inverse(easting: float, northing: float, zone: int, northern: bool = True) -> tuple[float, float]:
    return _transverse_mercator_inverse(
        easting,
        northing,
        lon0_deg=zone * 6 - 183,
        false_easting=500000.0,
        false_northing=0.0 if northern else 10_000_000.0,
    )


def _custom_tm(keys: dict[int, Any]) -> dict[str, float] | None:
    """Return Transverse Mercator parameters stored in GeoKeys, if valid."""
    if keys.get(3075) not in (None, 1):  # 1 = CT_TransverseMercator
        return None
    lon0 = _numeric(keys.get(3080))
    lat0 = _numeric(keys.get(3081))
    false_easting = _numeric(keys.get(3082))
    false_northing = _numeric(keys.get(3083))
    if None in {lon0, lat0, false_easting, false_northing}:
        return None
    a = _numeric(keys.get(2057)) or 6378137.0
    inv_f = _numeric(keys.get(2059)) or 298.257223563
    k0 = _numeric(keys.get(3092)) or 0.9996
    if not (-180 <= lon0 <= 180 and -90 <= lat0 <= 90) or inv_f <= 0 or k0 <= 0:
        return None
    return {
        "a": a,
        "inv_f": inv_f,
        "lon0_deg": lon0,
        "lat0_deg": lat0,
        "k0": k0,
        "false_easting": false_easting,
        "false_northing": false_northing,
    }


def _to_wgs84(
    corners: list[tuple[float, float]],
    crs: str | None,
    crs_name: str | None,
    keys: dict[int, Any] | None = None,
) -> list[tuple[float, float]] | None:
    if crs == "EPSG:4326":
        return corners

    keys = keys or {}
    custom = _custom_tm(keys)
    if custom is not None:
        return [_transverse_mercator_inverse(x, y, **custom) for x, y in corners]

    if crs and crs.startswith("EPSG:326"):
        try:
            code = int(crs[5:])
        except ValueError:
            code = 0
        if 32601 <= code <= 32660:
            return [_utm_inverse(x, y, code - 32600, True) for x, y in corners]

    if crs and crs.startswith("EPSG:327"):
        try:
            code = int(crs[5:])
        except ValueError:
            code = 0
        if 32701 <= code <= 32760:
            return [_utm_inverse(x, y, code - 32700, False) for x, y in corners]

    if crs == "EPSG:31276" or (crs_name and "Balkans" in crs_name):
        return [
            _transverse_mercator_inverse(
                x,
                y,
                a=6377397.155,
                inv_f=299.152813,
                lon0_deg=18.0,
                lat0_deg=0.0,
                k0=0.9999,
                false_easting=6500000.0,
                false_northing=0.0,
            )
            for x, y in corners
        ]

    if crs and crs.startswith("EPSG:3857"):
        radius = 6378137.0
        return [(math.degrees(x / radius), math.degrees(2 * math.atan(math.exp(y / radius)) - math.pi / 2)) for x, y in corners]

    return None


def _kind(name: str, tags: dict[str, Any]) -> str:
    lower = name.lower()
    bands = int(tags.get("samples") or 1)
    bits = tags.get("bits_per_sample")
    bits_list = list(bits) if isinstance(bits, tuple) else [int(bits or 0)]
    photometric = int(tags.get("photometric") or 0)
    if bands == 1 and max(bits_list, default=0) >= 16:
        return "elevation"
    if "thermal" in lower or (bands == 2 and max(bits_list, default=0) >= 16):
        return "thermal"
    if bands >= 5 or "rededge" in lower or "sequoia" in lower:
        return "multispectral"
    if bands >= 3 or photometric == 2:
        return "imagery"
    return "scalar"


def _as_int_list(value: Any) -> list[int]:
    if isinstance(value, tuple):
        return [int(item) for item in value]
    if isinstance(value, list):
        return [int(item) for item in value]
    if value is None:
        return []
    return [int(value)]


def _overview_count(ifds: list[dict[str, Any]], width: int, height: int) -> int:
    count = 0
    for tags in ifds[1:]:
        try:
            ow, oh = int(tags.get("width") or 0), int(tags.get("height") or 0)
        except (TypeError, ValueError):
            continue
        if 0 < ow < width or 0 < oh < height:
            count += 1
    return count


def inspect_raster(path: Path, dataset_id: str | None = None) -> RasterProfile:
    ifds = read_ifds(path)
    tags = ifds[0]
    width, height = int(tags.get("width") or 0), int(tags.get("height") or 0)
    if width < 2 or height < 2:
        raise ValueError("Растр должен быть минимум 2×2 пикселя")
    keys = _geo_key_values(tags)
    projected = keys.get(3072)
    geographic = keys.get(2048)
    crs = f"EPSG:{int(projected or geographic)}" if (projected or geographic) else None
    crs_name = keys.get(3073) or keys.get(2049) or tags.get("geo_ascii")
    native_corners = _corners(tags, width, height)
    bounds = _to_wgs84(native_corners, crs, crs_name, keys) if native_corners else None
    statistics, valid_percent = _read_statistics(path)
    bits_list = _as_int_list(tags.get("bits_per_sample")) or [0]
    sample_list = _as_int_list(tags.get("sample_format")) or [1]
    extra_list = _as_int_list(tags.get("extra_samples"))
    kind = _kind(path.name, tags)
    overview_count = _overview_count(ifds, width, height)
    status, message = "ready", None
    if crs is None:
        status, message = "needs_review", "Не удалось определить CRS"
    elif native_corners and bounds is None:
        status, message = "needs_review", "CRS определена, но её преобразование в WGS84 пока не поддерживается"
    if kind == "elevation" and valid_percent is not None and valid_percent <= 0:
        status, message = "invalid", "В auxiliary-метаданных указано 0% валидных значений"
    if crs is None and tags.get("transformation") is not None:
        message = "Есть affine transformation, но CRS не удалось сопоставить с WGS84"
    if dataset_id is None:
        dataset_id = re.sub(r"[^a-z0-9]+", "-", path.stem.lower()).strip("-") or "dataset"
    tile_width, tile_height = tags.get("tile_width"), tags.get("tile_height")
    nodata_value = _numeric(tags.get("nodata")) if tags.get("nodata") not in (None, "") else None
    pixel_scale = tags.get("pixel_scale")
    return RasterProfile(
        id=dataset_id,
        name=path.stem,
        source=str(path),
        width=width,
        height=height,
        bands=int(tags.get("samples") or 1),
        bits_per_sample=bits_list,
        sample_format=sample_list,
        compression=int(tags.get("compression") or 1),
        tiled=tags.get("tile_width") is not None,
        tile_size=[int(tile_width), int(tile_height)] if tile_width and tile_height else None,
        crs=crs,
        crs_name=str(crs_name) if crs_name else None,
        bounds_native=[v for point in native_corners or [] for v in point] if native_corners else None,
        bounds=[min(p[0] for p in bounds), min(p[1] for p in bounds), max(p[0] for p in bounds), max(p[1] for p in bounds)] if bounds else None,
        pixel_size=[float(pixel_scale[0]), float(pixel_scale[1])] if isinstance(pixel_scale, tuple) and len(pixel_scale) >= 2 else None,
        nodata=nodata_value,
        extra_samples=extra_list,
        kind=kind,
        status=status,
        message=message,
        valid_percent=valid_percent,
        statistics=statistics,
        has_overviews=overview_count > 0,
        overview_count=overview_count,
    )

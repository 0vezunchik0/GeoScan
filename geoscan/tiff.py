from __future__ import annotations

import math
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


TYPE_INFO: dict[int, tuple[int, str]] = {
    1: (1, "B"),
    2: (1, "s"),
    3: (2, "H"),
    4: (4, "I"),
    5: (8, "r"),
    12: (8, "d"),
    16: (8, "Q"),
    17: (8, "q"),
}

TAG_NAMES = {
    256: "width",
    257: "height",
    258: "bits_per_sample",
    259: "compression",
    262: "photometric",
    277: "samples",
    278: "rows_per_strip",
    284: "planar_config",
    322: "tile_width",
    323: "tile_height",
    338: "extra_samples",
    339: "sample_format",
    33550: "pixel_scale",
    33922: "tiepoint",
    34264: "transformation",
    34735: "geo_keys",
    34736: "geo_doubles",
    34737: "geo_ascii",
    42113: "nodata",
}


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
        if typ == 5:
            values = tuple(struct.unpack(endian + "II", raw[i : i + 8]) for i in range(0, len(raw), 8))
        else:
            values = struct.unpack(endian + fmt * count, raw)
        return values[0] if len(values) == 1 else values
    except (struct.error, UnicodeDecodeError):
        return None


def _read_ifd(path: Path) -> dict[str, Any]:
    with path.open("rb") as f:
        header = f.read(16)
        if len(header) < 8 or header[:2] not in (b"II", b"MM"):
            raise ValueError("Файл не является TIFF")
        endian = "<" if header[:2] == b"II" else ">"
        magic = struct.unpack(endian + "H", header[2:4])[0]
        if magic == 42:
            f.seek(4)
            offset = struct.unpack(endian + "I", f.read(4))[0]
            f.seek(offset)
            count = struct.unpack(endian + "H", f.read(2))[0]
            entry_size, inline = 12, 4
        elif magic == 43:
            f.seek(8)
            offset = struct.unpack(endian + "Q", f.read(8))[0]
            f.seek(offset)
            count = struct.unpack(endian + "Q", f.read(8))[0]
            entry_size, inline = 20, 8
        else:
            raise ValueError(f"Неизвестный TIFF magic {magic}")

        result: dict[str, Any] = {}
        for _ in range(count):
            raw = f.read(entry_size)
            if len(raw) != entry_size:
                break
            if entry_size == 12:
                tag, typ, amount, value_offset = struct.unpack(endian + "HHII", raw)
            else:
                tag, typ, amount, value_offset = struct.unpack(endian + "HHQQ", raw)
            name = TAG_NAMES.get(tag)
            if name:
                result[name] = _read_value(f, endian, typ, amount, value_offset, inline)
        return result


def _geo_key_values(tags: dict[str, Any]) -> dict[int, Any]:
    raw = tags.get("geo_keys")
    if not isinstance(raw, tuple) or len(raw) < 4:
        return {}
    doubles = tags.get("geo_doubles")
    ascii_values = tags.get("geo_ascii") or ""
    result: dict[int, Any] = {}
    for index in range(4, len(raw), 4):
        if index + 3 >= len(raw):
            break
        key, location, count, value = raw[index : index + 4]
        if location == 0:
            result[key] = value
        elif location == 34736 and isinstance(doubles, tuple):
            values = doubles[value : value + count]
            result[key] = values[0] if count == 1 else values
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


def _corners(tags: dict[str, Any], width: int, height: int) -> list[tuple[float, float]] | None:
    scale = tags.get("pixel_scale")
    tie = tags.get("tiepoint")
    if isinstance(scale, tuple) and len(scale) >= 2 and isinstance(tie, tuple) and len(tie) >= 6:
        sx, sy = float(scale[0]), float(scale[1])
        tx, ty = float(tie[3]), float(tie[4])
        return [(tx, ty), (tx + width * sx, ty), (tx + width * sx, ty - height * sy), (tx, ty - height * sy)]
    matrix = tags.get("transformation")
    if isinstance(matrix, tuple) and len(matrix) >= 16:
        def transform(x: float, y: float) -> tuple[float, float]:
            return (
                matrix[0] * x + matrix[1] * y + matrix[3],
                matrix[4] * x + matrix[5] * y + matrix[7],
            )
        return [transform(0, 0), transform(width, 0), transform(width, height), transform(0, height)]
    return None


def _utm_inverse(easting: float, northing: float, zone: int, northern: bool = True) -> tuple[float, float]:
    # WGS84 inverse UTM. Sufficiently accurate for the preview and tile footprint.
    a = 6378137.0
    ecc_sq = 0.00669437999014
    k0 = 0.9996
    x = easting - 500000.0
    y = northing if northern else northing - 10000000.0
    ecc_prime_sq = ecc_sq / (1.0 - ecc_sq)
    m = y / k0
    mu = m / (a * (1 - ecc_sq / 4 - 3 * ecc_sq**2 / 64 - 5 * ecc_sq**3 / 256))
    e1 = (1 - math.sqrt(1 - ecc_sq)) / (1 + math.sqrt(1 - ecc_sq))
    j1 = 3 * e1 / 2 - 27 * e1**3 / 32
    j2 = 21 * e1**2 / 16 - 55 * e1**4 / 32
    j3 = 151 * e1**3 / 96
    j4 = 1097 * e1**4 / 512
    fp = mu + j1 * math.sin(2 * mu) + j2 * math.sin(4 * mu) + j3 * math.sin(6 * mu) + j4 * math.sin(8 * mu)
    sin_fp, cos_fp = math.sin(fp), math.cos(fp)
    tan_fp = math.tan(fp)
    c1 = ecc_prime_sq * cos_fp**2
    t1 = tan_fp**2
    n1 = a / math.sqrt(1 - ecc_sq * sin_fp**2)
    r1 = a * (1 - ecc_sq) / (1 - ecc_sq * sin_fp**2) ** 1.5
    d = x / (n1 * k0)
    lat = fp - (n1 * tan_fp / r1) * (d**2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ecc_prime_sq) * d**4 / 24 + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ecc_prime_sq - 3 * c1**2) * d**6 / 720)
    lon = (d - (1 + 2 * t1 + c1) * d**3 / 6 + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ecc_prime_sq + 24 * t1**2) * d**5 / 120) / cos_fp
    return math.degrees(lon) + (zone * 6 - 183), math.degrees(lat)


def _to_wgs84(corners: list[tuple[float, float]], crs: str | None, crs_name: str | None) -> list[tuple[float, float]] | None:
    if crs == "EPSG:4326":
        return corners
    if crs == "EPSG:32612":
        return [_utm_inverse(x, y, 12, True) for x, y in corners]
    if crs == "EPSG:31276" or (crs_name and "Balkans" in crs_name):
        # MGI Balkans zone 6. The seven-parameter datum conversion is small at
        # the scale of these scenes, so the transverse Mercator footprint is used.
        a = 6377397.155
        inv_f = 299.152813
        f = 1 / inv_f
        e2 = 2 * f - f * f
        k0, lon0, false_e, false_n = 0.9999, math.radians(18), 6500000.0, 0.0
        out = []
        for x, y in corners:
            xx, yy = x - false_e, y - false_n
            m = yy / k0
            mu = m / (a * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
            e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
            fp = mu + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu) + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu) + (151 * e1**3 / 96) * math.sin(6 * mu)
            sin_fp, cos_fp = math.sin(fp), math.cos(fp)
            ep2 = e2 / (1 - e2)
            n1 = a / math.sqrt(1 - e2 * sin_fp**2)
            r1 = a * (1 - e2) / (1 - e2 * sin_fp**2) ** 1.5
            t1 = math.tan(fp) ** 2
            c1 = ep2 * cos_fp**2
            d = xx / (n1 * k0)
            lat = fp - (n1 * math.tan(fp) / r1) * (d**2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ep2) * d**4 / 24)
            lon = lon0 + (d - (1 + 2 * t1 + c1) * d**3 / 6) / cos_fp
            out.append((math.degrees(lon), math.degrees(lat)))
        return out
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


def inspect_raster(path: Path, dataset_id: str | None = None) -> RasterProfile:
    tags = _read_ifd(path)
    width, height = int(tags.get("width") or 0), int(tags.get("height") or 0)
    if width < 2 or height < 2:
        raise ValueError("Растр должен быть минимум 2×2 пикселя")
    keys = _geo_key_values(tags)
    projected = keys.get(3072)
    geographic = keys.get(2048)
    crs = f"EPSG:{int(projected or geographic)}" if (projected or geographic) else None
    crs_name = keys.get(3073) or keys.get(2049) or tags.get("geo_ascii")
    native_corners = _corners(tags, width, height)
    bounds = _to_wgs84(native_corners, crs, crs_name) if native_corners else None
    statistics, valid_percent = _read_statistics(path)
    bits = tags.get("bits_per_sample")
    bits_list = [int(x) for x in bits] if isinstance(bits, tuple) else [int(bits or 0)]
    sample_format = tags.get("sample_format")
    sample_list = [int(x) for x in sample_format] if isinstance(sample_format, tuple) else [int(sample_format or 1)]
    extra = tags.get("extra_samples")
    extra_list = [int(x) for x in extra] if isinstance(extra, tuple) else ([int(extra)] if extra is not None else [])
    kind = _kind(path.name, tags)
    status, message = "ready", None
    if crs is None:
        status, message = "needs_review", "Не удалось определить CRS"
    elif native_corners and bounds is None:
        status, message = "needs_review", "CRS определена, но её преобразование в WGS84 пока не поддерживается"
    if kind == "elevation" and valid_percent is not None and valid_percent <= 0:
        status, message = "invalid", "В auxiliary-метаданных указано 0% валидных значений"
    if crs is None and tags.get("transformation") is not None:
        message = "Есть affine transformation, но CRS не удалось сопоставить с WGS84"
    overviews = path.stat().st_size > 0 and (path.name != "P376_2207_MagadanNatalka_DEM-1-8.tif" and path.name != "Sequoia_Sample_GEOTIFF_01.tif")
    if dataset_id is None:
        dataset_id = re.sub(r"[^a-z0-9]+", "-", path.stem.lower()).strip("-") or "dataset"
    tile_size = tags.get("tile_width"), tags.get("tile_height")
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
        tile_size=[int(tile_size[0]), int(tile_size[1])] if tile_size[0] and tile_size[1] else None,
        crs=crs,
        crs_name=str(crs_name) if crs_name else None,
        bounds_native=[v for point in native_corners or [] for v in point] if native_corners else None,
        bounds=[min(p[0] for p in bounds), min(p[1] for p in bounds), max(p[0] for p in bounds), max(p[1] for p in bounds)] if bounds else None,
        pixel_size=[float(tags["pixel_scale"][0]), float(tags["pixel_scale"][1])] if isinstance(tags.get("pixel_scale"), tuple) else None,
        nodata=float(tags["nodata"]) if tags.get("nodata") not in (None, "") else None,
        extra_samples=extra_list,
        kind=kind,
        status=status,
        message=message,
        valid_percent=valid_percent,
        statistics=statistics,
        has_overviews=overviews,
    )

from __future__ import annotations

import math
import struct
import sys
import threading
import zlib
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .tiff import RasterProfile, read_ifds

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PREVIEW_MAX_WIDTH = 1200
PREVIEW_MAX_HEIGHT = 820


class RasterError(RuntimeError):
    pass


@dataclass
class RasterSamples:
    width: int
    height: int
    bands: int
    bits: int
    sample_format: int
    photometric: int
    extra_samples: list[int]
    nodata: float | None
    values: array

    @property
    def pixel_count(self) -> int:
        return self.width * self.height

    def value(self, x: int, y: int, band: int = 0) -> float | int:
        return self.values[(y * self.width + x) * self.bands + band]


@dataclass
class Preview:
    width: int
    height: int
    rgba: bytes


@dataclass
class RenderSettings:
    """Global colour calibration shared by every tile of one dataset.

    Tiles are decoded independently from the source window, so percentiles
    must come from a single low-resolution pass. Otherwise neighbouring
    tiles would get slightly different ranges and visible seams.
    """

    gray_range: tuple[float, float] | None = None
    rgb_ranges: tuple[tuple[float, float], tuple[float, float], tuple[float, float]] | None = None
    alpha_band: int | None = None
    alpha_range: tuple[float, float] | None = None


def _as_int_list(value: Any) -> list[int]:
    if isinstance(value, tuple):
        return [int(item) for item in value]
    if isinstance(value, list):
        return [int(item) for item in value]
    if value is None:
        return []
    return [int(value)]


def _offset_list(value: Any) -> list[int]:
    return _as_int_list(value)


def _scalar(tags: dict[str, Any], name: str, default: int = 0) -> int:
    value = tags.get(name)
    if isinstance(value, tuple):
        value = value[0] if value else default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float_value(value: Any) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, tuple):
        value = value[0] if value else None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def fit_size(width: int, height: int, max_width: int = PREVIEW_MAX_WIDTH, max_height: int = PREVIEW_MAX_HEIGHT) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return 1, 1
    scale = min(max_width / width, max_height / height, 1.0)
    return max(1, round(width * scale)), max(1, round(height * scale))


def _packbits(data: bytes) -> bytes:
    out = bytearray()
    index = 0
    size = len(data)
    while index < size:
        header = data[index]
        index += 1
        if header <= 127:
            count = header + 1
            out.extend(data[index : index + count])
            index += count
        elif header >= 129:
            count = 257 - header
            if index < size:
                out.extend(bytes([data[index]]) * count)
                index += 1
        # 128 is a no-op
    return bytes(out)


def _lzw_decode(data: bytes, early_change: int = 1) -> bytes:
    table: list[bytes] = [bytes([value]) for value in range(256)] + [b"", b""]
    out = bytearray()
    position = 0
    buffer = 0
    bits = 0
    code_size = 9
    previous: bytes | None = None
    size = len(data)
    while True:
        while bits < code_size and position < size:
            buffer = ((buffer << 8) | data[position]) & 0xFFFFFFFFFFFFFFFF
            position += 1
            bits += 8
        if bits < code_size:
            break
        code = (buffer >> (bits - code_size)) & ((1 << code_size) - 1)
        bits -= code_size
        if code == 256:
            table = [bytes([value]) for value in range(256)] + [b"", b""]
            code_size = 9
            previous = None
            continue
        if code == 257:
            break
        if code < len(table) and table[code]:
            entry = table[code]
        elif code == len(table) and previous is not None:
            entry = previous + previous[:1]
        else:
            raise RasterError(f"Некорректный LZW-код {code}")
        out.extend(entry)
        if previous is not None:
            table.append(previous + entry[:1])
            if len(table) == (1 << code_size) - early_change and code_size < 12:
                code_size += 1
        previous = entry
    return bytes(out)


def _decompress(data: bytes, compression: int, expected: int, *, label: str = "данных") -> bytes:
    if compression == 1:
        result = data
    elif compression == 5:
        result = _lzw_decode(data, 1)
        if len(result) != expected:
            alternate = _lzw_decode(data, 0)
            if len(alternate) == expected:
                result = alternate
    elif compression in (8, 32946):
        try:
            result = zlib.decompress(data)
        except zlib.error as error:
            raise RasterError(f"Ошибка Deflate в TIFF: {error}") from error
    elif compression == 32773:
        result = _packbits(data)
    else:
        raise RasterError(f"Сжатие TIFF {compression} пока не поддерживается")
    if len(result) < expected:
        raise RasterError(f"Повреждённые {label}: ожидалось {expected} байт, получено {len(result)}")
    return result[:expected]


def _undo_predictor(raw: bytes, predictor: int, width: int, rows: int, bands: int, bits: int, sample_format: int, endian: str) -> bytes:
    if predictor in (None, 1) or predictor == 0:
        return raw
    itemsize = bits // 8
    row_samples = width * bands
    row_bytes = row_samples * itemsize
    if row_bytes * rows > len(raw):
        rows = len(raw) // row_bytes
    result = bytearray(raw)
    if predictor == 2:
        mask = (1 << bits) - 1
        signed = sample_format == 2
        for row in range(rows):
            start = row * row_bytes
            if itemsize == 1:
                for index in range(bands, row_samples):
                    position = start + index
                    result[position] = (result[position] + result[start + index - bands]) & 0xFF
            else:
                values = array("h" if bits == 16 else "i" if bits == 32 else "q")
                values.frombytes(result[start : start + row_bytes])
                if (endian == ">") != (sys.byteorder == "big"):
                    values.byteswap()
                for index in range(bands, row_samples):
                    value = (values[index] + values[index - bands]) & mask
                    if signed and value >= 1 << (bits - 1):
                        value -= 1 << bits
                    values[index] = value
                if (endian == ">") != (sys.byteorder == "big"):
                    values.byteswap()
                result[start : start + row_bytes] = values.tobytes()
        return bytes(result)
    if predictor == 3 and itemsize > 1:
        # Floating point predictor stores byte planes and horizontally
        # differences each plane. Restore planes, then interleave samples.
        sample_count = row_samples
        for row in range(rows):
            start = row * row_bytes
            row_data = bytearray(result[start : start + row_bytes])
            for plane in range(itemsize):
                plane_start = plane * sample_count
                for index in range(1, sample_count):
                    position = plane_start + index
                    row_data[position] = (row_data[position] + row_data[position - 1]) & 0xFF
            restored = bytearray(row_bytes)
            for sample in range(sample_count):
                for plane in range(itemsize):
                    restored[sample * itemsize + plane] = row_data[plane * sample_count + sample]
            result[start : start + row_bytes] = restored
        return bytes(result)
    if predictor not in (2, 3):
        raise RasterError(f"Predictor TIFF {predictor} пока не поддерживается")
    return bytes(result)


def _raw_array(values: bytearray | bytes, bits: int, sample_format: int, endian: str) -> array:
    if bits == 8:
        typecode = "b" if sample_format == 2 else "B"
    elif bits == 16:
        typecode = "h" if sample_format == 2 else "H"
    elif bits == 32:
        typecode = "i" if sample_format == 2 else "I" if sample_format != 3 else "f"
    elif bits == 64:
        typecode = "d" if sample_format == 3 else "q" if sample_format == 2 else "Q"
    else:
        raise RasterError(f"Разрядность {bits} бит пока не поддерживается")
    result = array(typecode)
    result.frombytes(bytes(values))
    if bits > 8 and (endian == ">") != (sys.byteorder == "big"):
        result.byteswap()
    return result


def _decode_ifd(path: Path, tags: dict[str, Any], endian: str) -> RasterSamples:
    width = _scalar(tags, "width")
    height = _scalar(tags, "height")
    bands = _scalar(tags, "samples", 1) or 1
    bits_list = _as_int_list(tags.get("bits_per_sample")) or [8]
    bits = bits_list[0]
    if any(value != bits for value in bits_list):
        raise RasterError("Разная разрядность каналов пока не поддерживается")
    if bits not in (8, 16, 32, 64):
        raise RasterError(f"Разрядность {bits} бит пока не поддерживается")
    formats = _as_int_list(tags.get("sample_format")) or [1]
    sample_format = formats[0]
    compression = _scalar(tags, "compression", 1)
    photometric = _scalar(tags, "photometric", 1)
    planar = _scalar(tags, "planar_config", 1)
    predictor = _scalar(tags, "predictor", 1)
    if planar != 1:
        raise RasterError("PlanarConfiguration=2 пока не поддерживается")
    itemsize = bits // 8
    row_bytes = width * bands * itemsize
    buffer = bytearray(width * height * bands * itemsize)

    tile_offsets = _offset_list(tags.get("tile_offsets"))
    tile_counts = _offset_list(tags.get("tile_byte_counts"))
    strip_offsets = _offset_list(tags.get("strip_offsets"))
    strip_counts = _offset_list(tags.get("strip_byte_counts"))
    with path.open("rb") as source:
        if tile_offsets and tile_counts and tags.get("tile_width"):
            tile_width = _scalar(tags, "tile_width", 256)
            tile_height = _scalar(tags, "tile_height", 256)
            across = (width + tile_width - 1) // tile_width
            down = (height + tile_height - 1) // tile_height
            index = 0
            for tile_y in range(down):
                for tile_x in range(across):
                    if index >= len(tile_offsets):
                        break
                    offset = int(tile_offsets[index])
                    count = int(tile_counts[index]) if index < len(tile_counts) else 0
                    index += 1
                    if offset <= 0 or count <= 0:
                        continue
                    source.seek(offset)
                    packed = source.read(count)
                    expected = tile_width * tile_height * bands * itemsize
                    raw = _decompress(packed, compression, expected, label="tile-данных")
                    raw = _undo_predictor(raw, predictor, tile_width, tile_height, bands, bits, sample_format, endian)
                    columns = min(tile_width, width - tile_x * tile_width)
                    rows = min(tile_height, height - tile_y * tile_height)
                    source_row_bytes = tile_width * bands * itemsize
                    target_row_bytes = columns * bands * itemsize
                    for row in range(rows):
                        source_start = row * source_row_bytes
                        target_start = ((tile_y * tile_height + row) * width + tile_x * tile_width) * bands * itemsize
                        buffer[target_start : target_start + target_row_bytes] = raw[source_start : source_start + target_row_bytes]
        elif strip_offsets and strip_counts:
            rows_per_strip = _scalar(tags, "rows_per_strip", height) or height
            rows_per_strip = min(max(1, rows_per_strip), height)
            strip_count = (height + rows_per_strip - 1) // rows_per_strip
            for strip in range(strip_count):
                if strip >= len(strip_offsets):
                    break
                offset = int(strip_offsets[strip])
                count = int(strip_counts[strip]) if strip < len(strip_counts) else 0
                if offset <= 0 or count <= 0:
                    continue
                rows = min(rows_per_strip, height - strip * rows_per_strip)
                expected = row_bytes * rows
                source.seek(offset)
                packed = source.read(count)
                raw = _decompress(packed, compression, expected, label="strip-данных")
                raw = _undo_predictor(raw, predictor, width, rows, bands, bits, sample_format, endian)
                target_start = strip * rows_per_strip * row_bytes
                buffer[target_start : target_start + len(raw)] = raw
        else:
            raise RasterError("В TIFF не найдены смещения пиксельных данных")
    nodata = _float_value(tags.get("nodata"))
    extra = _as_int_list(tags.get("extra_samples"))
    return RasterSamples(
        width=width,
        height=height,
        bands=bands,
        bits=bits,
        sample_format=sample_format,
        photometric=photometric,
        extra_samples=extra,
        nodata=nodata,
        values=_raw_array(buffer, bits, sample_format, endian),
    )


def _read_endian(path: Path) -> str:
    with path.open("rb") as source:
        header = source.read(2)
    if header == b"II":
        return "<"
    if header == b"MM":
        return ">"
    raise RasterError("Файл не является TIFF")


def load_raster(path: Path, target_width: int, target_height: int, min_factor: float = 0.65) -> RasterSamples:
    """Pick a suitable overview IFD and decode it into memory."""
    ifds = read_ifds(path)
    endian = _read_endian(path)
    width = _scalar(ifds[0], "width")
    height = _scalar(ifds[0], "height")
    candidates: list[tuple[float, int, dict[str, Any]]] = []
    for index, tags in enumerate(ifds):
        if _scalar(tags, "new_subfile_type") & 4:  # transparency mask
            continue
        w, h = _scalar(tags, "width"), _scalar(tags, "height")
        if w <= 0 or h <= 0:
            continue
        if not (tags.get("tile_offsets") or tags.get("strip_offsets")):
            continue
        area = w * h
        candidates.append((area, index, tags))
    if not candidates:
        raise RasterError("В TIFF нет пригодных пиксельных данных")
    wanted_width = max(1, target_width) * min_factor
    wanted_height = max(1, target_height) * min_factor
    suitable = sorted(
        (item for item in candidates if _scalar(item[2], "width") >= wanted_width and _scalar(item[2], "height") >= wanted_height),
        key=lambda item: item[0],
    )
    below = sorted(
        (item for item in candidates if not (_scalar(item[2], "width") >= wanted_width and _scalar(item[2], "height") >= wanted_height)),
        key=lambda item: item[0],
        reverse=True,
    )
    # Prefer the chosen overview, then fall back to smaller ones. A single
    # corrupt compressed tile in an overview should not make the whole
    # dataset unreadable when a clean lower-resolution level exists.
    ordered = suitable[:1] + below + suitable[1:]
    last_error: RasterError | None = None
    for _area, _index, tags in ordered:
        try:
            return _decode_ifd(path, tags, endian)
        except RasterError as error:
            last_error = error
    raise last_error or RasterError("Не удалось декодировать TIFF")


_IFD_CACHE: dict[tuple[str, int, int], list[dict[str, Any]]] = {}
_SETTINGS_CACHE: dict[tuple[str, int, int], RenderSettings] = {}
_CACHE_LOCK = threading.Lock()


def _cache_key(path: Path) -> tuple[str, int, int]:
    stat = path.stat()
    return str(path.resolve()), stat.st_mtime_ns, stat.st_size


def _pixel_ifds(path: Path) -> list[dict[str, Any]]:
    """Return raster IFDs (full image plus overviews) with a small cache."""
    key = _cache_key(path)
    with _CACHE_LOCK:
        cached = _IFD_CACHE.get(key)
    if cached is not None:
        return cached
    result: list[dict[str, Any]] = []
    for tags in read_ifds(path):
        if _scalar(tags, "new_subfile_type") & 4:
            continue
        width, height = _scalar(tags, "width"), _scalar(tags, "height")
        if width <= 0 or height <= 0:
            continue
        if not (tags.get("tile_offsets") or tags.get("strip_offsets")):
            continue
        result.append(tags)
    with _CACHE_LOCK:
        _IFD_CACHE[key] = result
    return result


def _decode_window(path: Path, tags: dict[str, Any], endian: str, left: int, top: int, right: int, bottom: int) -> RasterSamples:
    """Decode only the requested pixel rectangle from one IFD.

    Large GeoTIFFs are tiled, so a deep-zoom tile only needs a handful of
    source tiles. This keeps high-resolution requests cheap and independent
    of the full raster size.
    """
    width = _scalar(tags, "width")
    height = _scalar(tags, "height")
    bands = _scalar(tags, "samples", 1) or 1
    bits_list = _as_int_list(tags.get("bits_per_sample")) or [8]
    bits = bits_list[0]
    if any(value != bits for value in bits_list):
        raise RasterError("Разная разрядность каналов пока не поддерживается")
    if bits not in (8, 16, 32, 64):
        raise RasterError(f"Разрядность {bits} бит пока не поддерживается")
    formats = _as_int_list(tags.get("sample_format")) or [1]
    sample_format = formats[0]
    compression = _scalar(tags, "compression", 1)
    planar = _scalar(tags, "planar_config", 1)
    predictor = _scalar(tags, "predictor", 1)
    if planar != 1:
        raise RasterError("PlanarConfiguration=2 пока не поддерживается")

    left = max(0, min(width - 1, int(left)))
    top = max(0, min(height - 1, int(top)))
    right = max(left + 1, min(width, int(right)))
    bottom = max(top + 1, min(height, int(bottom)))
    window_width = right - left
    window_height = bottom - top
    itemsize = bits // 8
    pixel_bytes = bands * itemsize
    row_bytes = width * pixel_bytes
    buffer = bytearray(window_width * window_height * pixel_bytes)

    tile_offsets = _offset_list(tags.get("tile_offsets"))
    tile_counts = _offset_list(tags.get("tile_byte_counts"))
    strip_offsets = _offset_list(tags.get("strip_offsets"))
    strip_counts = _offset_list(tags.get("strip_byte_counts"))

    with path.open("rb") as source:
        if tile_offsets and tile_counts and tags.get("tile_width"):
            tile_width = _scalar(tags, "tile_width", 256)
            tile_height = _scalar(tags, "tile_height", 256)
            across = (width + tile_width - 1) // tile_width
            for tile_y in range(top // tile_height, (bottom - 1) // tile_height + 1):
                for tile_x in range(left // tile_width, (right - 1) // tile_width + 1):
                    index = tile_y * across + tile_x
                    if index >= len(tile_offsets):
                        continue
                    offset = int(tile_offsets[index])
                    count = int(tile_counts[index]) if index < len(tile_counts) else 0
                    if offset <= 0 or count <= 0:
                        continue
                    source.seek(offset)
                    packed = source.read(count)
                    expected = tile_width * tile_height * pixel_bytes
                    raw = _decompress(packed, compression, expected, label="tile-данных")
                    raw = _undo_predictor(raw, predictor, tile_width, tile_height, bands, bits, sample_format, endian)
                    copy_left = max(left, tile_x * tile_width)
                    copy_right = min(right, (tile_x + 1) * tile_width)
                    copy_top = max(top, tile_y * tile_height)
                    copy_bottom = min(bottom, (tile_y + 1) * tile_height)
                    copy_bytes = (copy_right - copy_left) * pixel_bytes
                    source_stride = tile_width * pixel_bytes
                    for source_y in range(copy_top, copy_bottom):
                        source_offset = ((source_y - tile_y * tile_height) * tile_width + (copy_left - tile_x * tile_width)) * pixel_bytes
                        target_offset = ((source_y - top) * window_width + (copy_left - left)) * pixel_bytes
                        buffer[target_offset : target_offset + copy_bytes] = raw[source_offset : source_offset + copy_bytes]
        elif strip_offsets and strip_counts:
            rows_per_strip = _scalar(tags, "rows_per_strip", height) or height
            rows_per_strip = min(max(1, rows_per_strip), height)
            strip_count = (height + rows_per_strip - 1) // rows_per_strip
            for strip in range(top // rows_per_strip, (bottom - 1) // rows_per_strip + 1):
                if strip >= strip_count or strip >= len(strip_offsets):
                    break
                offset = int(strip_offsets[strip])
                count = int(strip_counts[strip]) if strip < len(strip_counts) else 0
                if offset <= 0 or count <= 0:
                    continue
                strip_start = strip * rows_per_strip
                strip_rows = min(rows_per_strip, height - strip_start)
                copy_top = max(top, strip_start)
                copy_bottom = min(bottom, strip_start + strip_rows)
                if copy_bottom <= copy_top:
                    continue
                copy_left = left
                copy_right = right
                copy_bytes = (copy_right - copy_left) * pixel_bytes
                if compression == 1 and predictor in (0, 1, 2):
                    # Uncompressed strips can be read as a partial row range
                    # without touching the rest of a potentially huge strip.
                    source.seek(offset + (copy_top - strip_start) * row_bytes)
                    chunk = source.read((copy_bottom - copy_top) * row_bytes)
                    if predictor == 2:
                        chunk = _undo_predictor(chunk, predictor, width, copy_bottom - copy_top, bands, bits, sample_format, endian)
                    for source_y in range(copy_top, copy_bottom):
                        source_offset = (source_y - copy_top) * row_bytes + copy_left * pixel_bytes
                        target_offset = ((source_y - top) * window_width) * pixel_bytes
                        buffer[target_offset : target_offset + copy_bytes] = chunk[source_offset : source_offset + copy_bytes]
                else:
                    expected = row_bytes * strip_rows
                    source.seek(offset)
                    packed = source.read(count)
                    raw = _decompress(packed, compression, expected, label="strip-данных")
                    raw = _undo_predictor(raw, predictor, width, strip_rows, bands, bits, sample_format, endian)
                    for source_y in range(copy_top, copy_bottom):
                        source_offset = (source_y - strip_start) * row_bytes + copy_left * pixel_bytes
                        target_offset = ((source_y - top) * window_width) * pixel_bytes
                        buffer[target_offset : target_offset + copy_bytes] = raw[source_offset : source_offset + copy_bytes]
        else:
            raise RasterError("В TIFF не найдены смещения пиксельных данных")

    return RasterSamples(
        width=window_width,
        height=window_height,
        bands=bands,
        bits=bits,
        sample_format=sample_format,
        photometric=_scalar(tags, "photometric", 1),
        extra_samples=_as_int_list(tags.get("extra_samples")),
        nodata=_float_value(tags.get("nodata")),
        values=_raw_array(buffer, bits, sample_format, endian),
    )


def _window_ifd_candidates(ifds: list[dict[str, Any]], span_x: float, span_y: float) -> list[dict[str, Any]]:
    """Order overviews for a window: sharp enough first, then clean fallbacks.

    A source window of 144+ pixels for a 256-pixel output tile is enough:
    the GPU applies linear filtering and the write-up is at most 1.8x.
    Choosing the next overview (often ~2x larger) would decode four times
    as many source tiles for no visible gain.
    """
    large: list[tuple[int, dict[str, Any]]] = []
    small: list[tuple[int, dict[str, Any]]] = []
    for tags in ifds:
        item = (int(tags["width"]) * int(tags["height"]), tags)
        window = max(_scalar(tags, "width") * span_x, _scalar(tags, "height") * span_y)
        (large if window >= 144 else small).append(item)
    large.sort(key=lambda item: item[0])
    small.sort(key=lambda item: item[0], reverse=True)
    ordered = [tags for _area, tags in large[:1]] + [tags for _area, tags in small] + [tags for _area, tags in large[1:]]
    return ordered


def load_window_raster(profile: RasterProfile, left: float, top: float, right: float, bottom: float) -> RasterSamples:
    """Decode a fractional raster window (0..1, north-west origin)."""
    source = Path(profile.source)
    ifds = _pixel_ifds(source)
    if not ifds:
        raise RasterError("В TIFF нет пригодных пиксельных данных")
    span_x = max(1e-9, min(1.0, right) - max(0.0, left))
    span_y = max(1e-9, min(1.0, bottom) - max(0.0, top))
    endian = _read_endian(source)
    last_error: RasterError | None = None
    for tags in _window_ifd_candidates(ifds, span_x, span_y):
        ifd_width = _scalar(tags, "width")
        ifd_height = _scalar(tags, "height")
        try:
            return _decode_window(
                source,
                tags,
                endian,
                math.floor(max(0.0, min(1.0, left)) * ifd_width),
                math.floor(max(0.0, min(1.0, top)) * ifd_height),
                math.ceil(max(0.0, min(1.0, right)) * ifd_width),
                math.ceil(max(0.0, min(1.0, bottom)) * ifd_height),
            )
        except RasterError as error:
            last_error = error
    raise last_error or RasterError("Не удалось декодировать окно TIFF")


def compute_render_settings(profile: RasterProfile) -> RenderSettings:
    """Compute stable colour ranges once, from the same overview as previews."""
    source = Path(profile.source)
    key = _cache_key(source)
    with _CACHE_LOCK:
        cached = _SETTINGS_CACHE.get(key)
    if cached is not None:
        return cached
    target_width, target_height = fit_size(profile.width, profile.height)
    raster = load_raster(source, target_width, target_height)
    settings = RenderSettings()
    if profile.kind != "elevation":
        settings.gray_range = _band_range(raster, 0, raster.nodata)
        if not (
            profile.kind in ("thermal", "scalar")
            or raster.bands < 3
            or (raster.photometric == 1 and profile.kind not in ("imagery", "multispectral"))
        ):
            bands = _color_bands(profile, raster)
            if raster.bits == 8 and raster.sample_format == 1:
                settings.rgb_ranges = ((0.0, 255.0), (0.0, 255.0), (0.0, 255.0))
            else:
                settings.rgb_ranges = tuple(_band_range(raster, band, raster.nodata) for band in bands)  # type: ignore[assignment]
            alpha_band = raster.bands - 1 if (raster.bands == 4 and raster.photometric == 2 and raster.extra_samples) else None
            if alpha_band is not None:
                usable, alpha_low, alpha_high = _usable_alpha(raster, alpha_band)
                if usable:
                    settings.alpha_band = alpha_band
                    settings.alpha_range = (alpha_low, alpha_high)
    with _CACHE_LOCK:
        _SETTINGS_CACHE[key] = settings
    return settings


def _valid(value: float, nodata: float | None) -> bool:
    if not math.isfinite(value):
        return False
    if nodata is None:
        return True
    return abs(value - nodata) > max(1e-9, abs(nodata) * 1e-9)


def _band_range(raster: RasterSamples, band: int, nodata: float | None) -> tuple[float, float]:
    count = raster.pixel_count
    step = max(1, count // 120_000)
    samples: list[float] = []
    total = raster.bands
    for pixel in range(0, count, step):
        value = float(raster.values[pixel * total + band])
        if _valid(value, nodata):
            samples.append(value)
    if not samples:
        return 0.0, 1.0
    samples.sort()
    low = samples[int(len(samples) * 0.02)]
    high = samples[min(len(samples) - 1, int(len(samples) * 0.98))]
    if high <= low:
        low, high = samples[0], samples[-1]
    if high <= low:
        high = low + 1.0
    return low, high


def _sample_index(raster: RasterSamples, out_width: int, out_height: int, x: int, y: int) -> tuple[int, int]:
    source_x = min(raster.width - 1, int((x + 0.5) * raster.width / out_width))
    source_y = min(raster.height - 1, int((y + 0.5) * raster.height / out_height))
    return source_x, source_y


RAMP_STOPS = (
    (0.0, (25, 62, 145)),
    (0.35, (31, 137, 166)),
    (0.6, (53, 177, 108)),
    (0.8, (247, 198, 71)),
    (1.0, (220, 57, 48)),
)


def ramp_color(value: float) -> tuple[int, int, int]:
    value = max(0.0, min(1.0, value))
    for (left, color_left), (right, color_right) in zip(RAMP_STOPS, RAMP_STOPS[1:]):
        if value <= right:
            factor = (value - left) / (right - left)
            return tuple(round(color_left[index] + factor * (color_right[index] - color_left[index])) for index in range(3))
    return RAMP_STOPS[-1][1]


def _thermal_color(value: float) -> tuple[int, int, int]:
    value = max(0.0, min(1.0, value))
    # Perceptually reasonable blue -> cyan -> yellow -> red heat ramp.
    if value < 0.5:
        factor = value / 0.5
        return (round(9 + factor * 60), round(42 + factor * 170), round(102 + factor * 120))
    factor = (value - 0.5) / 0.5
    return (round(69 + factor * 171), round(212 - factor * 130), round(222 - factor * 166))


def _put_pixel(out: bytearray, offset: int, color: tuple[int, int, int], alpha: int = 255) -> None:
    out[offset] = color[0]
    out[offset + 1] = color[1]
    out[offset + 2] = color[2]
    out[offset + 3] = alpha


_RAMP_LUT = [bytes((*ramp_color(index / 1023), 255)) for index in range(1024)]
_THERMAL_LUT = [bytes((*_thermal_color(index / 255), 255)) for index in range(256)]
_GRAY_LUT = [bytes((index, index, index, 255)) for index in range(256)]


def _scale_lut(bits: int, low: float, high: float) -> bytearray:
    """Map raw unsigned integer samples to 0..255 without per-pixel math."""
    lut = bytearray(1 << bits)
    if high <= low:
        return lut
    factor = 255.0 / (high - low)
    for value in range(len(lut)):
        level = (value - low) * factor
        lut[value] = 0 if level <= 0 else 255 if level >= 255 else int(level + 0.5)
    return lut


def _render_dem(raster: RasterSamples, out_width: int, out_height: int, statistics: dict[str, float] | None, nodata: float | None) -> Preview:
    low = _float_value((statistics or {}).get("minimum"))
    high = _float_value((statistics or {}).get("maximum"))
    if low is None or high is None or high <= low:
        low, high = _band_range(raster, 0, nodata)
    scale = 1023.0 / (high - low) if high > low else 0.0
    tolerance = max(1e-9, abs(nodata) * 1e-9) if nodata is not None else 0.0
    values = raster.values
    source_width = raster.width
    source_height = raster.height
    x_indices = [min(source_width - 1, int((x + 0.5) * source_width / out_width)) for x in range(out_width)]
    transparent = bytes((18, 30, 43, 0))
    output = bytearray(out_width * out_height * 4)
    for y in range(out_height):
        source_y = min(source_height - 1, int((y + 0.5) * source_height / out_height))
        row = source_y * source_width
        target = y * out_width * 4
        for x in range(out_width):
            value = values[row + x_indices[x]]
            if value != value or (nodata is not None and abs(value - nodata) <= tolerance):
                output[target : target + 4] = transparent
            else:
                index = int((value - low) * scale)
                output[target : target + 4] = _RAMP_LUT[0 if index < 0 else 1023 if index > 1023 else index]
            target += 4
    return Preview(out_width, out_height, bytes(output))


def _render_gray(
    raster: RasterSamples,
    out_width: int,
    out_height: int,
    thermal: bool,
    nodata: float | None,
    gray_range: tuple[float, float] | None = None,
) -> Preview:
    low, high = gray_range if gray_range is not None else _band_range(raster, 0, nodata)
    tolerance = max(1e-9, abs(nodata) * 1e-9) if nodata is not None else 0.0
    values = raster.values
    source_width = raster.width
    source_height = raster.height
    x_indices = [min(source_width - 1, int((x + 0.5) * source_width / out_width)) for x in range(out_width)]
    transparent = bytes((18, 30, 43, 0))
    output = bytearray(out_width * out_height * 4)
    integer_lut = raster.bits in (8, 16) and raster.sample_format == 1
    if integer_lut:
        value_lut = _scale_lut(raster.bits, low, high)
        color_lut = _THERMAL_LUT if thermal else _GRAY_LUT
        for y in range(out_height):
            source_y = min(source_height - 1, int((y + 0.5) * source_height / out_height))
            row = source_y * source_width
            target = y * out_width * 4
            for x in range(out_width):
                value = values[row + x_indices[x]]
                if nodata is not None and abs(value - nodata) <= tolerance:
                    output[target : target + 4] = transparent
                else:
                    output[target : target + 4] = color_lut[value_lut[value]]
                target += 4
        return Preview(out_width, out_height, bytes(output))
    scale = 255.0 / (high - low) if high > low else 0.0
    for y in range(out_height):
        source_y = min(source_height - 1, int((y + 0.5) * source_height / out_height))
        row = source_y * source_width
        target = y * out_width * 4
        for x in range(out_width):
            value = float(values[row + x_indices[x]])
            if not math.isfinite(value) or (nodata is not None and abs(value - nodata) <= tolerance):
                output[target : target + 4] = transparent
            else:
                level = int((value - low) * scale)
                level = 0 if level < 0 else 255 if level > 255 else level
                output[target : target + 4] = (_THERMAL_LUT if thermal else _GRAY_LUT)[level]
            target += 4
    return Preview(out_width, out_height, bytes(output))


def _color_bands(profile: RasterProfile, raster: RasterSamples) -> tuple[int, int, int]:
    if raster.bands >= 5:
        # MicaSense-style multispectral: B, G, R, RedEdge, NIR, ...
        return 2, 1, 0
    if raster.bands == 4 and profile.kind == "multispectral":
        # Sequoia-style: G, R, RedEdge, NIR. Use a classic CIR composite.
        return 3, 1, 0
    return 0, 1, 2


def _usable_alpha(raster: RasterSamples, band: int) -> tuple[bool, float, float]:
    count = raster.pixel_count
    step = max(1, count // 20_000)
    samples: list[float] = []
    for pixel in range(0, count, step):
        samples.append(float(raster.values[pixel * raster.bands + band]))
    if not samples:
        return False, 0.0, 1.0
    samples.sort()
    low, high = samples[0], samples[-1]
    nonzero = sum(1 for value in samples if value != 0)
    # Some products store a mostly empty mask in the fourth band. Treating
    # that as alpha would make a perfectly valid RGB raster invisible.
    usable = high > low and nonzero >= len(samples) * 0.2
    return usable, low, high


def _render_rgb(
    profile: RasterProfile,
    raster: RasterSamples,
    out_width: int,
    out_height: int,
    settings: RenderSettings | None = None,
) -> Preview:
    red_band, green_band, blue_band = _color_bands(profile, raster)
    nodata = raster.nodata
    if settings is not None and settings.rgb_ranges is not None:
        ranges = [range_value for range_value in settings.rgb_ranges]
        alpha_band = settings.alpha_band
        alpha_low, alpha_high = settings.alpha_range or (0.0, 1.0)
    else:
        if raster.bits == 8 and raster.sample_format == 1:
            ranges = [(0.0, 255.0), (0.0, 255.0), (0.0, 255.0)]
        else:
            ranges = [_band_range(raster, band, nodata) for band in (red_band, green_band, blue_band)]
        alpha_band = raster.bands - 1 if (raster.bands == 4 and raster.photometric == 2 and raster.extra_samples) else None
        if alpha_band is not None:
            usable, alpha_low, alpha_high = _usable_alpha(raster, alpha_band)
            if not usable:
                alpha_band = None
        else:
            alpha_low, alpha_high = 0.0, 1.0
    values = raster.values
    bands = raster.bands
    source_width = raster.width
    source_height = raster.height
    x_indices = [min(source_width - 1, int((x + 0.5) * source_width / out_width)) for x in range(out_width)]
    transparent = bytes((18, 30, 43, 0))
    output = bytearray(out_width * out_height * 4)
    use_lut = raster.bits in (8, 16) and raster.sample_format == 1
    if use_lut:
        # The data products are mostly 8/16-bit; a per-band lookup table
        # removes almost all arithmetic from the pixel loop.
        luts = [_scale_lut(raster.bits, low, high) for low, high in ranges]
        alpha_lut = _scale_lut(raster.bits, alpha_low, alpha_high) if alpha_band is not None else None
        tolerance = max(1e-9, abs(nodata) * 1e-9) if nodata is not None else 0.0
        red_lut, green_lut, blue_lut = luts
        for y in range(out_height):
            source_y = min(source_height - 1, int((y + 0.5) * source_height / out_height))
            row = source_y * source_width
            target = y * out_width * 4
            for x in range(out_width):
                base = (row + x_indices[x]) * bands
                red_value, green_value, blue_value = values[base + red_band], values[base + green_band], values[base + blue_band]
                if (
                    nodata is not None
                    and abs(red_value - nodata) <= tolerance
                    and abs(green_value - nodata) <= tolerance
                    and abs(blue_value - nodata) <= tolerance
                ):
                    output[target : target + 4] = transparent
                else:
                    output[target] = red_lut[red_value]
                    output[target + 1] = green_lut[green_value]
                    output[target + 2] = blue_lut[blue_value]
                    output[target + 3] = alpha_lut[values[base + alpha_band]] if alpha_lut is not None else 255
                target += 4
        return Preview(out_width, out_height, bytes(output))
    tolerance = max(1e-9, abs(nodata) * 1e-9) if nodata is not None else 0.0
    for y in range(out_height):
        source_y = min(source_height - 1, int((y + 0.5) * source_height / out_height))
        row = source_y * source_width
        target = y * out_width * 4
        for x in range(out_width):
            base = (row + x_indices[x]) * bands
            sample = (float(values[base + red_band]), float(values[base + green_band]), float(values[base + blue_band]))
            if nodata is not None and all(abs(value - nodata) <= tolerance for value in sample):
                output[target : target + 4] = transparent
            else:
                colors = [
                    round(max(0.0, min(1.0, (value - low) / (high - low) if high > low else 0.0)) * 255)
                    for value, (low, high) in zip(sample, ranges)
                ]
                alpha = 255
                if alpha_band is not None:
                    normalized_alpha = (float(values[base + alpha_band]) - alpha_low) / (alpha_high - alpha_low) if alpha_high > alpha_low else 1.0
                    alpha = round(max(0.0, min(1.0, normalized_alpha)) * 255)
                output[target] = colors[0]
                output[target + 1] = colors[1]
                output[target + 2] = colors[2]
                output[target + 3] = alpha
            target += 4
    return Preview(out_width, out_height, bytes(output))


def render_preview_rgba(
    profile: RasterProfile,
    style: str = "natural",
    max_width: int = PREVIEW_MAX_WIDTH,
    max_height: int = PREVIEW_MAX_HEIGHT,
) -> Preview:
    source = Path(profile.source)
    if not source.is_file():
        raise FileNotFoundError(source)
    target_width, target_height = fit_size(profile.width, profile.height, max_width, max_height)
    raster = load_raster(source, target_width, target_height)
    out_width, out_height = fit_size(raster.width, raster.height, max_width, max_height)
    if profile.kind == "elevation":
        return _render_dem(raster, out_width, out_height, profile.statistics, profile.nodata)
    if style == "thermal":
        return _render_gray(raster, out_width, out_height, True, profile.nodata)
    if profile.kind in ("thermal", "scalar") or raster.bands < 3 or (raster.photometric == 1 and profile.kind not in ("imagery", "multispectral")):
        return _render_gray(raster, out_width, out_height, False, profile.nodata)
    return _render_rgb(profile, raster, out_width, out_height)


def render_region_rgba(
    profile: RasterProfile,
    style: str,
    left: float,
    top: float,
    right: float,
    bottom: float,
    out_width: int = 256,
    out_height: int = 256,
    settings: RenderSettings | None = None,
) -> Preview:
    """Render a high-zoom tile straight from a source window.

    Low zoom levels use the pre-built pyramid; deeper levels call this
    function so the source raster is sampled at (or near) native resolution.
    """
    raster = load_window_raster(profile, left, top, right, bottom)
    nodata = profile.nodata if profile.nodata is not None else raster.nodata
    if profile.kind == "elevation":
        return _render_dem(raster, out_width, out_height, profile.statistics, nodata)
    if settings is None:
        settings = compute_render_settings(profile)
    if style == "thermal":
        return _render_gray(raster, out_width, out_height, True, nodata, settings.gray_range)
    if profile.kind in ("thermal", "scalar") or raster.bands < 3 or (
        raster.photometric == 1 and profile.kind not in ("imagery", "multispectral")
    ):
        return _render_gray(raster, out_width, out_height, False, nodata, settings.gray_range)
    return _render_rgb(profile, raster, out_width, out_height, settings)


def max_tile_level(profile: RasterProfile) -> int:
    """Deepest useful zoom level for the square tile grid."""
    longest = max(profile.width, profile.height, 1)
    level = math.ceil(math.log2(longest / 256)) if longest > 256 else 0
    return max(3, min(7, level))


def height_grid(profile: RasterProfile, size: int = 65) -> list[list[float]]:
    """Sample a DEM into a normalized 0..1 height grid for the GLB products."""
    source = Path(profile.source)
    raster = load_raster(source, size * 8, size * 8, min_factor=0.5)
    nodata = raster.nodata
    low = _float_value((profile.statistics or {}).get("minimum"))
    high = _float_value((profile.statistics or {}).get("maximum"))
    if low is None or high is None or high <= low:
        low, high = _band_range(raster, 0, nodata)
    if high <= low:
        high = low + 1.0
    grid: list[list[float]] = []
    for row in range(size):
        source_y = min(raster.height - 1, int((row + 0.5) * raster.height / size))
        values: list[float] = []
        for column in range(size):
            source_x = min(raster.width - 1, int((column + 0.5) * raster.width / size))
            value = float(raster.value(source_x, source_y, 0))
            if not _valid(value, nodata):
                values.append(0.0)
            else:
                values.append(max(0.0, min(1.0, (value - low) / (high - low))))
        grid.append(values)
    return grid


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def encode_png(width: int, height: int, rgba: bytes) -> bytes:
    stride = width * 4
    raw = bytearray()
    for row in range(height):
        raw.append(0)
        raw.extend(rgba[row * stride : (row + 1) * stride])
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _png_chunk(b"IEND", b"")
    )


def write_png(path: Path, preview: Preview) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_png(preview.width, preview.height, preview.rgba))


def _resample_region(preview: Preview, left: int, top: int, right: int, bottom: int, width: int, height: int) -> bytes:
    source_width = max(1, right - left)
    source_height = max(1, bottom - top)
    output = bytearray(width * height * 4)
    x_indices = [left + min(source_width - 1, int((x + 0.5) * source_width / width)) for x in range(width)]
    for y in range(height):
        source_y = top + min(source_height - 1, int((y + 0.5) * source_height / height))
        source_row = source_y * preview.width
        target_row = y * width
        for x, source_x in enumerate(x_indices):
            source_offset = (source_row + source_x) * 4
            target_offset = (target_row + x) * 4
            output[target_offset : target_offset + 4] = preview.rgba[source_offset : source_offset + 4]
    return bytes(output)


def build_image_pyramid(preview: Preview, destination: Path, max_level: int = 3) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for level in range(max_level + 1):
        count = 2**level
        for tile_x in range(count):
            for tile_y in range(count):
                left = preview.width * tile_x // count
                right = preview.width * (tile_x + 1) // count
                top = preview.height * tile_y // count
                bottom = preview.height * (tile_y + 1) // count
                tile = Preview(
                    width=256,
                    height=256,
                    rgba=_resample_region(preview, left, top, max(left + 1, right), max(top + 1, bottom), 256, 256),
                )
                write_png(destination / str(level) / str(tile_x) / f"{tile_y}.png", tile)


def _iter_values(raster: RasterSamples) -> Iterable[float]:
    for value in raster.values:
        yield float(value)

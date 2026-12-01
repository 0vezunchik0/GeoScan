from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from .glb import write_glb, write_tileset
from .tiff import RasterProfile


Progress = Callable[[str, int, str | None], None]


def _magick() -> str | None:
    return shutil.which("magick") or shutil.which("convert")


def _magick_limits() -> list[str]:
    """Use disk-backed cache for large GeoTIFFs instead of exhausting RAM."""
    return [
        "-limit", "memory", "256MiB",
        "-limit", "map", "1GiB",
        "-limit", "disk", "8GiB",
    ]


def _source_arg(source: Path) -> str:
    return f"{source}[0]"


def render_preview(profile: RasterProfile, destination: Path) -> None:
    command = _magick()
    if command is None:
        raise RuntimeError("Для preview нужен ImageMagick или GDAL")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = Path(profile.source)
    if not source.is_file():
        raise FileNotFoundError(source)
    if profile.kind == "elevation":
        render_dem_preview(profile, destination)
        return
    options = [command, *_magick_limits(), _source_arg(source), "-thumbnail", "1200x820"]
    if profile.kind in ("elevation", "thermal", "scalar"):
        options += ["-auto-level", "-colorspace", "sRGB"]
    else:
        options += ["-colorspace", "sRGB"]
    options += ["-strip", "PNG32:" + str(destination)]
    completed = subprocess.run(options, capture_output=True, text=True, timeout=600)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "ImageMagick завершился с ошибкой")[-1200:])
    if not destination.is_file():
        raise RuntimeError("ImageMagick не создал preview")


def _ramp_color(value: float) -> tuple[int, int, int]:
    stops = (
        (0.0, (25, 62, 145)),
        (0.35, (31, 137, 166)),
        (0.6, (53, 177, 108)),
        (0.8, (247, 198, 71)),
        (1.0, (220, 57, 48)),
    )
    value = max(0.0, min(1.0, value))
    for (left, color_left), (right, color_right) in zip(stops, stops[1:]):
        if value <= right:
            factor = (value - left) / (right - left)
            return tuple(round(color_left[index] + factor * (color_right[index] - color_left[index])) for index in range(3))
    return stops[-1][1]


def _nodata_color() -> tuple[int, int, int]:
    return (18, 30, 43)


def render_dem_preview(profile: RasterProfile, destination: Path) -> None:
    command = _magick()
    if command is None:
        raise RuntimeError("Для DEM preview нужен ImageMagick")
    size = 256
    grid = _height_grid(profile, size)
    pixels = bytearray()
    for row in grid:
        for value in row:
            if value <= 0.001:
                pixels.extend(_nodata_color())
            else:
                pixels.extend(_ramp_color(value))
    ppm = f"P6\n{size} {size}\n255\n".encode("ascii") + bytes(pixels)
    destination.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run([command, *_magick_limits(), "ppm:-", "-strip", "PNG32:" + str(destination)], input=ppm, capture_output=True, timeout=600)
    if completed.returncode != 0 or not destination.is_file():
        output = completed.stderr or completed.stdout
        message = output.decode("utf-8", "replace") if isinstance(output, bytes) else str(output or "Не удалось создать DEM preview")
        raise RuntimeError(message[-1200:])


def render_style_preview(profile: RasterProfile, style: str, destination: Path) -> None:
    if style == "natural":
        render_preview(profile, destination)
        return
    if profile.kind == "elevation":
        render_dem_preview(profile, destination)
        return
    command = _magick()
    if command is None:
        raise RuntimeError("Для цветовой схемы нужен ImageMagick")
    if style != "thermal":
        raise ValueError(f"Неизвестный стиль {style}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    options = [command, *_magick_limits(), _source_arg(Path(profile.source)), "-thumbnail", "1200x820", "-auto-level", "+level-colors", "#092a66,#f04e32", "-strip", "PNG32:" + str(destination)]
    completed = subprocess.run(options, capture_output=True, text=True, timeout=600)
    if completed.returncode != 0 or not destination.is_file():
        raise RuntimeError((completed.stderr or completed.stdout or "Не удалось применить цветовую схему")[-1200:])


def _height_grid(profile: RasterProfile, size: int = 65) -> list[list[float]]:
    command = _magick()
    if command is None:
        raise RuntimeError("Для построения DEM нужен ImageMagick или GDAL")
    with tempfile.NamedTemporaryFile(prefix="geoscan-height-", suffix=".raw", delete=False) as handle:
        raw_path = Path(handle.name)
    try:
        options = [command, *_magick_limits(), _source_arg(Path(profile.source)), "-colorspace", "gray", "-resize", f"{size}x{size}!", "-auto-level", "-depth", "8", "gray:" + str(raw_path)]
        completed = subprocess.run(options, capture_output=True, text=True, timeout=900)
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout or "Не удалось прочитать DEM")[-1200:])
        data = raw_path.read_bytes()
        if len(data) < size * size:
            raise RuntimeError(f"Ожидался растр {size}×{size}, получено {len(data)} байт")
        return [[data[row * size + col] / 255.0 for col in range(size)] for row in range(size)]
    finally:
        raw_path.unlink(missing_ok=True)


def _image_size(path: Path) -> tuple[int, int]:
    identify = shutil.which("identify")
    if identify is None:
        return 1200, 820
    completed = subprocess.run([identify, "-format", "%w %h", str(path)], capture_output=True, text=True, timeout=30)
    if completed.returncode != 0:
        return 1200, 820
    try:
        width, height = (int(value) for value in completed.stdout.strip().split()[:2])
        return width, height
    except (ValueError, IndexError):
        return 1200, 820


def build_image_pyramid(preview: Path, destination: Path, max_level: int = 3) -> None:
    command = _magick()
    if command is None:
        raise RuntimeError("Для image pyramid нужен ImageMagick")
    width, height = _image_size(preview)
    destination.mkdir(parents=True, exist_ok=True)
    for level in range(max_level + 1):
        count = 2**level
        for tile_x in range(count):
            for tile_y in range(count):
                left = width * tile_x // count
                right = width * (tile_x + 1) // count
                top = height * tile_y // count
                bottom = height * (tile_y + 1) // count
                crop_width = max(1, right - left)
                crop_height = max(1, bottom - top)
                target = destination / str(level) / str(tile_x) / f"{tile_y}.png"
                target.parent.mkdir(parents=True, exist_ok=True)
                options = [command, *_magick_limits(), str(preview), "-crop", f"{crop_width}x{crop_height}+{left}+{top}", "+repage", "-resize", "256x256!", "PNG32:" + str(target)]
                completed = subprocess.run(options, capture_output=True, text=True, timeout=120)
                if completed.returncode != 0:
                    raise RuntimeError((completed.stderr or completed.stdout or "Не удалось построить image pyramid")[-1200:])


def build_dataset(profile: RasterProfile, output_root: Path, progress: Progress | None = None) -> dict:
    progress = progress or (lambda _status, _percent, _message: None)
    dataset_root = output_root / profile.id
    staging = output_root / f".build-{profile.id}-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        progress("preview", 15, "Создаём быстрый предпросмотр")
        preview = staging / "preview.png"
        render_preview(profile, preview)
        result = profile.public()
        result.pop("source", None)
        result["status"] = "ready"
        result["previewUrl"] = f"/data/{profile.id}/preview.png"
        result["imageUrl"] = f"/data/{profile.id}/preview.png"
        result["tilesetUrl"] = None
        progress("imagery", 30, "Готовим тайлы изображения")
        build_image_pyramid(preview, staging / "imagery" / "tiles")
        result["imageryUrl"] = f"/data/{profile.id}/imagery/tiles/{{z}}/{{x}}/{{y}}.png"
        result["products"] = ["preview", "imagery"]

        if profile.kind == "elevation" and profile.status != "invalid" and profile.bounds:
            progress("terrain", 45, "Строим многоуровневый рельеф")
            bounds = profile.bounds
            statistics = profile.statistics or {}
            lo = float(statistics.get("minimum", 0.0))
            hi = float(statistics.get("maximum", max(1.0, lo + 1.0)))
            if hi <= lo:
                hi = lo + 1.0
            grid = _height_grid(profile, 65)
            terrain_dir = staging / "terrain" / "tiles"
            terrain_dir.mkdir(parents=True, exist_ok=True)
            low_grid = [row[::2] for row in grid[::2]]
            origin = write_glb(terrain_dir / "r-low.glb", bounds, low_grid, lo, hi)
            write_glb(terrain_dir / "r.glb", bounds, grid, lo, hi)
            radius = max(100.0, (bounds[2] - bounds[0] + bounds[3] - bounds[1]) * 111000 / 2)
            write_tileset(staging / "terrain" / "tileset.json", bounds, origin, "tiles/r-low.glb", "tiles/r.glb", radius)
            result["tilesetUrl"] = f"/data/{profile.id}/terrain/tileset.json"
            result["products"] = ["preview", "imagery", "terrain"]
        elif profile.kind == "elevation":
            result["message"] = profile.message or "DEM не прошёл проверку"

        progress("finalizing", 90, "Публикуем результат")
        (staging / "dataset.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if dataset_root.exists():
            shutil.rmtree(dataset_root)
        staging.rename(dataset_root)
        progress("done", 100, "Готово")
        return result
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

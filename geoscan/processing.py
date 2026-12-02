from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Callable

from .glb import write_glb, write_tileset
from .raster import (
    Preview,
    build_image_pyramid as _build_image_pyramid,
    encode_png,
    height_grid as _height_grid,
    max_tile_level,
    ramp_color as _ramp_color,
    render_preview_rgba,
    render_region_rgba,
)
from .tiff import RasterProfile


Progress = Callable[[str, int, str | None], None]


def _atomic_write(destination: Path, payload: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def render_preview(profile: RasterProfile, destination: Path) -> Preview:
    preview = render_preview_rgba(profile)
    _atomic_write(destination, encode_png(preview.width, preview.height, preview.rgba))
    return preview


def render_dem_preview(profile: RasterProfile, destination: Path) -> Preview:
    preview = render_preview_rgba(profile)
    _atomic_write(destination, encode_png(preview.width, preview.height, preview.rgba))
    return preview


def render_style_preview(profile: RasterProfile, style: str, destination: Path) -> None:
    if style not in {"natural", "thermal"}:
        raise ValueError(f"Неизвестный стиль {style}")
    preview = render_preview_rgba(profile, style)
    _atomic_write(destination, encode_png(preview.width, preview.height, preview.rgba))


def build_image_pyramid(preview: Preview, destination: Path, max_level: int = 3) -> None:
    _build_image_pyramid(preview, destination, max_level)


def render_imagery_tile(
    profile: RasterProfile,
    style: str,
    level: int,
    tile_x: int,
    tile_y: int,
    destination: Path,
    tile_size: int = 256,
) -> None:
    """Render one deep-zoom tile from the source raster and cache it on disk."""
    count = 1 << level
    if level < 0 or level > max_tile_level(profile) or not (0 <= tile_x < count and 0 <= tile_y < count):
        raise ValueError("Недопустимые координаты тайла")
    preview = render_region_rgba(
        profile,
        style,
        tile_x / count,
        tile_y / count,
        (tile_x + 1) / count,
        (tile_y + 1) / count,
        tile_size,
        tile_size,
    )
    _atomic_write(destination, encode_png(preview.width, preview.height, preview.rgba))


def build_dataset(profile: RasterProfile, output_root: Path, progress: Progress | None = None) -> dict:
    progress = progress or (lambda _status, _percent, _message: None)
    dataset_root = output_root / profile.id
    staging = output_root / f".build-{profile.id}-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        progress("preview", 15, "Создаём быстрый предпросмотр")
        preview = render_preview(profile, staging / "preview.png")
        result = profile.public()
        result.pop("source", None)
        result["status"] = "ready"
        result["previewUrl"] = f"/data/{profile.id}/preview.png"
        result["imageUrl"] = f"/data/{profile.id}/preview.png"
        result["tilesetUrl"] = None
        progress("imagery", 30, "Готовим тайлы изображения")
        build_image_pyramid(preview, staging / "imagery" / "tiles")
        result["imageryUrl"] = f"/data/{profile.id}/imagery/tiles/{{z}}/{{x}}/{{y}}.png"
        result["imageryMaxLevel"] = max_tile_level(profile)
        if profile.kind == "elevation":
            result["thermalImageryUrl"] = result["imageryUrl"]
        else:
            thermal_preview = render_preview_rgba(profile, "thermal")
            build_image_pyramid(thermal_preview, staging / "imagery" / "thermal")
            result["thermalImageryUrl"] = f"/data/{profile.id}/imagery/thermal/{{z}}/{{x}}/{{y}}.png"
        result["products"] = ["preview", "imagery"]

        if (
            profile.kind == "elevation"
            and profile.status != "invalid"
            and not (profile.valid_percent is not None and profile.valid_percent <= 0)
            and profile.bounds
        ):
            progress("terrain", 45, "Строим многоуровневый рельеф")
            bounds = profile.bounds
            statistics = profile.statistics or {}
            lo = float(statistics.get("minimum", 0.0))
            hi = float(statistics.get("maximum", max(1.0, lo + 1.0)))
            if hi <= lo:
                hi = lo + 1.0
            # A 513x513 mesh keeps mountain slopes smooth at close range;
            # the 65x65 version is used as the distant LOD.
            grid = _height_grid(profile, 513)
            terrain_dir = staging / "terrain" / "tiles"
            terrain_dir.mkdir(parents=True, exist_ok=True)
            low_grid = [row[::8] for row in grid[::8]]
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


__all__ = [
    "build_dataset",
    "build_image_pyramid",
    "max_tile_level",
    "render_dem_preview",
    "render_imagery_tile",
    "render_preview",
    "render_style_preview",
    "_height_grid",
    "_ramp_color",
]

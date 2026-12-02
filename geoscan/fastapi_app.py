from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .catalog import Catalog, discover_source_root
from .processing import max_tile_level, render_imagery_tile, render_preview, render_style_preview


def create_app(root: Path) -> FastAPI:
    root = root.resolve()
    generated = root / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    frontend = root / "frontend" / "dist"
    if not (frontend / "index.html").is_file():
        frontend = root / "frontend"
    catalog = Catalog(discover_source_root(root), generated)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        catalog._executor.shutdown(wait=False)

    app = FastAPI(title="GeoScan API", version="1.0.0", lifespan=lifespan)
    app.state.catalog = catalog

    @app.get("/health", tags=["system"])
    @app.get("/healthz", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/datasets", tags=["datasets"])
    def datasets(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return {"datasets": catalog.datasets()}

    @app.get("/api/datasets/{dataset_id}", tags=["datasets"])
    def dataset(dataset_id: str) -> dict:
        profile = catalog.get(dataset_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Набор не найден")
        return catalog.public_profile(profile)

    @app.post("/api/datasets/{dataset_id}/process", status_code=202, tags=["datasets"])
    def process(dataset_id: str) -> dict:
        try:
            return catalog.start(dataset_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Набор не найден") from None

    @app.get("/api/jobs/{job_id}", tags=["jobs"])
    def job(job_id: str) -> dict:
        result = catalog.job(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Задача не найдена")
        return result

    @app.post("/api/upload", status_code=201, tags=["datasets"])
    async def upload(request: Request) -> dict:
        filename = unquote(request.headers.get("x-filename", "upload.tif"))
        raw_size = request.headers.get("content-length")
        try:
            size = int(raw_size) if raw_size is not None else None
        except ValueError:
            size = None
        try:
            profile = await catalog.upload_async(filename, request, size)
            return {"dataset": catalog.public_profile(profile), "job": catalog.start(profile.id)}
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/data/{dataset_id}/preview.png", tags=["data"])
    def preview(dataset_id: str) -> FileResponse:
        profile = catalog.get(dataset_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Набор не найден")
        target = catalog.output_dir(dataset_id) / "preview.png"
        try:
            if not target.is_file():
                render_preview(profile, target)
        except Exception as error:
            raise HTTPException(status_code=500, detail=f"Не удалось создать предпросмотр: {error}") from error
        return FileResponse(target, media_type="image/png", headers={"Cache-Control": "no-cache"})

    @app.get("/data/{dataset_id}/style/{style}.png", tags=["data"])
    def style(dataset_id: str, style: str) -> FileResponse:
        profile = catalog.get(dataset_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Набор не найден")
        target = catalog.output_dir(dataset_id) / "styles" / f"{style}.png"
        try:
            if not target.is_file():
                render_style_preview(profile, style, target)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=500, detail=f"Не удалось применить цветовую схему: {error}") from error
        return FileResponse(target, media_type="image/png", headers={"Cache-Control": "no-cache"})

    @app.get("/data/{dataset_id}/terrain/tileset.json", tags=["data"])
    def tileset(dataset_id: str) -> FileResponse:
        target = catalog.output_dir(dataset_id) / "terrain" / "tileset.json"
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Tileset ещё не подготовлен")
        return FileResponse(target, media_type="application/json", headers={"Cache-Control": "no-cache"})

    @app.get("/data/{dataset_id}/terrain/tiles/{tile_name}", tags=["data"])
    def terrain_tile(dataset_id: str, tile_name: str) -> FileResponse:
        target = catalog.output_dir(dataset_id) / "terrain" / "tiles" / tile_name
        if not target.is_file() or target.suffix != ".glb":
            raise HTTPException(status_code=404, detail="GLB-тайл не найден")
        return FileResponse(target, media_type="model/gltf-binary", headers={"Cache-Control": "no-cache"})

    @app.get("/data/{dataset_id}/imagery/{flavor}/{level}/{tile_x}/{tile_y}.png", tags=["data"])
    def imagery_tile(dataset_id: str, flavor: str, level: int, tile_x: int, tile_y: int) -> FileResponse:
        if flavor not in {"tiles", "thermal"}:
            raise HTTPException(status_code=404, detail="Слой изображения не найден")
        profile = catalog.get(dataset_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="Набор не найден")
        dataset_root = catalog.output_dir(dataset_id)
        static_tile = dataset_root / "imagery" / flavor / str(level) / str(tile_x) / f"{tile_y}.png"
        headers = {"Cache-Control": "public, max-age=3600"}
        if static_tile.is_file():
            return FileResponse(static_tile, media_type="image/png", headers=headers)
        style = "natural" if flavor == "tiles" else "thermal"
        try:
            count = 1 << level
            if level < 0 or level > max_tile_level(profile) or not (0 <= tile_x < count and 0 <= tile_y < count):
                raise ValueError("Недопустимые координаты тайла")
            cached = dataset_root / "imagery" / "hires" / style / str(level) / str(tile_x) / f"{tile_y}.png"
            if not cached.is_file():
                render_imagery_tile(profile, style, level, tile_x, tile_y, cached)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=500, detail=f"Не удалось построить тайл высокого разрешения: {error}") from error
        return FileResponse(cached, media_type="image/png", headers=headers)

    # API routes above take precedence over the static data and frontend mounts.
    app.mount("/data", StaticFiles(directory=generated), name="data")
    app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app

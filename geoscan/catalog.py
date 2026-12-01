from __future__ import annotations

import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .processing import build_dataset
from .tiff import RasterProfile, inspect_raster

MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024


def slugify(value: str) -> str:
    value = value.lower().replace("ё", "е")
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value[:60] or "dataset"


class Catalog:
    def __init__(self, source_root: Path, generated_root: Path):
        self.source_root = source_root.resolve()
        self.generated_root = generated_root.resolve()
        self.upload_root = self.generated_root / "uploads"
        self.generated_root.mkdir(parents=True, exist_ok=True)
        self.upload_root.mkdir(parents=True, exist_ok=True)
        self._profiles: dict[str, RasterProfile] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="geoscan")
        self.scan()

    def scan(self) -> None:
        roots = (self.source_root, self.upload_root)
        files = sorted(
            {
                path.resolve()
                for root in roots
                if root.is_dir()
                for path in root.rglob("*")
                if path.is_file() and path.suffix.lower() in {".tif", ".tiff"}
            },
            key=lambda path: str(path).lower(),
        )
        with self._lock:
            for path in files:
                try:
                    base = slugify(path.stem)
                    dataset_id = base
                    suffix = 2
                    while dataset_id in self._profiles and Path(self._profiles[dataset_id].source) != path:
                        dataset_id = f"{base}-{suffix}"
                        suffix += 1
                    profile = inspect_raster(path, dataset_id)
                    generated_metadata = self.generated_root / dataset_id / "dataset.json"
                    if generated_metadata.is_file():
                        try:
                            import json
                            metadata = json.loads(generated_metadata.read_text(encoding="utf-8"))
                            profile.preview_url = metadata.get("previewUrl")
                            profile.tileset_url = metadata.get("tilesetUrl")
                        except (OSError, ValueError):
                            pass
                    self._profiles[dataset_id] = profile
                except Exception as error:
                    dataset_id = slugify(path.stem)
                    self._profiles[dataset_id] = RasterProfile(
                        id=dataset_id,
                        name=path.stem,
                        source=str(path),
                        width=0,
                        height=0,
                        bands=0,
                        bits_per_sample=[],
                        sample_format=[],
                        compression=0,
                        tiled=False,
                        tile_size=None,
                        crs=None,
                        crs_name=None,
                        bounds_native=None,
                        bounds=None,
                        pixel_size=None,
                        nodata=None,
                        extra_samples=[],
                        kind="unknown",
                        status="invalid",
                        message=str(error),
                        valid_percent=None,
                        statistics=None,
                        has_overviews=False,
                    )

    def ids(self) -> list[str]:
        with self._lock:
            return sorted(self._profiles)

    def get(self, dataset_id: str) -> RasterProfile | None:
        with self._lock:
            return self._profiles.get(dataset_id)

    def output_dir(self, dataset_id: str) -> Path:
        return self.generated_root / dataset_id

    def job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._jobs[job_id]) if job_id in self._jobs else None

    def current_job(self, dataset_id: str) -> dict[str, Any] | None:
        with self._lock:
            for job in self._jobs.values():
                if job["datasetId"] == dataset_id and job["status"] in {"queued", "running"}:
                    return dict(job)
        return None

    def _set_job(self, job_id: str, **updates: Any) -> None:
        with self._lock:
            self._jobs[job_id].update(updates)

    def start(self, dataset_id: str) -> dict[str, Any]:
        with self._lock:
            profile = self._profiles.get(dataset_id)
            if profile is None:
                raise KeyError(dataset_id)
            for existing in self._jobs.values():
                if existing["datasetId"] == dataset_id and existing["status"] in {"queued", "running"}:
                    return dict(existing)
            job_id = uuid.uuid4().hex
            job = {
                "id": job_id,
                "datasetId": dataset_id,
                "status": "queued",
                "percent": 0,
                "message": "Ожидает обработки",
                "error": None,
                "startedAt": datetime.now(timezone.utc).isoformat(),
                "finishedAt": None,
            }
            self._jobs[job_id] = job
        self._executor.submit(self._run, job_id, profile)
        return dict(job)

    def _run(self, job_id: str, profile: RasterProfile) -> None:
        self._set_job(job_id, status="running", message="Запущена обработка")
        original_status = profile.status
        profile.status = "processing"

        def progress(status: str, percent: int, message: str | None) -> None:
            self._set_job(job_id, status="running" if status != "done" else "done", percent=percent, message=message or status)

        try:
            result = build_dataset(profile, self.generated_root, progress)
            final_status = original_status if original_status in {"invalid", "needs_review"} else "ready"
            profile.status = final_status
            profile.message = result.get("message")
            profile.preview_url = result.get("previewUrl")
            profile.tileset_url = result.get("tilesetUrl")
            result["status"] = final_status
            if final_status != "ready":
                result["message"] = profile.message
            self._set_job(job_id, status="done", percent=100, message="Готово", result=result, finishedAt=datetime.now(timezone.utc).isoformat())
        except Exception as error:
            profile.status = "error"
            profile.message = str(error)
            self._set_job(job_id, status="error", message="Ошибка обработки", error=str(error), finishedAt=datetime.now(timezone.utc).isoformat())

    def upload(self, filename: str, stream, size: int) -> RasterProfile:
        if size <= 0:
            raise ValueError("Для потоковой загрузки требуется Content-Length")
        destination = self._allocate_upload_path(filename, size)
        with destination.open("wb") as output:
            remaining = size
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Поток загрузки оборвался")
                output.write(chunk)
                remaining -= len(chunk)
        profile = self._register_upload(destination)
        return profile

    def _allocate_upload_path(self, filename: str, size: int | None) -> Path:
        if size is not None and (size <= 0 or size > MAX_UPLOAD_BYTES):
            raise ValueError("Размер загрузки должен быть от 1 байта до 2 ГБ")
        extension = Path(filename).suffix.lower()
        if extension not in {".tif", ".tiff"}:
            raise ValueError("Поддерживаются только .tif и .tiff")
        base = slugify(Path(filename).stem)
        destination = self.upload_root / f"{base}{extension}"
        counter = 2
        while destination.exists():
            destination = self.upload_root / f"{base}-{counter}{extension}"
            counter += 1
        return destination

    def _register_upload(self, destination: Path) -> RasterProfile:
        try:
            base = slugify(destination.stem)
            dataset_id = base
            suffix = 2
            with self._lock:
                while dataset_id in self._profiles and Path(self._profiles[dataset_id].source).resolve() != destination.resolve():
                    dataset_id = f"{base}-{suffix}"
                    suffix += 1
            profile = inspect_raster(destination, dataset_id)
        except Exception:
            destination.unlink(missing_ok=True)
            raise
        with self._lock:
            self._profiles[profile.id] = profile
        return profile

    async def upload_async(self, filename: str, request, size: int | None) -> RasterProfile:
        destination = self._allocate_upload_path(filename, size)
        written = 0
        try:
            with destination.open("wb") as output:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise ValueError("Размер загрузки должен быть не больше 2 ГБ")
                    output.write(chunk)
            if size is not None and written != size:
                raise ValueError("Поток загрузки оборвался")
            return self._register_upload(destination)
        except Exception:
            destination.unlink(missing_ok=True)
            raise

    @staticmethod
    def public_profile(profile: RasterProfile) -> dict[str, Any]:
        data = profile.public()
        data.pop("source", None)
        data["previewUrl"] = profile.preview_url
        data["tilesetUrl"] = profile.tileset_url
        data["imageUrl"] = profile.preview_url
        data["imageryUrl"] = f"/data/{profile.id}/imagery/tiles/{{z}}/{{x}}/{{y}}.png" if profile.preview_url else None
        return data

    def datasets(self) -> list[dict[str, Any]]:
        result = []
        with self._lock:
            profiles = list(self._profiles.values())
        for profile in sorted(profiles, key=lambda item: item.name.lower()):
            data = self.public_profile(profile)
            data["generated"] = self.output_dir(profile.id).is_dir()
            data["currentJob"] = self.current_job(profile.id)
            result.append(data)
        return result

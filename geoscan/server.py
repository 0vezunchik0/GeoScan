from __future__ import annotations

import json
import mimetypes
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .catalog import Catalog, discover_source_root
from .processing import max_tile_level, render_imagery_tile, render_preview, render_style_preview


class GeoScanServer(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    server: GeoScanServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return

    @property
    def catalog(self) -> Catalog:
        return self.server.catalog  # type: ignore[attr-defined]

    @property
    def frontend(self) -> Path:
        return self.server.frontend  # type: ignore[attr-defined]

    def _send_json(self, payload: object, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _send_bytes(self, data: bytes, content_type: str, status: int = 200, cache: str = "no-cache") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_file(self, path: Path, content_type: str | None = None) -> None:
        if not path.is_file():
            self._send_json({"error": "Файл не найден"}, 404)
            return
        content_type = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    self.wfile.write(chunk)

    def _error(self, status: int, message: str) -> None:
        self._send_json({"error": message}, status)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path in {"/health", "/healthz"}:
                self._send_json({"status": "ok"})
                return
            if path == "/api/datasets":
                self._send_json({"datasets": self.catalog.datasets()})
                return
            if path.startswith("/api/jobs/"):
                job = self.catalog.job(path.removeprefix("/api/jobs/"))
                self._send_json(job or {"error": "Задача не найдена"}, 200 if job else 404)
                return
            if path.startswith("/api/datasets/"):
                dataset_id = path.removeprefix("/api/datasets/").strip("/")
                profile = self.catalog.get(dataset_id)
                if profile is None:
                    self._error(404, "Набор не найден")
                    return
                self._send_json(self.catalog.public_profile(profile))
                return
            if path.startswith("/data/"):
                relative = path.removeprefix("/data/")
                parts = relative.split("/")
                dataset_id = parts[0] if parts else ""
                if not dataset_id or self.catalog.get(dataset_id) is None:
                    self._error(404, "Набор не найден")
                    return
                if len(parts) == 2 and parts[1] == "preview.png":
                    target = self.catalog.output_dir(dataset_id) / "preview.png"
                    if not target.is_file():
                        try:
                            render_preview(self.catalog.get(dataset_id), target)
                        except Exception as error:
                            self._error(500, f"Не удалось создать предпросмотр: {error}")
                            return
                    self._send_file(target, "image/png")
                    return
                if len(parts) == 3 and parts[1] == "style" and parts[2].endswith(".png"):
                    profile = self.catalog.get(dataset_id)
                    style = parts[2][:-4]
                    target = self.catalog.output_dir(dataset_id) / "styles" / f"{style}.png"
                    if not target.is_file():
                        try:
                            render_style_preview(profile, style, target)
                        except ValueError as error:
                            self._error(400, str(error))
                            return
                    self._send_file(target, "image/png")
                    return
                if len(parts) == 6 and parts[1] == "imagery" and parts[2] in {"tiles", "thermal"} and parts[5].endswith(".png"):
                    flavor = parts[2]
                    try:
                        level, tile_x, tile_y = int(parts[3]), int(parts[4]), int(parts[5][:-4])
                    except ValueError:
                        self._error(400, "Некорректные координаты тайла")
                        return
                    profile = self.catalog.get(dataset_id)
                    dataset_root = self.catalog.output_dir(dataset_id)
                    static_tile = dataset_root / "imagery" / flavor / str(level) / str(tile_x) / f"{tile_y}.png"
                    if static_tile.is_file():
                        self._send_file(static_tile, "image/png")
                        return
                    style = "natural" if flavor == "tiles" else "thermal"
                    try:
                        count = 1 << level
                        if level < 0 or level > max_tile_level(profile) or not (0 <= tile_x < count and 0 <= tile_y < count):
                            raise ValueError("Недопустимые координаты тайла")
                        cached = dataset_root / "imagery" / "hires" / style / str(level) / str(tile_x) / f"{tile_y}.png"
                        if not cached.is_file():
                            render_imagery_tile(profile, style, level, tile_x, tile_y, cached)
                    except ValueError as error:
                        self._error(404, str(error))
                        return
                    except Exception as error:
                        self._error(500, f"Не удалось построить тайл высокого разрешения: {error}")
                        return
                    self._send_file(cached, "image/png")
                    return
                target = self.catalog.output_dir(dataset_id).joinpath(*parts[1:])
                try:
                    target.resolve().relative_to(self.catalog.output_dir(dataset_id).resolve())
                except ValueError:
                    self._error(403, "Запрещённый путь")
                    return
                if target.suffix == ".glb":
                    self._send_file(target, "model/gltf-binary")
                elif target.suffix == ".json":
                    self._send_file(target, "application/json; charset=utf-8")
                elif target.suffix == ".png":
                    self._send_file(target, "image/png")
                else:
                    self._send_file(target)
                return
            if path == "/" or path == "/index.html":
                self._send_file(self.frontend / "index.html", "text/html; charset=utf-8")
                return
            if path.startswith("/"):
                target = self.frontend / path.lstrip("/")
                try:
                    target.resolve().relative_to(self.frontend.resolve())
                except ValueError:
                    self._error(403, "Запрещённый путь")
                    return
                self._send_file(target)
                return
            self._error(404, "Маршрут не найден")
        except BrokenPipeError:
            return
        except Exception as error:
            self._error(500, str(error))

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path == "/api/upload":
                filename = self.headers.get("X-Filename", "upload.tif")
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    size = 0
                profile = self.catalog.upload(filename, self.rfile, size)
                self._send_json({"dataset": self.catalog.public_profile(profile), "job": self.catalog.start(profile.id)}, 201)
                return
            if path.startswith("/api/datasets/") and path.endswith("/process"):
                dataset_id = path.removeprefix("/api/datasets/").removesuffix("/process").strip("/")
                self._send_json(self.catalog.start(dataset_id), 202)
                return
            self._error(404, "Маршрут не найден")
        except KeyError:
            self._error(404, "Набор не найден")
        except ValueError as error:
            self._error(400, str(error))
        except Exception as error:
            self._error(500, str(error))


def create_server(root: Path, host: str = "127.0.0.1", port: int = 8000) -> GeoScanServer:
    root = root.resolve()
    source_root = discover_source_root(root)
    generated_root = root / "generated"
    frontend = root / "frontend" / "dist"
    if not (frontend / "index.html").is_file():
        frontend = root / "frontend"
    catalog = Catalog(source_root, generated_root)
    server = GeoScanServer((host, port), Handler)
    server.catalog = catalog  # type: ignore[attr-defined]
    server.frontend = frontend  # type: ignore[attr-defined]
    return server

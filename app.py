from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from geoscan.fastapi_app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="GeoScan GeoTIFF viewer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    app = create_app(root)
    print(f"GeoScan запущен: http://{args.host}:{args.port}", flush=True)
    print(f"Найдено наборов: {len(app.state.catalog.ids())}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

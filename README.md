

## Возможности

- профилирование TIFF и GeoTIFF без загрузки исходных файлов в браузер;
- классификация DEM, обычных изображений, тепловых и мультиспектральных растров;
- чтение размеров, каналов, разрядности, CRS, границ, NoData, статистики и признака overviews;
- PNG-предпросмотр и XYZ-пирамида тайлов: уровни 0–3 собираются заранее, уровни 4–7 строятся по запросу из окон исходного TIFF;
- встроенное чтение TIFF (LZW, Deflate, PackBits, без сжатия) и внутренних overview-уровней без ImageMagick и GDAL;
- два уровня GLB (детальный 513×513 и удалённый 65×65) и `tileset.json` для цифровых моделей рельефа;
- локальный CesiumJS bundle без зависимости от CDN;
- потоковая загрузка `.tif` и `.tiff` с фоновой обработкой и прогрессом;
- тепловая цветовая схема для DEM и thermal-данных;
- диагностические статусы `invalid` и `needs_review` для проблемных файлов;
- OpenAPI-схема FastAPI по адресу `/docs`.

Исходные TIFF не изменяются. Производные файлы создаются в `generated/`.

## Требования

Для запуска без Docker нужны Python 3.11+ и Node.js 22+ с npm. Python-зависимости описаны в `requirements.txt`, frontend-зависимости — в `frontend/package-lock.json`.

## Быстрый запуск через Docker

```bash
cd GeoScan
docker compose up --build
```

Откройте `http://127.0.0.1:8000`. Docker Compose монтирует `MyTest/` в режиме только чтения и сохраняет производные данные в `generated/`. По умолчанию контейнер использует UID/GID 1000. Для другой учётной записи задайте `GEOSCAN_UID` и `GEOSCAN_GID`.

Остановка выполняется командой `docker compose down`.

Каталог данных определяется автоматически (`MyTest/`, затем `tiff/` и `data/`). Другой каталог можно задать переменной окружения `GEOSCAN_DATA_DIR`.

## Локальный запуск

```bash
cd GeoScan
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cd frontend && npm ci && npm run typecheck && npm run build
cd ..
.venv/bin/python app.py --host 127.0.0.1 --port 8000
```

На Windows используйте соответствующие команды активации виртуального окружения. Если frontend не собран, сервер раздаёт исходную страницу, но для следует использовать production-сборку `frontend/dist`.


## Структура

```text
GeoScan/
  app.py                         запуск Uvicorn/FastAPI
  geoscan/fastapi_app.py        HTTP API и раздача статики
  geoscan/tiff.py               TIFF/GeoTIFF-профилирование
  geoscan/raster.py             декодирование TIFF, preview, тайлы и height grid
  geoscan/catalog.py            каталог и фоновые задачи
  geoscan/processing.py         сборка продуктов обработки
  geoscan/glb.py                генератор GLB и 3D Tiles
  frontend/src/                 React + TypeScript + CesiumJS
  frontend/dist/                production-сборка клиента
  MyTest/                       предоставленный датасет
  generated/                    производные runtime-файлы
  Dockerfile                    multi-stage образ
  docker-compose.yml            командный запуск
```

## API

```text
GET  /health
GET  /healthz
GET  /api/datasets
GET  /api/datasets/{id}
POST /api/datasets/{id}/process
GET  /api/jobs/{job_id}
POST /api/upload
GET  /data/{id}/preview.png
GET  /data/{id}/style/{style}.png
GET  /data/{id}/imagery/tiles/{z}/{x}/{y}.png
GET  /data/{id}/imagery/thermal/{z}/{x}/{y}.png
GET  /data/{id}/terrain/tileset.json
GET  /data/{id}/terrain/tiles/{tile}.glb
```

`POST /api/upload` принимает тело файла как `application/octet-stream`, имя передаётся в заголовке `X-Filename`. Полная интерактивная схема доступна в FastAPI Swagger UI по адресу `/docs`.

## Ограничения

- точная перепроекция произвольных CRS требует GDAL/PROJ. Встроенный преобразователь поддерживает WGS84, Web Mercator, UTM всех зон, MGI Balkans zone 6 и Transverse Mercator, описанный в GeoKeys;
- низкие уровни пирамиды (0–3) строятся из быстрого предпросмотра; уровни 4–7 собираются из окон исходного растра по запросу и кэшируются в `generated/{id}/imagery/hires/{style}/...`, поэтому первый показ нового участка может занять несколько секунд;
- мультиспектральные каналы классифицируются, но отдельные NDVI/NDRE-индексы пока не вычисляются;
- DEM-геометрия создаётся как демонстрационный GLB: детальный уровень 513×513 и удалённый LOD 65×65.

# Архитектура GeoScan

## Цель

Показывать неоднородные GeoTIFF в браузере без передачи исходного файла целиком клиенту. Сервер профилирует и преобразует данные, а браузер получает компактные производные продукты.

## Поток данных

```text
GeoTIFF
  ↓
TIFF/GeoTIFF profile
  ↓
классификация DEM / imagery / thermal / multispectral
  ↓
FastAPI каталог
  ↓
фоновая обработка
  ├─ PNG preview + image pyramid
  └─ GLB + 3D Tiles для DEM
  ↓
React + CesiumJS
```

## Backend

`geoscan/tiff.py` потоково читает первый IFD, базовые GeoTIFF tags, GeoKeyDirectory, affine transform, NoData и статистику из `.aux.xml`. Профиль содержит размеры, каналы, sample format, CRS, границы и статус качества.

`geoscan/catalog.py` сканирует `.tif` и `.tiff`, принимает потоковую загрузку, хранит профиль в памяти и запускает максимум две фоновые задачи через `ThreadPoolExecutor`. Стадии задачи передаются клиенту через `/api/jobs/{id}`.

`geoscan/processing.py` создаёт предпросмотр ImageMagick, строит тайлы 256×256 из предпросмотра и публикует staging-каталог атомарной заменой. Для DEM извлекается сетка 65×65 и строятся низкий и полный уровни GLB.

`geoscan/glb.py` генерирует glTF 2.0 binary с локальными ECEF-позициями, индексами треугольников и цветами вершин. `tileset.json` подключает оба уровня к Cesium 3D Tiles.

`geoscan/fastapi_app.py` предоставляет REST API, OpenAPI/Swagger, healthcheck и StaticFiles для API, продуктов, локального Cesium bundle и production frontend.

## Frontend

Клиент собран на React 19, TypeScript и Vite. CesiumJS 1.147 устанавливается npm-пакетом и копируется в `frontend/dist/cesium`, поэтому карта не зависит от CDN и внешней сети.

`CesiumMap` создаёт Viewer с локальным Natural Earth слоем, подключает preview через `SingleTileImageryProvider`, а DEM через `Cesium3DTileset`. Камера позиционируется по WGS84 bounds выбранного набора. Стиль и выбранный набор синхронизируются с каталогом.

## Docker

`Dockerfile` использует multi-stage сборку. Первый stage устанавливает npm-зависимости и собирает Vite bundle. Второй stage устанавливает Python, FastAPI, Uvicorn и ImageMagick. `docker-compose.yml` монтирует TIFF read-only, сохраняет `generated/`, публикует порт 8000 и выполняет healthcheck.

## Производительность и целостность

- исходные файлы не читаются браузером и не копируются в результат;
- preview ограничен размером, удобным для первого отображения;
- обработка выполняется вне event loop FastAPI в пуле потоков;
- результаты пишутся во временный staging-каталог и публикуются одной заменой;
- загрузка ограничена 2 ГБ и выполняется чанками по 1 МБ;
- invalid-файлы получают диагностический статус и не превращаются в рельеф;
- локальный Cesium bundle исключает сетевую задержку и отказ CDN.

## Дальнейшее развитие

Для промышленного контура можно добавить GDAL/PROJ, COG/overviews, полноценную WMTS/XYZ-пирамиду, Redis/Celery для очереди и S3-compatible storage. Эти компоненты не требуются для демонстрации текущего набора.

# GeoScan

GeoScan — приложение для браузерной визуализации GeoTIFF в CesiumJS. Оно сканирует предоставленный набор растров, показывает метаданные и строит производные продукты для быстрой работы карты. Сервер работает на FastAPI, клиент собран на React, TypeScript, Vite и локальном CesiumJS.

## Возможности

- профилирование TIFF и GeoTIFF без загрузки исходных файлов в браузер;
- классификация DEM, обычных изображений, тепловых и мультиспектральных растров;
- чтение размеров, каналов, разрядности, CRS, границ, NoData, статистики и признака overviews;
- PNG-предпросмотр и XYZ-подобная пирамида тайлов из предпросмотра;
- два уровня GLB и `tileset.json` для цифровых моделей рельефа;
- локальный CesiumJS bundle без зависимости от CDN;
- потоковая загрузка `.tif` и `.tiff` с фоновой обработкой и прогрессом;
- тепловая цветовая схема для DEM и thermal-данных;
- диагностические статусы `invalid` и `needs_review` для проблемных файлов;
- OpenAPI-схема FastAPI по адресу `/docs`.

Исходные TIFF не изменяются. Производные файлы создаются в `generated/`.

## Требования

Для запуска без Docker нужны Python 3.11+, ImageMagick и Node.js 22+ с npm. Python-зависимости описаны в `requirements.txt`, frontend-зависимости — в `frontend/package-lock.json`.

## Быстрый запуск через Docker

```bash
cd GeoScan
docker compose up --build
```

Откройте `http://127.0.0.1:8000`. Docker Compose монтирует `tiff/` в режиме только чтения и сохраняет производные данные в `generated/`. По умолчанию контейнер использует UID/GID 1000. Для другой учётной записи задайте `GEOSCAN_UID` и `GEOSCAN_GID`.

Остановка выполняется командой `docker compose down`.

## Локальный запуск

```bash
cd GeoScan
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cd frontend && npm ci && npm run typecheck && npm run build
cd ..
.venv/bin/python app.py --host 127.0.0.1 --port 8000
```

На Windows используйте соответствующие команды активации виртуального окружения. Если frontend не собран, сервер раздаёт исходную страницу, но для демонстрации следует использовать production-сборку `frontend/dist`.

## Сценарий демонстрации

1. Откройте каталог и выберите `111.tif`.
2. Нажмите «Подготовить слой» и дождитесь завершения фоновой задачи.
3. Проверьте карточку CRS, размера, каналов, NoData и overviews.
4. Покажите рельеф в Cesium и переключитесь на другие изображения.
5. Выберите `Thermal_Gray.tif` и примените тепловую цветовую схему.
6. Выберите `Micasence_REDEDGE.tif` или `Sequoia_Sample_GEOTIFF_01.tif` для демонстрации мультиспектрального профиля.
7. Выберите Magadan DEM и покажите сообщение о нулевом количестве валидных значений.
8. Загрузите дополнительный TIFF кнопкой «Добавить GeoTIFF».

## Структура

```text
GeoScan/
  app.py                         запуск Uvicorn/FastAPI
  geoscan/fastapi_app.py        HTTP API и раздача статики
  geoscan/tiff.py               TIFF/GeoTIFF-профилирование
  geoscan/catalog.py            каталог и фоновые задачи
  geoscan/processing.py         preview, тайлы и продукты обработки
  geoscan/glb.py                генератор GLB и 3D Tiles
  frontend/src/                 React + TypeScript + CesiumJS
  frontend/dist/                production-сборка клиента
  tiff/                         предоставленный датасет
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
GET  /data/{id}/terrain/tileset.json
GET  /data/{id}/terrain/tiles/{tile}.glb
```

`POST /api/upload` принимает тело файла как `application/octet-stream`, имя передаётся в заголовке `X-Filename`. Полная интерактивная схема доступна в FastAPI Swagger UI по адресу `/docs`.

## Ограничения

- точная перепроекция произвольных CRS требует GDAL/PROJ. Встроенный профилировщик преобразует WGS84, UTM 12N и используемый датасетом MGI Balkans zone 6;
- image pyramid строится из быстрого предпросмотра, поэтому она не заменяет production COG/WMTS-пайплайн с чтением окон исходного растра;
- мультиспектральные каналы классифицируются, но отдельные NDVI/NDRE-индексы пока не вычисляются;
- DEM-геометрия создаётся как демонстрационный GLB с сеткой 65×65 и двумя уровнями детализации.

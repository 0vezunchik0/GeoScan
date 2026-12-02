# Прогресс разработки

## Готово

- [x] Проанализирован технический документ и 10 реальных TIFF-файлов.
- [x] Реализован чистый Python TIFF/GeoTIFF-профилировщик.
- [x] Определяются размеры, каналы, sample format, CRS, границы, NoData, статистика и overviews.
- [x] Реализована классификация elevation, imagery, thermal, multispectral и scalar.
- [x] Magadan DEM с 0% валидных значений получает статус `invalid`.
- [x] Реализованы каталог, потоковая загрузка `.tif`/`.tiff` и фоновые задачи с прогрессом.
- [x] Реализовано встроенное декодирование TIFF (tiles/strips, LZW, Deflate, PackBits, uint/int/float, overview-уровни) без ImageMagick и GDAL.
- [x] Каталог автоматически находит `MyTest/`, дедуплицирует одинаковые файлы и поддерживает `GEOSCAN_DATA_DIR`.
- [x] Реализованы PNG preview, thermal-стиль и image pyramid.
- [x] Реализованы GLB и `tileset.json` для DEM.
- [x] Backend переведён на FastAPI/Uvicorn с OpenAPI и healthcheck.
- [x] Frontend переведён на React 19, TypeScript, Vite и локальный CesiumJS 1.147.
- [x] Добавлены Dockerfile multi-stage, Docker Compose и Makefile.
- [x] Проверены HTTP API, локальные Cesium assets, preview, image tile, thermal image, GLB и tileset.
- [x] Docker smoke-test пройден: контейнер `healthy`, `/health` и все ключевые ресурсы отвечают `200`.
- [x] Browser smoke-test пройден в Chromium: 12 карточек, `canvas=1`, `.cesium-viewer=1`, локальный Cesium online, ошибок запросов нет.
- [x] Проверены переключение thermal-слоя, диагностика invalid Magadan DEM и upload с обработкой до `done: 100%`.
- [x] Проверено, что upload файла с занятым именем получает новый ID, а исходный TIFF не изменяется.

## Известные ограничения

- точная перепроекция произвольных CRS требует GDAL/PROJ;
- image pyramid строится из preview, а не из полноразмерных окон исходного COG;
- отдельные NDVI/NDRE-индексы не входят в текущий демонстрационный срез;
- визуальный smoke-test зависит от доступности WebGL в окружении браузера.

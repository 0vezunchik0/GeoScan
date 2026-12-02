# Тестирование GeoScan

Проверки выполняются из каталога `GeoScan`.

## Статические проверки

```bash
python -m compileall -q app.py geoscan
cd frontend
npm run typecheck
npm run build
```

Последний прогон дал успешные результаты для Python, TypeScript и production-сборки Vite.

Финальный прогон 1 декабря 2026 года также подтвердил отсутствие ошибок компиляции и проблем форматирования (`git diff --check`).

## Проверки реального датасета

Каталог обнаруживает 12 TIFF-файлов: 10 в `MyTest/tiff/`, тестовый экспорт в корне `MyTest/` и загруженный через интерфейс `aicadgis-hybrid-dem-dem` в `generated/uploads/`. Копии с одинаковым SHA-256 дедуплицируются. Классификация: 5 elevation, 4 imagery, 1 thermal и 2 multispectral. Для Magadan DEM проверяется статус `invalid` с сообщением о 0% валидных значений.

## Проверки продуктов

Для `111.tif` проверены следующие продукты

```text
generated/111/preview.png
generated/111/imagery/tiles/0/0/0.png
generated/111/imagery/hires/natural/4/<x>/<y>.png   (после первого запроса)
generated/111/terrain/tiles/r-low.glb
generated/111/terrain/tiles/r.glb
generated/111/terrain/tileset.json
```

GLB начинается с заголовка glTF 2.0, содержит JSON и BIN chunks. Детальный `r.glb` содержит сетку 513×513 (66 049 вершин, uint32-индексы), `r-low.glb` — удалённый LOD 65×65. PNG создаются встроенным encoder'ом: проверяются сигнатура, IHDR, zlib-поток и ненулевой размер. Для не-DEM наборов проверяется наличие `imagery/thermal/0/0/0.png`; для `111`, `15-10-cir` и `3bands` метаданные содержат `imageryMaxLevel` 4, 6 и 6 соответственно.

## HTTP smoke-test

Запустите сервер и выполните

```bash
python app.py --host 127.0.0.1 --port 8000
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/api/datasets
curl -fsS http://127.0.0.1:8000/data/111/preview.png -o /tmp/geoscan-preview.png
curl -fsS http://127.0.0.1:8000/data/111/terrain/tileset.json
```

Ожидается HTTP 200, статус `ok`, каталог из 12 наборов и корректные PNG/JSON. Для новой задачи используйте `POST /api/datasets/111/process`, затем опрашивайте `GET /api/jobs/{job_id}` до `done`. Предпросмотр и thermal-стиль генерируются по запросу, поэтому доступны ещё до запуска полной обработки.

## Docker smoke-test

```bash
docker compose up --build -d
docker compose ps
curl -fsS http://127.0.0.1:8000/health
docker compose down
```

Healthcheck контейнера должен перейти в `healthy`. В ходе проверки также должны быть доступны `/cesium/Cesium.js`, `/cesium/Assets/Textures/NaturalEarthII/tilemapresource.xml` и production `index.html`.

Фактический результат финального прогона: контейнер `healthy`, каталог содержит 12 наборов, все перечисленные ресурсы возвращают HTTP 200.

## Браузерный сценарий

В браузере проверьте

- наличие canvas Cesium и ненулевой размер `.cesium-viewer`;
- видимость базовой карты и слоя выбранного GeoTIFF;
- переключение карточек каталога и позиционирование камеры по bounds;
- запуск обработки DEM и появление рельефа;
- тепловую цветовую схему;
- загрузку дополнительного TIFF;
- отображение диагностического сообщения для invalid-набора.

Среда без WebGL должна показывать понятное сообщение в интерфейсе. Полноценный рендер Cesium требует WebGL 1/2.

Фактический Chromium smoke-test подтвердил `canvas=1`, `.cesium-viewer=1`, статус `CesiumJS · локальный bundle`, 12 карточек каталога, рабочий thermal-контроль и диагностическое сообщение Magadan DEM. Для всех наборов центр WGS84 bounds совпал с центром видимой области карты. Console errors, failed requests и HTTP-ошибки отсутствовали.

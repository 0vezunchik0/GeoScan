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

Каталог обнаруживает 10 TIFF-файлов и классифицирует их как 4 elevation, 3 imagery, 1 thermal и 2 multispectral. Для Magadan DEM проверяется статус `invalid` с сообщением о 0% валидных значений.

## Проверки продуктов

Для `111.tif` проверены следующие продукты

```text
generated/111/preview.png
generated/111/imagery/tiles/0/0/0.png
generated/111/terrain/tiles/r-low.glb
generated/111/terrain/tiles/r.glb
generated/111/terrain/tileset.json
```

GLB начинается с заголовка glTF 2.0, содержит JSON и BIN chunks. PNG-файлы проходят проверку ImageMagick.

## HTTP smoke-test

Запустите сервер и выполните

```bash
python app.py --host 127.0.0.1 --port 8000
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/api/datasets
curl -fsS http://127.0.0.1:8000/data/111/preview.png -o /tmp/geoscan-preview.png
curl -fsS http://127.0.0.1:8000/data/111/terrain/tileset.json
```

Ожидается HTTP 200, статус `ok`, каталог из 10 наборов и корректные PNG/JSON. Для новой задачи используйте `POST /api/datasets/111/process`, затем опрашивайте `GET /api/jobs/{job_id}` до `done`.

## Docker smoke-test

```bash
docker compose up --build -d
docker compose ps
curl -fsS http://127.0.0.1:8000/health
docker compose down
```

Healthcheck контейнера должен перейти в `healthy`. В ходе проверки также должны быть доступны `/cesium/Cesium.js`, `/cesium/Assets/Textures/NaturalEarthII/tilemapresource.xml` и production `index.html`.

Фактический результат финального прогона: контейнер `healthy`, каталог содержит 10 наборов, все перечисленные ресурсы возвращают HTTP 200.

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

Фактический Chromium smoke-test подтвердил `canvas=1`, `.cesium-viewer=1`, статус `CesiumJS · локальный bundle`, 10 карточек каталога, рабочий thermal-контроль и диагностическое сообщение Magadan DEM. Console errors, failed requests и HTTP-ошибки отсутствовали.

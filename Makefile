.PHONY: install frontend-build run docker-build docker-up test smoke

install:
	cd frontend && npm ci

frontend-build:
	cd frontend && npm run typecheck && npm run build

run: frontend-build
	python app.py --host 127.0.0.1 --port 8000

docker-build:
	docker compose build

docker-up:
	docker compose up --build

test: frontend-build
	python -m compileall -q app.py geoscan
	cd frontend && npm run typecheck

smoke:
	python -c "import json, urllib.request; data=json.load(urllib.request.urlopen('http://127.0.0.1:8000/api/datasets')); assert len(data['datasets']) >= 1; print('datasets:', len(data['datasets']))"

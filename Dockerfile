FROM node:22-bookworm AS frontend-build

WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run typecheck && npm run build

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends imagemagick libtiff-tools ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app.py ./
COPY geoscan/ ./geoscan/
COPY --from=frontend-build /build/frontend/dist ./frontend/dist/

# Datasets and generated products are mounted by docker-compose. Keeping them
# outside the image avoids rebuilding a multi-gigabyte image for each code change.
RUN mkdir -p /app/tiff /app/generated

EXPOSE 8000
CMD ["python", "app.py", "--host", "0.0.0.0", "--port", "8000"]

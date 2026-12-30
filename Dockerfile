# Builds everything DocMind needs to run online into one image.

FROM node:24-slim AS page
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY rag_engine.py ./
COPY docmind/ docmind/
COPY --from=page /build/dist frontend/dist
RUN useradd --no-create-home app
USER app
# Updates the tables, then starts. If the database can't be reached, it stops here.
CMD python -m docmind.db && exec gunicorn "docmind.api:create_app()" \
    --bind "0.0.0.0:${PORT:-8000}" --workers 1 --threads 8 --timeout 120

FROM node:26-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS ui-build
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui ./
RUN npm run build

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY inbox_demo ./inbox_demo
COPY fixtures ./fixtures
COPY --from=ui-build /ui/dist ./ui/dist
RUN pip install --no-cache-dir -e .

# Non-root: uid 10001. /data в образе принадлежит appuser — при первом монте
# named volume (inbox-data:/data) права/владелец копируются из образа,
# поэтому свежий volume сразу доступен на запись. Существующий volume,
# созданный прежним root-образом, придётся один раз chown под 10001.
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --no-create-home appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /app /data
USER appuser

ENV HOOK_TOKEN=change-me
ENV DEMO_DB_PATH=/data/inbox.db
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)" || exit 1
CMD ["uvicorn", "inbox_demo.api:app", "--host", "0.0.0.0", "--port", "8080"]

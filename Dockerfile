FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY inbox_demo ./inbox_demo
COPY fixtures ./fixtures
RUN pip install --no-cache-dir -e .
ENV HOOK_TOKEN=change-me
ENV DEMO_DB_PATH=/data/inbox.db
EXPOSE 8080
CMD ["uvicorn", "inbox_demo.api:app", "--host", "0.0.0.0", "--port", "8080"]

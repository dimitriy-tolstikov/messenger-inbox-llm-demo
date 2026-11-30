FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY inbox_demo ./inbox_demo
RUN pip install --no-cache-dir -e .
ENV HOOK_TOKEN=change-me
EXPOSE 8080
CMD ["uvicorn", "inbox_demo.api:app", "--host", "0.0.0.0", "--port", "8080"]
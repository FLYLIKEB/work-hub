FROM python:3.11-slim
ENV PYTHONPATH=/app/src HUB_ROOT=/state PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt /app/requirements.txt
RUN pip install --disable-pip-version-check --no-cache-dir --require-hashes -r /app/requirements.txt
COPY src /app/src
WORKDIR /state
USER 65532:65532
CMD ["python","-m","hub.cli","serve","--port","8042"]

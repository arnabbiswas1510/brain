FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY client/ ./client/
RUN pip install --no-cache-dir --no-deps ./client

COPY *.py ./
COPY domains/ ./domains/
COPY journaling/ ./journaling/
RUN mkdir -p /app/data

ENV DATA_DIR=/app/data
ENV JOURNAL_DB_PATH=/app/data/journal/queue.sqlite3

EXPOSE 8086 8087 8447 8088 8448

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8086') + '/healthz', timeout=3).close()"

CMD ["python", "server.py", "--sse"]

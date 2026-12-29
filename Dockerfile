FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CARD_LIBRARY_DIR=/data/my_cards \
    CARD_READER_URL=http://192.168.4.59:8001 \
    CARD_GRADER_URL=http://192.168.4.213:8002

# libsane1 and sane-utils drive the card scanner over Wi-Fi (SANE's epsonds backend), so that the feeder
# can be started from the app wherever the app runs
RUN apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libgomp1 \
        libjpeg-turbo-progs \
        libsane1 \
        sane-utils \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir .

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/ping', timeout=3)" || exit 1

CMD ["sh", "-c", "exec card-grading-app --library \"$CARD_LIBRARY_DIR\" --host 0.0.0.0 --port 8765 --no_browser --url \"$CARD_READER_URL\" --grader-url \"$CARD_GRADER_URL\""]

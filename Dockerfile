FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TZ=Europe/Moscow PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# Чтение PDF и скриншотов: poppler (pdftotext/pdftoppm) и tesseract с русским языком
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*
# Браузер Chromium для автопроверки цен на сайтах (playwright ставит и системные библиотеки)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin pricewatch
WORKDIR /bot
COPY app ./app
COPY main.py .
RUN mkdir -p /bot/data && chown -R pricewatch:pricewatch /bot
USER pricewatch
VOLUME /bot/data
CMD ["python", "main.py"]

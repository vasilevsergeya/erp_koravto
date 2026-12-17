FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends openssl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
RUN apt-get update && apt-get install -y --no-install-recommends fonts-nanum tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus tesseract-ocr-spa tesseract-ocr-fra tesseract-ocr-por tesseract-ocr-deu tesseract-ocr-ita tesseract-ocr-kor tesseract-ocr-chi-sim tesseract-ocr-ara tesseract-ocr-ind tesseract-ocr-tur tesseract-ocr-pol && test -s /usr/share/fonts/truetype/nanum/NanumGothic.ttf && rm -rf /var/lib/apt/lists/*
# Deployment checkouts can contain owner-only files. Keep source owned by
# root and grant the runtime group read/traverse permission inside the image.
RUN groupadd --gid 10001 crm && useradd --uid 10001 --gid crm --create-home crm
COPY --chown=0:10001 . .
RUN chmod -R g+rX,g-w /app/app /app/alembic.ini
USER crm
EXPOSE 8000
CMD ["sh", "-c", "python -m app.migrate && exec python -m app.server"]

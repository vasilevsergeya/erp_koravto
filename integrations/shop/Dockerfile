FROM python:3.12-slim-bookworm
WORKDIR /app
RUN pip install --no-cache-dir 'fastapi>=0.115,<1' 'uvicorn>=0.30,<1' 'requests[socks]>=2.32.3,<3' 'beautifulsoup4>=4.12.3,<5'
COPY bridge.py fedex_etd.py order_rates.py .
RUN useradd --uid 10001 shop
USER shop
ENV PYTHONPATH=/provider/runtime PARTS_DB_PATH=/tmp/packing.sqlite PYTHONDONTWRITEBYTECODE=1
CMD ["uvicorn","bridge:app","--host","0.0.0.0","--port","8080","--no-access-log"]

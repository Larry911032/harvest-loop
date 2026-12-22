FROM python:3.13-slim
WORKDIR /srv
COPY pyproject.toml README.md ./
COPY harvestloop ./harvestloop
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir ".[image]" && useradd --create-home app && mkdir /data && chown app /data
USER app
ENV HARVEST_DB=/data/harvestloop.db
VOLUME /data
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uvicorn", "harvestloop.app:app", "--host", "0.0.0.0", "--port", "8000"]

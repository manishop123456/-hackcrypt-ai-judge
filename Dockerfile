FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 JUDGE_DATA_DIR=/var/lib/hackcrypt HOME=/tmp
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-impress libreoffice-calc fonts-liberation fonts-dejavu-core fonts-noto-core ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 judge && useradd --uid 10001 --gid judge --no-create-home judge \
    && install -d -m 0700 -o judge -g judge /var/lib/hackcrypt
WORKDIR /srv/judge
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app.py baseline.py calibration.py core.py deadline.py engine.py evidence.py intake.py judging.py migrations.py operations.py passwords.py pipeline.py reports.py resolution.py scheduler.py share.py slides.py tracks.py ./
COPY static/ ./static/
COPY cloud/ ./cloud/
USER 10001:10001
EXPOSE 8000
VOLUME ["/var/lib/hackcrypt"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).close()"]
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8000","--workers","1","--no-access-log"]


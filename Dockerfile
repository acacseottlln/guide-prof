FROM python:3.12-slim-bookworm
LABEL org.opencontainers.image.title="guide-prof"

RUN apt-get update && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b fontconfig \
      fonts-urw-base35 curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Polices libres (SIL OFL) depuis le dépôt officiel google/fonts
ARG GF=https://raw.githubusercontent.com/google/fonts/main/ofl
RUN mkdir -p /usr/share/fonts/truetype/guide && cd /usr/share/fonts/truetype/guide \
 && for f in ExtraLight Light Regular Italic Medium MediumItalic SemiBold SemiBoldItalic Bold; do \
      curl -fsSLO "$GF/barlow/Barlow-$f.ttf"; done \
 && for f in Medium SemiBold; do \
      curl -fsSLO "$GF/barlowcondensed/BarlowCondensed-$f.ttf"; \
      curl -fsSLO "$GF/firasanscondensed/FiraSansCondensed-$f.ttf"; done

# Polices sous licence éventuelles (DIN 2014…)
COPY fonts/ /usr/share/fonts/truetype/custom/
RUN fc-cache -f

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py auth.py generate.py import_outline.py sync_outline.py guide.yaml ./
COPY templates/ templates/
COPY assets/ assets/
COPY exemple/ exemple/

# Utilisateur non privilégié ; /data = cache du PDF (volume)
RUN useradd --system --uid 10001 --home /app guide && mkdir -p /data && chown guide /data
USER guide
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=4)"

# 1 processus (verrou de génération partagé), plusieurs fils ; génération ≈ 10 s
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", \
     "--timeout", "180", "--access-logfile", "-", "--no-control-socket", "app:app"]

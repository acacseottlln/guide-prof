"""Page web : téléchargement de la dernière version du Guide du professeur.

Le PDF est régénéré depuis Outline seulement si la collection a changé depuis
la dernière génération (ou si la mise en page a changé) ; sinon la copie en
cache est servie. Si Outline est injoignable, la dernière copie reste servie.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, render_template, send_file, send_from_directory

import generate

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR", "/data"))
PDF = DATA / "guide.pdf"
LIVRET = DATA / "livret.pdf"
META = DATA / "guide.json"
FONTS = Path("/usr/share/fonts/truetype/guide")
CHECK_EVERY = int(os.environ.get("OUTLINE_CHECK_SECONDS", "60"))
TZ = ZoneInfo("Europe/Brussels")

log = logging.getLogger("guide")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
for noisy in ("fontTools", "weasyprint"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

app = Flask(__name__, template_folder=str(ROOT / "templates" / "web"), static_folder=None)
_lock = threading.Lock()
_last_check = {"at": 0.0, "stamp": None}


def layout_hash() -> str:
    """Empreinte de la mise en page : un changement de CSS/gabarit force une régénération."""
    h = hashlib.sha256()
    for p in sorted([ROOT / "guide.yaml", ROOT / "generate.py",
                     *(ROOT / "templates").glob("*.*"), *(ROOT / "assets").glob("*")]):
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


LAYOUT = layout_hash()


def outline_stamp() -> str | None:
    """Date de dernière modification de la collection (vérifiée au plus 1×/minute)."""
    now = time.time()
    if now - _last_check["at"] < CHECK_EVERY:
        return _last_check["stamp"]
    try:
        ol = generate.outline_client()
        cid = generate.collection_id(generate.load_config())
        coll = ol.call("collections.info", id=cid)   # accepte aussi un slug
        docs = ol.call("documents.list", collectionId=coll["id"],
                       sort="updatedAt", direction="DESC", limit=1)
        stamp = max([coll["updatedAt"]] + [d["updatedAt"] for d in docs])
    except Exception as e:  # Outline injoignable : on garde la copie existante
        log.warning("Outline injoignable : %s", e)
        stamp = _last_check["stamp"]
    _last_check.update(at=now, stamp=stamp)
    return stamp


def read_meta() -> dict:
    try:
        return json.loads(META.read_text())
    except (OSError, ValueError):
        return {}


def ensure_pdf() -> dict:
    """Renvoie les métadonnées d'un PDF à jour (régénéré si nécessaire)."""
    stamp = outline_stamp()
    meta = read_meta()
    if PDF.exists() and meta.get("layout") == LAYOUT and (stamp is None or meta.get("outline") == stamp):
        return meta
    with _lock:
        meta = read_meta()  # un autre fil a pu régénérer entre-temps
        if PDF.exists() and meta.get("layout") == LAYOUT and (stamp is None or meta.get("outline") == stamp):
            return meta
        log.info("Régénération du PDF (Outline %s)", stamp)
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = DATA / "guide.tmp.pdf"
        try:
            n = generate.build_pdf("outline", tmp)
        except Exception:
            log.exception("Échec de la génération")
            if PDF.exists():
                return meta
            raise
        tmp.replace(PDF)
        tmp_l = DATA / "livret.tmp.pdf"
        sheets = generate.make_booklet(PDF, tmp_l)
        tmp_l.replace(LIVRET)
        meta = {"outline": stamp, "layout": LAYOUT, "chapters": n,
                "generated": dt.datetime.now(TZ).isoformat(timespec="seconds"),
                "size": PDF.stat().st_size, "sheets": sheets}
        META.write_text(json.dumps(meta))
        return meta


def fr_date(iso: str | None) -> str:
    if not iso:
        return "—"
    mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
            "septembre", "octobre", "novembre", "décembre"]
    d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)
    return f"{d.day} {mois[d.month - 1]} {d.year}"


def filename() -> str:
    version = str(generate.load_config().get("version", "")).replace("Version", "").strip()
    safe = "".join(ch if ch.isalnum() else "-" for ch in version)
    safe = "-".join(filter(None, safe.split("-")))          # « 2025/2026 - 3 » → 2025-2026-3
    return f"Guide-du-professeur-{safe}.pdf" if safe else "Guide-du-professeur.pdf"


@app.get("/")
def index():
    cfg = generate.load_config()
    try:
        meta = ensure_pdf()
        error = None
    except Exception:
        meta, error = read_meta(), "Le guide n'a pas pu être généré. Réessayez dans quelques minutes."
    return render_template("index.html", cfg=cfg, meta=meta, error=error,
                           updated=fr_date(meta.get("outline")),
                           size_kb=round(meta.get("size", 0) / 1024),
                           filename=filename())


@app.get("/guide-du-professeur.pdf")
def download():
    try:
        ensure_pdf()
    except Exception:
        abort(503)
    return send_file(PDF, mimetype="application/pdf", as_attachment=True,
                     download_name=filename(), max_age=0)


@app.get("/livret.pdf")
def booklet():
    try:
        ensure_pdf()
    except Exception:
        abort(503)
    if not LIVRET.exists():          # cache créé avant l'ajout du livret
        with _lock:
            if not LIVRET.exists():
                generate.make_booklet(PDF, LIVRET)
    return send_file(LIVRET, mimetype="application/pdf", as_attachment=True,
                     download_name=filename().replace(".pdf", "-livret-A4.pdf"), max_age=0)


@app.get("/apercu.pdf")
def preview():
    try:
        ensure_pdf()
    except Exception:
        abort(503)
    return send_file(PDF, mimetype="application/pdf", as_attachment=False, max_age=0)


@app.get("/static/<path:name>")
def static_files(name):
    return send_from_directory(ROOT / "assets", name)


@app.get("/fonts/<path:name>")
def fonts(name):
    return send_from_directory(FONTS, name)


@app.get("/healthz")
def healthz():
    return {"ok": True, "pdf": PDF.exists()}


def warm_up():
    try:
        ensure_pdf()
    except Exception:
        log.exception("Préchauffage impossible")


threading.Thread(target=warm_up, daemon=True).start()

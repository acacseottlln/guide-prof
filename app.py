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
import re
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, redirect, render_template, request, send_file, send_from_directory

import generate
from auth import init_auth, utilisateur

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR", "/data"))
PDF = DATA / "guide.pdf"
LIVRET = DATA / "livret.pdf"
WEB = DATA / "web.json"
META = DATA / "guide.json"
FONTS = Path("/usr/share/fonts/truetype/guide")
CHECK_EVERY = int(os.environ.get("OUTLINE_CHECK_SECONDS", "60"))
TZ = ZoneInfo("Europe/Brussels")

log = logging.getLogger("guide")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
for noisy in ("fontTools", "weasyprint"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

app = Flask(__name__, template_folder=str(ROOT / "templates" / "web"), static_folder=None)
init_auth(app)   # connexion Microsoft obligatoire hors LAN (voir auth.py)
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


def fresh(meta: dict, stamp: str | None) -> bool:
    return (PDF.exists() and WEB.exists() and "version" in meta and meta.get("layout") == LAYOUT
            and (stamp is None or meta.get("outline") == stamp))


def ensure_pdf() -> dict:
    """Renvoie les métadonnées d'un PDF à jour (régénéré si nécessaire)."""
    stamp = outline_stamp()
    meta = read_meta()
    if fresh(meta, stamp):
        return meta
    with _lock:
        meta = read_meta()  # un autre fil a pu régénérer entre-temps
        if fresh(meta, stamp):
            return meta
        log.info("Régénération du PDF (Outline %s)", stamp)
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = DATA / "guide.tmp.pdf"
        try:
            info: dict = {}
            n = generate.build_pdf("outline", tmp, web_out=DATA / "web.tmp.json", info=info)
        except Exception:
            log.exception("Échec de la génération")
            if PDF.exists():
                return meta
            raise
        tmp.replace(PDF)
        (DATA / "web.tmp.json").replace(WEB)
        tmp_l = DATA / "livret.tmp.pdf"
        sheets = generate.make_booklet(PDF, tmp_l)
        tmp_l.replace(LIVRET)
        meta = {"outline": stamp, "layout": LAYOUT, "chapters": n,
                "generated": dt.datetime.now(TZ).isoformat(timespec="seconds"),
                "size": PDF.stat().st_size, "sheets": sheets,
                "version": info.get("label"), "annee": info.get("annee"), "maj": info.get("maj")}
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
    """Nom du fichier téléchargé, d'après l'année scolaire de l'agenda (ex. 2026-2027)."""
    annee = str(read_meta().get("annee") or "")
    safe = "-".join(filter(None, re.split(r"[^0-9A-Za-z]+", annee)))
    return f"Guide-du-professeur-{safe}.pdf" if safe else "Guide-du-professeur.pdf"


@app.get("/guide-du-professeur.pdf")
def download():
    try:
        ensure_pdf()
    except Exception:
        abort(503)
    return send_file(PDF, mimetype="application/pdf", as_attachment=True,
                     download_name=filename(), max_age=0)


PHONE_RE = re.compile(r"(?<![\d/.,-])0\d{1,3}(?:[ ./]?\d{2,3}){2,4}(?![\d,])")


def web_links(html_text: str) -> str:
    """Version web : e-mails, URL et téléphones cliquables."""
    html_text = re.sub(r'<span class="adresse">([^<]+)</span>',
                       r'<a class="adresse" href="mailto:\1">\1</a>', html_text)
    html_text = re.sub(r'<span class="url">([^<]+)</span>',
                       r'<a class="url" href="\1" target="_blank" rel="noopener">\1</a>', html_text)
    parts = re.split(r"(<[^>]+>)", html_text)
    inside_a = False
    for i, part in enumerate(parts):
        if part.startswith("<a "):
            inside_a = True
        elif part == "</a>":
            inside_a = False
        elif part and not part.startswith("<") and not inside_a:
            parts[i] = PHONE_RE.sub(
                lambda m: f'<a class="tel" href="tel:+32{re.sub(r"\D", "", m.group(0))[1:]}">'
                          f'{m.group(0)}</a>', part)
    return "".join(parts)


def upcoming(events: list[dict], today: dt.date, limit: int = 8) -> list[dict]:
    out = []
    for e in events:
        if e["fin"] >= today.isoformat():
            d1, d2 = dt.date.fromisoformat(e["debut"]), dt.date.fromisoformat(e["fin"])
            out.append({**e, "quand": fr_span(d1, d2)})
    return out[:limit]


def fr_span(d1: dt.date, d2: dt.date) -> str:
    jours = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
    mois = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août",
            "sept.", "oct.", "nov.", "déc."]
    one = lambda d: f"{jours[d.weekday()]} {d.day} {mois[d.month - 1]}"
    return one(d1) if d1 == d2 else f"{one(d1)} → {one(d2)}"


@app.get("/lire")
@app.get("/telecharger")
def old_urls():
    """Anciennes adresses → page centrale."""
    qs = request.query_string.decode()
    return redirect("/" + (f"?{qs}" if qs else ""), code=301)


@app.get("/")
def read_online():
    cfg = generate.load_config()
    try:
        meta = ensure_pdf()
    except Exception:
        meta = read_meta()
        if not WEB.exists():
            return ("Le guide n'a pas pu être généré. Réessayez dans quelques minutes.",
                    503, {"Content-Type": "text/plain; charset=utf-8"})
    web = json.loads(WEB.read_text(encoding="utf-8"))
    for ch in web["chapters"]:
        ch["html"] = web_links(ch["html"])
    try:   # ?au=AAAA-MM-JJ : aperçu des « prochaines dates » à une autre date
        today = dt.date.fromisoformat(request.args.get("au", ""))
    except ValueError:
        today = dt.datetime.now(TZ).date()
    return render_template("lire.html", cfg=cfg, meta=meta, chapters=web["chapters"], user=utilisateur(),
                           upcoming=upcoming(web["events"], today),
                           updated=fr_date(meta.get("outline")), filename=filename(),
                           livret_name=filename().replace(".pdf", "-livret-A4.pdf"))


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

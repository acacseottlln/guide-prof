#!/usr/bin/env python3
"""Génère le « Guide du professeur » (PDF A5) depuis une collection Outline
ou depuis un dossier de fichiers Markdown.

Sources :
  --source outline        API Outline (OUTLINE_URL, OUTLINE_TOKEN, OUTLINE_COLLECTION_ID)
  --source dir:<chemin>   fichiers *.md triés par nom (1re ligne « # Titre »)

Conventions de rédaction (dans Outline) :
  - 1 document de la collection = 1 chapitre (ordre de la barre latérale)
  - sous-documents = sections du chapitre
  - le niveau de titre le plus haut du document = sous-section (italique bleu)
  - paragraphe commençant par « » » = ligne de contact mise en évidence
  - citation (>) = note en petit italique
  - bloc ```agenda (YAML) = calendrier annuel généré
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import html
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlparse

import markdown
import requests
import yaml
from jinja2 import Environment, FileSystemLoader
from urllib.parse import unquote
from zoneinfo import ZoneInfo
from weasyprint import HTML
from weasyprint.urls import URLFetcher, URLFetcherResponse

ROOT = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- #
# Sources
# --------------------------------------------------------------------------- #
class OutlineError(Exception):
    pass


class Outline:
    def __init__(self, base_url: str, token: str):
        base_url = base_url.strip().strip('"\'').rstrip("/")
        if not re.match(r"^https?://", base_url):
            base_url = "https://" + base_url
        self.base = base_url
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token.strip().strip(chr(34) + chr(39))}",
                               "Content-Type": "application/json"})

    def call(self, method: str, **payload):
        try:
            r = self.s.post(f"{self.base}/api/{method}", json=payload, timeout=30)
        except requests.RequestException as e:
            raise OutlineError(f"Connexion à {self.base} impossible : {e.__class__.__name__} — {e}")
        if r.status_code != 200:
            raise OutlineError(f"Outline {method} : HTTP {r.status_code} — {r.text[:200]}")
        return r.json()["data"]

    def chapters(self, collection_id: str) -> list[dict]:
        tree = self.call("collections.documents", id=collection_id)
        out = []
        for node in tree:
            doc = self.call("documents.info", id=node["id"])
            children = [self._flatten(c) for c in node.get("children", [])]
            out.append({"title": doc["title"], "text": doc["text"],
                        "updatedAt": doc.get("updatedAt"), "children": children})
        return out

    def _flatten(self, node) -> dict:
        doc = self.call("documents.info", id=node["id"])
        return {"title": doc["title"], "text": doc["text"], "updatedAt": doc.get("updatedAt"),
                "children": [self._flatten(c) for c in node.get("children", [])]}

    def url_fetcher(self) -> "GuideFetcher":
        return GuideFetcher(self)


class GuideFetcher(URLFetcher):
    """Récupération des ressources du PDF.

    - fichiers locaux : uniquement ceux du projet (gabarit, CSS, logo) ;
    - pièces jointes Outline : avec le jeton, via la session authentifiée
      (requests retire l'en-tête Authorization si une redirection change d'hôte) ;
    - autres URL http(s)/data : sans jeton.
    """

    def __init__(self, outline: "Outline | None" = None):
        super().__init__(timeout=30, allowed_protocols={"file", "http", "https", "data"})
        self.outline = outline
        self.outline_host = urlparse(outline.base).netloc if outline else None

    def fetch(self, url, headers=None):
        parsed = urlparse(url)
        if parsed.scheme == "file":
            path = Path(unquote(parsed.path)).resolve()
            if not path.is_relative_to(ROOT):
                raise ValueError(f"Fichier local hors du projet refusé : {path}")
        elif self.outline and parsed.netloc == self.outline_host:
            r = self.outline.s.get(url, timeout=30, allow_redirects=True)
            r.raise_for_status()
            return URLFetcherResponse(r.url, r.content,
                                      {"Content-Type": r.headers.get("Content-Type", "")},
                                      r.status_code)
        return super().fetch(url, headers)


def chapters_from_dir(path: Path) -> list[dict]:
    out = []
    for f in sorted(path.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        m = re.match(r"#\s+(.+)\n", text)
        title = m.group(1).strip() if m else f.stem
        body = text[m.end():] if m else text
        mtime = dt.datetime.fromtimestamp(f.stat().st_mtime, dt.timezone.utc).isoformat()
        out.append({"title": title, "text": body, "updatedAt": mtime, "children": []})
    return out


# --------------------------------------------------------------------------- #
# Markdown Outline → HTML
# --------------------------------------------------------------------------- #
def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "x"


def shift_headings(text: str, top: int) -> str:
    """Décale les titres pour que le plus haut niveau devienne `top`."""
    levels = [len(m.group(1)) for m in re.finditer(r"^(#{1,6})\s", text, re.M)]
    if not levels:
        return text
    delta = top - min(levels)
    return re.sub(r"^(#{1,6})(?=\s)",
                  lambda m: "#" * min(6, max(1, len(m.group(1)) + delta)),
                  text, flags=re.M)


def outline_cleanup(text: str) -> str:
    text = text.replace("\r\n", "\n")
    text = re.sub(r"^\\\s*$", "", text, flags=re.M)            # paragraphe vide
    text = re.sub(r"\\\n", "  \n", text)                         # saut de ligne
    text = re.sub(r"==(.+?)==", r"<mark>\1</mark>", text)        # surlignage
    text = re.sub(r"~~(.+?)~~", r"<del>\1</del>", text)          # barré
    # :::info … :::  →  bloc « notice »
    text = re.sub(r"^:::(\w+)\s*\n(.*?)\n:::\s*$",
                  lambda m: f'<div class="notice notice-{m.group(1)}" markdown="1">\n\n'
                            f'{m.group(2)}\n\n</div>',
                  text, flags=re.M | re.S)
    return text


# Bloc de code contenant un agenda YAML (Outline peut perdre le langage « agenda »)
AGENDA_RE = re.compile(r"^```[\w-]*\s*\n(.*?)\n```\s*$", re.M | re.S)


def render_markdown(text: str, base_url: str | None, agendas: list[str],
                    agenda_data: list[dict] | None = None) -> str:
    def stash(m):
        try:
            data = yaml.safe_load(m.group(1))
        except yaml.YAMLError:
            data = None
        if not (isinstance(data, dict) and "debut" in data):
            return m.group(0)          # bloc de code ordinaire
        agendas.append(render_agenda(data))
        if agenda_data is not None:
            agenda_data.append(data)
        return f"\n\nAGENDA-PLACEHOLDER-{len(agendas) - 1}\n\n"
    text = AGENDA_RE.sub(stash, text)
    text = outline_cleanup(text)
    out = markdown.markdown(text, extensions=[
        "tables", "fenced_code", "sane_lists", "attr_list", "md_in_html", "smarty"],
        extension_configs={"smarty": {"smart_quotes": False, "smart_angled_quotes": False,
                                      "smart_dashes": False, "smart_ellipses": True}})
    out = out.replace("'", "’")  # apostrophes typographiques (hors balises : attributs en ")
    out = re.sub(r"<p>AGENDA-PLACEHOLDER-(\d+)</p>",
                 lambda m: agendas[int(m.group(1))], out)
    out = re.sub(r"<p>\s*(»|&raquo;)\s*", '<p class="contact">» ', out)
    out = re.sub(r"<li>\s*(»|&raquo;)\s*", '<li class="contact">» ', out)
    # étapes rédigées « 1 - … » / « 2 – … » : alignées à gauche comme une liste
    out = re.sub(r"<p>(?=\s*\d+\s*[-–—]\s)", '<p class="etape">', out)
    out = protect_addresses(out)
    # tables sans en-tête (en-tête Outline vide)
    out = re.sub(r"<thead>\s*<tr>(\s*<th[^>]*>\s*</th>\s*)+</tr>\s*</thead>", "", out)
    if base_url:  # pièces jointes Outline en chemin relatif
        out = re.sub(r'src="(/[^"]+)"', lambda m: f'src="{urljoin(base_url, m.group(1))}"', out)
    return out


ADDR_RE = re.compile(r"(?:https?://[^\s<]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)")


def protect_addresses(html_text: str) -> str:
    """Adresses e-mail et URL : jamais coupées ni césurées (texte hors balises uniquement)."""
    parts = re.split(r"(<[^>]+>)", html_text)
    for i, part in enumerate(parts):
        if part and not part.startswith("<"):
            parts[i] = ADDR_RE.sub(
                lambda m: f'<span class="{"url" if "://" in m.group(0) else "adresse"}">'
                          f'{m.group(0)}</span>', part)
    return "".join(parts)


def build_chapter(ch: dict, base_url: str | None) -> dict:
    agendas: list[str] = []
    agenda_data: list[dict] = []
    parts = [render_markdown(shift_headings(ch["text"], 2), base_url, agendas, agenda_data)]
    for child in ch.get("children", []):
        parts.append(f"<h2>{html.escape(child['title'])}</h2>")
        parts.append(render_markdown(shift_headings(child["text"], 3), base_url, agendas))
        for gc in child.get("children", []):
            parts.append(f"<h3>{html.escape(gc['title'])}</h3>")
            parts.append(render_markdown(shift_headings(gc["text"], 4), base_url, agendas))
    body = "\n".join(parts)
    slug = slugify(ch["title"])
    sections = []

    def add_id(m):
        title = re.sub(r"<[^>]+>", "", m.group(2))
        sid = f"{slug}--{slugify(title)}"
        sections.append({"title": html.unescape(title), "id": sid})
        return f'<h2{m.group(1)} id="{sid}">{m.group(2)}</h2>'
    body = re.sub(r"<h2([^>]*)>(.*?)</h2>", add_id, body)
    title = ch["title"].replace("'", "’")
    return {"title": title, "slug": slug, "html": body,
            "sidebar_pt": round(min(27, 27 * 27 / max(len(title), 1)), 1),
            "sections": sections, "is_agenda": bool(agendas),
            "events": [e for d in agenda_data for e in agenda_events(d)],
            "annee": annee_scolaire(agenda_data[0]) if agenda_data else None}


# --------------------------------------------------------------------------- #
# Agenda
# --------------------------------------------------------------------------- #
MOIS = ["", "JANVIER", "FÉVRIER", "MARS", "AVRIL", "MAI", "JUIN", "JUILLET",
        "AOÛT", "SEPTEMBRE", "OCTOBRE", "NOVEMBRE", "DÉCEMBRE"]


def _d(v) -> dt.date:
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v))


def _expand(key) -> list[dt.date]:
    k = str(key)
    if ".." in k:
        a, b = (_d(x.strip()) for x in k.split(".."))
        return [a + dt.timedelta(n) for n in range((b - a).days + 1)]
    return [_d(k)]


def agenda_events(cfg: dict) -> list[dict]:
    """Évènements de l'agenda sous forme de liste (version web, « Prochaines dates »)."""
    out = []
    for v in cfg.get("vacances", []) or []:
        out.append({"debut": _d(v["du"]).isoformat(), "fin": _d(v["au"]).isoformat(),
                    "texte": v.get("libelle") or "Vacances", "type": "vacances"})
    for k, lab in (cfg.get("feries") or {}).items():
        days = _expand(k)
        out.append({"debut": days[0].isoformat(), "fin": days[-1].isoformat(),
                    "texte": lab, "type": "ferie"})
    for k, vals in (cfg.get("jours") or {}).items():
        days = _expand(k)
        for v in ([vals] if isinstance(vals, str) else list(vals)):
            if not v:
                continue
            kind = {"!": "admin", "+": "formation"}.get(v[0], "event")
            out.append({"debut": days[0].isoformat(), "fin": days[-1].isoformat(),
                        "texte": v.lstrip("!+").strip(), "type": kind})
    out.sort(key=lambda e: (e["debut"], e["type"] != "admin"))
    return out


def render_agenda(cfg: dict) -> str:
    """cfg :
         debut: 2024-08          # premier mois
         mois: 12
         vacances: [{du:, au:, libelle:}]
         feries: {2024-09-27: Fête comm. fr.}
         jours: {2024-08-26: ["!Premier jour de cours", "Classes ouvertes"],
                 2024-12-16..2024-12-21: ["", "Festival de Noël"]}
         samedis: true           # false = samedis non colorés
         plages: tous            # premier = texte d'une plage sur le 1er jour seulement
       « ! » en tête = administratif (magenta), « + » = formation (vert clair),
       sinon évènement (jaune).
    """
    samedis = cfg.get("samedis", True)
    premier = str(cfg.get("plages", "tous")).lower() == "premier"
    y, m = (int(x) for x in str(cfg["debut"]).split("-")[:2])
    nb = int(cfg.get("mois", 12))
    vac: dict[dt.date, str] = {}
    labels: dict[dt.date, str] = {}
    for v in cfg.get("vacances", []) or []:
        a, b = _d(v["du"]), _d(v["au"])
        for n in range((b - a).days + 1):
            vac[a + dt.timedelta(n)] = ""
        if v.get("libelle"):
            labels[a] = v["libelle"]
    for k, lab in (cfg.get("feries") or {}).items():
        for d in _expand(k):
            vac[d] = ""
            labels[d] = lab
    jours: dict[dt.date, list[str]] = {}
    for k, vals in (cfg.get("jours") or {}).items():
        vals = [vals] if isinstance(vals, str) else list(vals)
        for n, d in enumerate(_expand(k)):
            cur = jours.setdefault(d, ["", ""])
            for i, v in enumerate(vals[:2]):
                if v:
                    # suite de plage : même couleur, sans texte (marqueur « ¤ »)
                    cur[i] = v if (n == 0 or not premier) else "¤" + v

    months = []
    for i in range(nb):
        mm, yy = (m - 1 + i) % 12 + 1, y + (m - 1 + i) // 12
        months.append((yy, mm))

    def cells(yy, mm, day):
        last = calendar.monthrange(yy, mm)[1]
        if day > last:
            return '<td class="vide"></td><td class="vide"></td><td class="vide sep"></td>'
        d = dt.date(yy, mm, day)
        row = "dim" if d.weekday() == 6 else "vac" if d in vac else \
              "sam" if d.weekday() == 5 and samedis else ""
        out = [f'<td class="num {row}">{day}</td>']
        ev = jours.get(d, ["", ""])
        for c in range(2):
            txt, cls = ev[c], row
            if c == 0 and not txt and d in labels:
                txt, cls = labels[d], row + " label"
            elif txt:
                cont = txt.startswith("¤")
                txt = txt.lstrip("¤")
                if txt.startswith("!"):
                    txt, cls = txt[1:], "admin"
                elif txt.startswith("+"):
                    txt, cls = txt[1:], "formation"
                else:
                    cls = "event"
                if cont:
                    txt = ""
                    if row == "dim":      # le dimanche interrompt visuellement la plage
                        cls = row
            sep = " sep" if c == 1 else ""
            out.append(f'<td class="ev {cls}{sep}">{html.escape(txt)}</td>')
        return "".join(out)

    pages = []
    for p in range(0, len(months), 2):
        pair = months[p:p + 2]
        head = "".join(f'<th colspan="3" class="sep">{MOIS[mm]}</th>' for _, mm in pair)
        rows = "".join(
            "<tr>" + "".join(cells(yy, mm, day) for yy, mm in pair) + "</tr>"
            for day in range(1, 32))
        pages.append(f'<table class="agenda"><thead><tr>{head}</tr></thead>'
                     f'<tbody>{rows}</tbody></table>')
    return '<div class="agenda-wrap">' + "".join(pages) + "</div>"


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
class ConfigError(Exception):
    pass


def load_config(path: str | Path = ROOT / "guide.yaml") -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def outline_client() -> Outline:
    try:
        return Outline(os.environ["OUTLINE_URL"], os.environ["OUTLINE_TOKEN"])
    except KeyError as e:
        raise ConfigError(f"Variable manquante : {e} (voir .env.example)")


def collection_id(cfg: dict) -> str:
    coll = (os.environ.get("OUTLINE_COLLECTION_ID") or cfg.get("outline_collection") or "").strip()
    m = re.search(r"/collection/([^/?#]+)", coll)      # URL complète acceptée
    if m:
        coll = m.group(1)
    m = re.search(r"-([A-Za-z0-9]{10})$", coll)        # slug « titre-urlId »
    if m:
        coll = m.group(1)
    return coll


def annee_scolaire(agenda: dict) -> str:
    """« 2026/2027 » d'après le premier mois de l'agenda (août 2026 → 2026/2027)."""
    y, m = (int(x) for x in str(agenda["debut"]).split("-")[:2])
    debut = y if m >= 8 else y - 1
    return f"{debut}/{debut + 1}"


def _dates_modif(raw: list[dict]):
    for c in raw:
        if c.get("updatedAt"):
            yield c["updatedAt"]
        yield from _dates_modif(c.get("children", []))


def calcul_version(cfg: dict, raw: list[dict], chapters: list[dict]) -> dict:
    """Version affichée, calculée (plus de valeur codée en dur) :
    « Version <année scolaire de l'agenda> – mise à jour du <dernière modification> ».
    guide.yaml peut forcer « annee_scolaire » ou toute la « version »."""
    annee = cfg.get("annee_scolaire") or next((c["annee"] for c in chapters if c.get("annee")), None)
    dates = sorted(_dates_modif(raw))
    maj = None
    if dates:
        d = dt.datetime.fromisoformat(dates[-1].replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Brussels"))
        maj = d.strftime("%d/%m/%Y")
    label = cfg.get("version") or " – ".join(
        x for x in (f"Version {annee}" if annee else None, f"mise à jour du {maj}" if maj else None) if x)
    return {"label": label, "annee": annee, "maj": maj}


def build_pdf(source: str = "outline", out: str | Path = "out/guide_prof.pdf",
              config: str | Path = ROOT / "guide.yaml", html_out: str | None = None,
              web_out: str | Path | None = None, info: dict | None = None) -> int:
    """Génère le PDF (et, si demandé, les données de la version web) ;
    renvoie le nombre de chapitres."""
    cfg = load_config(config)
    fetcher, base_url = GuideFetcher(), None
    if source == "outline":
        ol = outline_client()
        coll = collection_id(cfg)
        if not coll:
            names = "\n".join(f"  {c['id']}  {c['name']}"
                              for c in ol.call("collections.list", limit=100))
            raise ConfigError("OUTLINE_COLLECTION_ID non défini. Collections accessibles :\n"
                              + names)
        raw = ol.chapters(coll)
        fetcher, base_url = ol.url_fetcher(), ol.base + "/"
    elif source.startswith("dir:"):
        raw = chapters_from_dir(Path(source[4:]))
    else:
        raise ConfigError("source doit valoir « outline » ou « dir:<chemin> »")

    chapters = [build_chapter(c, base_url) for c in raw]
    version = calcul_version(cfg, raw, chapters)
    cfg["version"] = version["label"]
    if info is not None:
        info.update(version)
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=False)
    doc_html = env.get_template("guide.html.j2").render(
        cfg=cfg, chapters=chapters, generated=dt.date.today())
    if html_out:
        Path(html_out).write_text(doc_html, encoding="utf-8")
    if web_out:
        web = {"chapters": [{k: c[k] for k in ("title", "slug", "html", "sections", "is_agenda")}
                            for c in chapters],
               "events": [e for c in chapters for e in c["events"]]}
        Path(web_out).write_text(json.dumps(web, ensure_ascii=False), encoding="utf-8")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    HTML(string=doc_html, base_url=str(ROOT) + "/", url_fetcher=fetcher).write_pdf(
        str(out), pdf_variant=cfg.get("pdf_variant"))
    return len(chapters)


def booklet_order(n: int) -> list[tuple[int, int]]:
    """Ordre d'imposition piqûre à cheval : (gauche, droite) pour chaque face,
    recto puis verso de chaque feuille. n doit être un multiple de 4."""
    faces = []
    for s in range(n // 4):
        faces.append((n - 1 - 2 * s, 2 * s))          # recto
        faces.append((2 * s + 1, n - 2 - 2 * s))      # verso
    return faces


def make_booklet(src: str | Path, dst: str | Path) -> int:
    """Livret : pages A5 imposées 2 par face sur A4 paysage.

    Des pages blanches sont ajoutées avant la 4e de couverture pour atteindre un
    multiple de 4. Impression recto verso, retournement sur le bord court, 100 %.
    Renvoie le nombre de feuilles A4.
    """
    from pypdf import PageObject, PdfReader, PdfWriter, Transformation

    pages = list(PdfReader(str(src)).pages)
    w = float(pages[0].mediabox.width)
    h = float(pages[0].mediabox.height)
    blanks = (-len(pages)) % 4
    seq: list = pages[:-1] + [None] * blanks + pages[-1:]   # 4e de couverture en dernier

    a4w = 297 / 25.4 * 72                       # A4 paysage exact, pages A5 centrées
    margin = max(0.0, (a4w - 2 * w) / 2)
    writer = PdfWriter()
    for left, right in booklet_order(len(seq)):
        sheet = PageObject.create_blank_page(width=max(a4w, 2 * w), height=h)
        for idx, dx in ((left, margin), (right, margin + w)):
            if seq[idx] is not None:
                sheet.merge_transformed_page(seq[idx], Transformation().translate(tx=dx, ty=0))
        writer.add_page(sheet)
    writer.add_metadata({"/Title": "Guide du professeur — livret A4"})
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as f:
        writer.write(f)
    return len(seq) // 4


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="outline", help="outline | dir:<chemin>")
    ap.add_argument("--config", default=str(ROOT / "guide.yaml"))
    ap.add_argument("--out", default="out/guide_prof.pdf")
    ap.add_argument("--html", help="écrire aussi le HTML intermédiaire (débogage)")
    ap.add_argument("--livret", help="écrire aussi la version livret A4 (ex. out/guide_livret.pdf)")
    args = ap.parse_args()
    try:
        n = build_pdf(args.source, args.out, args.config, args.html)
    except (ConfigError, OutlineError) as e:
        sys.exit(str(e))
    print(f"PDF généré : {args.out} ({n} chapitres)")
    if args.livret:
        sheets = make_booklet(args.out, args.livret)
        print(f"Livret généré : {args.livret} ({sheets} feuilles A4 recto verso)")


if __name__ == "__main__":
    main()

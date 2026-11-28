#!/usr/bin/env python3
"""Met à jour une collection Outline existante à partir du dossier de chapitres.

  python sync_outline.py --dir contenu [--dry-run]     (OUTLINE_COLLECTION_ID requis)

- Document existant (même titre, ou titre commençant comme le nom de fichier,
  ex. 01-agenda.md ↔ « Agenda de l'année 2024-2025 ») : titre et texte remplacés
  (Outline garde l'historique des révisions).
- Chapitre absent d'Outline : document créé.
- Document Outline sans fichier correspondant : signalé, jamais supprimé.
- L'ordre de la barre latérale suit l'ordre des fichiers.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from generate import Outline, slugify


def norm(t: str) -> str:
    return slugify(t.replace("’", "'"))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default="contenu")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    files = sorted(Path(args.dir).glob("*.md"))
    chapters = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        m = re.match(r"#\s+(.+)\n", text)
        if not m:
            sys.exit(f"{f.name} : première ligne « # Titre » manquante")
        stem = re.sub(r"^\d+[a-z]?-", "", f.stem)
        chapters.append({"file": f.name, "stem": stem, "title": m.group(1).strip(),
                         "text": text[m.end():].strip() + "\n"})

    ol = Outline(os.environ["OUTLINE_URL"], os.environ["OUTLINE_TOKEN"])
    cid = os.environ["OUTLINE_COLLECTION_ID"].strip()
    docs = ol.call("collections.documents", id=cid)
    free = {d["id"]: d for d in docs}

    plan = []
    for c in chapters:
        match = next((d for d in free.values() if norm(d["title"]) == norm(c["title"])), None) \
            or next((d for d in free.values() if norm(d["title"]).startswith(c["stem"])), None)
        if match:
            free.pop(match["id"])
        plan.append((c, match))

    for c, d in plan:
        if d:
            info = ol.call("documents.info", id=d["id"])
            same = info["text"].strip() == c["text"].strip() and info["title"] == c["title"]
            c["action"] = "inchangé" if same else "mise à jour"
            c["id"] = d["id"]
        else:
            c["action"] = "création"
        print(f"  {c['action']:<12} {c['file']:<40} → {c['title']}")
    for d in free.values():
        print(f"  ⚠ sans fichier (conservé) : {d['title']}")
    if args.dry_run:
        return

    for c, _ in plan:
        if c["action"] == "mise à jour":
            ol.call("documents.update", id=c["id"], title=c["title"], text=c["text"],
                    publish=True)
        elif c["action"] == "création":
            c["id"] = ol.call("documents.create", title=c["title"], text=c["text"],
                              collectionId=cid, publish=True)["id"]
    for i, (c, _) in enumerate(plan):
        ol.call("documents.move", id=c["id"], collectionId=cid, index=i)
    print("Synchronisation terminée.")


if __name__ == "__main__":
    main()

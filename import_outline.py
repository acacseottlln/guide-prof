#!/usr/bin/env python3
"""Importe un dossier de chapitres Markdown dans une nouvelle collection Outline.

  python import_outline.py --dir contenu --nom "Guide du professeur" [--dry-run]

- La collection est créée PRIVÉE (visible des seuls membres ajoutés) ; à partager
  ensuite depuis Outline.
- Refuse d'écraser une collection existante du même nom.
- Un fichier NN-titre.md = un document, dans l'ordre des noms de fichiers.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from generate import Outline, chapters_from_dir


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default="contenu")
    ap.add_argument("--nom", default="Guide du professeur")
    ap.add_argument("--description", default="Source du Guide du professeur (PDF A5). "
                    "Un document = un chapitre ; l'ordre de la barre latérale = l'ordre du guide.")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    chapters = chapters_from_dir(Path(args.dir))
    if not chapters:
        sys.exit(f"Aucun fichier .md dans {args.dir}")
    print(f"{len(chapters)} chapitres à importer :")
    for i, c in enumerate(chapters, 1):
        print(f"  {i:2}. {c['title']}  ({len(c['text'])} car.)")
    if args.dry_run:
        return

    ol = Outline(os.environ["OUTLINE_URL"], os.environ["OUTLINE_TOKEN"])
    existing = [c for c in ol.call("collections.list", limit=100)
                if c["name"].strip().lower() == args.nom.strip().lower()]
    if existing:
        sys.exit(f"La collection « {args.nom} » existe déjà ({existing[0]['id']}). "
                 "Import annulé pour ne rien écraser.")

    coll = ol.call("collections.create", name=args.nom, description=args.description,
                   permission=None, sharing=False)
    print(f"\nCollection créée : {coll['id']}  (privée)")

    ids = []
    for c in chapters:
        text = c["text"].strip() + "\n"
        doc = ol.call("documents.create", title=c["title"], text=text,
                      collectionId=coll["id"], publish=True)
        ids.append(doc["id"])
        print(f"  ✓ {c['title']}")
    # ordre de la barre latérale, une fois tous les documents créés
    for i, doc_id in enumerate(ids):
        ol.call("documents.move", id=doc_id, collectionId=coll["id"], index=i)

    print(f"\nOUTLINE_COLLECTION_ID={coll['id']}")
    print(f"{ol.base}{coll.get('url', '')}")


if __name__ == "__main__":
    main()

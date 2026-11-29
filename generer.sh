#!/usr/bin/env bash
# Génération ponctuelle en ligne de commande (la page web fait la même chose).
# Usage : ./generer.sh            → depuis Outline (.env requis)
#         ./generer.sh exemple    → depuis le dossier exemple/
set -euo pipefail
cd "$(dirname "$0")"
docker build -q --platform linux/amd64 -t acarts/guide-prof . >/dev/null
mkdir -p out
if [[ "${1:-}" == "exemple" ]]; then
  docker run --rm -v "$PWD/out:/out" --entrypoint python acarts/guide-prof generate.py \
    --source dir:exemple --out /out/guide_prof.pdf --html /out/guide_prof.html
else
  [[ -f .env ]] || { echo "Fichier .env manquant (voir .env.example)"; exit 1; }
  docker run --rm --env-file .env -v "$PWD/out:/out" --entrypoint python acarts/guide-prof generate.py \
    --source outline --out /out/guide_prof.pdf --livret /out/guide_livret.pdf
fi
echo "→ $PWD/out/guide_prof.pdf"
[[ -f out/guide_livret.pdf ]] && echo "→ $PWD/out/guide_livret.pdf (livret A4)"

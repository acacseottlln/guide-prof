# guide-prof — Guide du professeur (Outline → PDF A5)

Petite page web qui propose de télécharger la dernière version du « Guide du
professeur ». Le PDF (A5, charte Acarts) est généré à partir de la collection
Outline « Guide du professeur » :

- à chaque visite, la date de dernière modification de la collection est
  vérifiée (au plus une fois par minute) ;
- si rien n'a changé, la copie en cache est servie immédiatement ;
- sinon le PDF est régénéré (≈ 10 s), puis mis en cache ;
- si Outline est injoignable, la dernière copie reste disponible.

## Démarrage

```bash
cp .env.example .env          # OUTLINE_URL, OUTLINE_TOKEN (lecture seule), OUTLINE_COLLECTION_ID
docker compose up -d --build  # → http://localhost:8088
```

Serveur : voir [DEPLOIEMENT.md](DEPLOIEMENT.md) (stack Portainer, Traefik, interne uniquement) — `docker-compose.portainer.yml`,
variables de stack `OUTLINE_URL`, `OUTLINE_TOKEN`, `OUTLINE_COLLECTION_ID`,
`GUIDE_HOST` (ex. `guide.intra.acarts.be`), `TRAEFIK_NETWORK`.
Cache : volume nommé `guide-data` (régénérable, pas de sauvegarde).

| URL | Rôle |
|---|---|
| `/` | lecture en ligne (sommaire, recherche, prochaines dates) + téléchargements PDF / livret |
| `/guide-du-professeur.pdf` | téléchargement (nom : `Guide-du-professeur-<version>.pdf`) |
| `/apercu.pdf` | ouverture dans le navigateur |
| `/livret.pdf` | livret A4 pour impression (pages A5 imposées 2 par face, piqûre à cheval) |
| `/healthz` | supervision |

**Accès** : sans connexion sur le LAN/VPN (`guide.intra.acarts.be`) ; sur Internet
(`guide-prof.acarts.be`, tunnel Cloudflare) connexion Microsoft obligatoire, comptes
@acarts.be hors élèves (`auth.py`, voir [DEPLOIEMENT.md](DEPLOIEMENT.md)). Tests :
`python -m pytest tests` (dépendances : `requirements-dev.txt`).

## Livret

Impression recto verso, **retournement sur le bord court**, taille réelle (100 %), puis
pliage et agrafage au milieu. Des pages blanches sont ajoutées avant la 4e de couverture
pour atteindre un multiple de 4 pages.

## Outils en ligne de commande

| Commande | Rôle |
|---|---|
| `./generer.sh` | génère `out/guide_prof.pdf` et le livret `out/guide_livret.pdf` depuis Outline |
| `./generer.sh exemple` | test hors ligne avec `exemple/` |
| `sync_outline.py --dir contenu [--dry-run]` | pousse les fichiers `contenu/*.md` dans la collection (mise à jour, création, ordre ; ne supprime rien) |
| `import_outline.py --dir contenu` | crée une nouvelle collection privée (une seule fois) |

Les scripts Python tournent dans l'image, par exemple :

```bash
docker run --rm --env-file .env -v "$PWD/contenu:/app/contenu:ro" --entrypoint python acarts/guide-prof sync_outline.py --dir contenu --dry-run
```

Couverture (titre, 4e de couverture) : `guide.yaml`. La version est **calculée** : année scolaire de l’agenda + date de dernière modification dans Outline (forçable dans `guide.yaml`). Une modification de
`guide.yaml`, du gabarit ou du CSS force une régénération après reconstruction de l'image.

## Conventions de rédaction dans Outline

| Dans Outline | Rendu PDF |
|---|---|
| Document de la collection (ordre de la barre latérale) | Chapitre : nouvelle page, bandeau magenta, titre vertical en marge |
| Sous-document | Section du chapitre |
| Titre de plus haut niveau dans le document | Sous-section (italique bleu + tiret jaune), listée dans la table des matières |
| Titre de niveau suivant | Étape (« 1 – Prévenir l'Académie ») |
| Paragraphe commençant par `»` | Ligne de contact en retrait, gras italique |
| Citation (`>`) | Note en petit italique |
| Tableau (en-tête vide) | Fiches contacts / implantations à filets |
| Bloc info / avertissement | Encadré jaune / magenta |
| Texte barré | Barré |
| Bloc de code contenant un agenda YAML | Calendrier annuel (2 mois par page) |

### Agenda

````
```agenda
debut: 2025-08
mois: 12
samedis: false            # true = samedis en vert clair
plages: premier           # premier = texte d'une plage sur le 1er jour seulement ; tous = chaque jour
vacances:
  - {du: 2025-10-20, au: 2025-11-01, libelle: "Congé d'automne"}
feries:
  2025-11-11: 11 novembre
jours:
  2025-11-24: ["", "!Récupération des registres"]     # ! = administratif (magenta), 2e colonne
  2025-12-08..2025-12-20: ["Festival de Noël"]        # plage, évènement (jaune)
  2026-02-10: ["+Formation : revoir le projet…"]      # + = formation (vert clair)
```
````

Dimanches en vert foncé, vacances et jours fériés en bleu.

## Polices

Sans DIN 2014, le rendu utilise Barlow / Fira Sans Condensed (libres, téléchargées
depuis google/fonts à la construction). Pour la police d'origine : déposer les OTF
DIN 2014 dans `fonts/` (licence avec droit d'intégration PDF) puis reconstruire.

## Fichiers

- `app.py` — page web (Flask + gunicorn), cache et régénération
- `generate.py` — Outline → Markdown → HTML → PDF (WeasyPrint)
- `templates/guide.html.j2`, `templates/style.css` — mise en page A5
- `templates/web/lire.html` — page centrale : lecture en ligne, téléchargement PDF et livret
- `exemple/` — contenu fictif pour tester sans Outline (`./generer.sh exemple`)
- `contenu/`, `archives/` — **non versionnés** (données personnelles du personnel) :
  copie locale Markdown du guide, utilisée par `sync_outline.py`. La source de vérité est Outline.

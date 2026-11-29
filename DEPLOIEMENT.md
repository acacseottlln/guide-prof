# Déploiement sur boulez — guide.intra.acarts.be

Même mode que la stack « signature » : stack Portainer de type **Repository**, construite
depuis le dépôt GitHub. Rien à installer en root sur boulez, aucun dossier à créer
(le cache du PDF est un volume nommé), pas de sauvegarde nécessaire (cache régénérable).

## Prérequis

- [ ] Dépôt GitHub `acacseottlln/guide-prof` à jour (branche `main`).
- [ ] **Jeton Outline dédié au serveur**, en lecture seule, créé depuis un compte qui n'a accès
      qu'à la collection « Guide du professeur » (pas le jeton personnel, qui voit PRIVE, CA…
      et peut écrire). Outline → Paramètres → Clés API → portée `read` si disponible.
- [ ] DNS : rien à faire, l’enregistrement générique `*.intra.acarts.be` couvre `guide.intra.acarts.be`.
- [ ] Certificat : rien à faire, wildcard Let's Encrypt porté par l'entrypoint `websecure`.

## Création de la stack (Portainer, VPN actif)

1. *Stacks* → **Add stack** → nom `guide-prof` → **Repository**.
2. Repository URL : `https://github.com/acacseottlln/guide-prof` · Reference : `refs/heads/main`
   · Compose path : `docker-compose.portainer.yml` · Authentication : identifiant GitHub ayant accès à l’organisation (dépôt public : aucun)
   que la stack signature.
3. *Environment variables* :

   | Variable | Valeur |
   |---|---|
   | `OUTLINE_URL` | `https://wiki.intra.acarts.be` |
   | `OUTLINE_TOKEN` | jeton serveur (lecture seule) |
   | `OUTLINE_COLLECTION_ID` | ID de la collection « Guide du professeur » (dans le `.env` local, ou affiché par `generer.sh` sans ID) |

4. **Deploy the stack**. Première construction ≈ 2–3 min (polices, WeasyPrint).
   Premier PDF généré ≈ 30 s après le démarrage.

## Contrôles

```bash
curl -s https://guide.intra.acarts.be/healthz
```
Attendu : `{"ok":true,"pdf":true}`.

```bash
curl -sI https://guide.intra.acarts.be/guide-du-professeur.pdf | grep -i -E "^HTTP|disposition"
```
Attendu : `200` et `filename=Guide-du-professeur-2025-2026-3.pdf`.

Depuis un poste hors LAN/VPN, la page doit être refusée (middleware `lan-only`).

Si `healthz` répond `"pdf":false` : *Containers* → `guide-prof-guide-1` → *Logs*.
Cause la plus probable : le conteneur ne joint pas `wiki.intra.acarts.be` (résolution DNS
interne depuis Docker). Dans ce cas, mettre `OUTLINE_URL` sur l'adresse interne du
conteneur Outline, si les deux stacks partagent le réseau `traefik`.

## Mises à jour

- **Contenu du guide** : rien à faire, on modifie Outline ; le PDF est régénéré à la
  visite suivante (vérification au plus une fois par minute).
- **Version sur la couverture, mise en page** : modifier `guide.yaml` / `templates/`,
  pousser sur `main`, puis Portainer → stack → **Pull and redeploy**.

## Retour arrière

Portainer → stack `guide-prof` → **Stop** (ou *Delete*). Aucun autre service n'en dépend.

## Accès Internet : guide-prof.acarts.be

Le guide est publié via le tunnel Cloudflare existant (`acarts-boulez`), sur le modèle de
`sign.acarts.be`. Outline n'est pas exposé. **Connexion Microsoft obligatoire** : comptes
@acarts.be de l'organisation, élèves (`…eleve@acarts.be`) exclus. Le LAN
(`guide.intra.acarts.be`) reste sans connexion. Détails : `acanet/docs/api/guide-prof-v1.md` §2.

1. **Entra ID → Inscriptions d'applications → Nouvelle inscription** « Guide du professeur »
   - Comptes de cet annuaire organisationnel uniquement
   - URI de redirection (Web) : `https://guide-prof.acarts.be/auth/callback`
   - Authentification → URL de déconnexion du canal frontal : `https://guide-prof.acarts.be/`
   - Certificats et secrets → nouveau secret client (noter sa date d'expiration)
   - Autorisations : `openid`, `profile`, `email` (Microsoft Graph, déléguées) — consentement administrateur
2. **Portainer → stack guide-prof → Environment variables** :

   | Variable | Valeur |
   |---|---|
   | `GUIDE_PUBLIC_HOST` | `guide-prof.acarts.be` |
   | `ENTRA_TENANT_ID` | ID de l'annuaire (tenant) |
   | `ENTRA_CLIENT_ID` | ID d'application (client) |
   | `ENTRA_CLIENT_SECRET` | valeur du secret client |
   | `SESSION_SECRET` | `openssl rand -hex 32` |

   puis **Pull and redeploy**. Tant que ces variables manquent, l'accès public répond 503.
3. **boulez, cloudflared** : ajouter à la configuration déployée la route
   (`infra-intra/proxy/cloudflared/config.yml`) :
   ```yaml
   - hostname: guide-prof.acarts.be
     service: http://traefik:9080
   ```
   puis `cloudflared tunnel route dns acarts-boulez guide-prof.acarts.be` et redémarrer cloudflared.
4. **Contrôles** (depuis la 4G, hors VPN) :
   - `https://guide-prof.acarts.be/` → page de connexion Microsoft ;
   - compte prof → le guide ; compte `.eleve@` → « Accès réservé au personnel » ;
   - `https://guide.intra.acarts.be/` (LAN) → toujours sans connexion.

"""Connexion Microsoft Entra ID (OpenID Connect, code + PKCE) pour l'accès Internet.

Règles d'accès :
- **sans connexion** uniquement pour les hôtes de AUTH_EXEMPT_HOSTS (ex. guide.intra.acarts.be,
  joignable seulement depuis le LAN/VPN), et jamais si la requête porte l'en-tête
  « X-Guide-Acces: public », posé par Traefik sur le routeur Internet ;
- sinon, connexion obligatoire : compte de **notre** organisation Microsoft (tid vérifié),
  adresse @acarts.be, **pas** les élèves (…eleve@acarts.be).

Si la connexion n'est pas configurée (variables ENTRA_* absentes), les hôtes non exemptés
sont refusés (503) : on n'ouvre jamais le guide par défaut.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import logging
import os
import secrets
from dataclasses import dataclass, field
from urllib.parse import urlencode

import jwt
import requests
from flask import (Blueprint, Flask, Response, current_app, redirect, render_template,
                   request, session)

log = logging.getLogger("guide.auth")

DOMAINE_AUTORISE = "@acarts.be"
SUFFIXE_ELEVE = ".eleve@acarts.be"
ENTETE_PUBLIC = "X-Guide-Acces"
CHEMINS_LIBRES = ("/healthz", "/auth/", "/static/", "/fonts/", "/robots.txt")
SESSION_JOURS = 90


def adresse_autorisee(email: str | None) -> bool:
    """Personnel de l'Académie : @acarts.be, élèves exclus."""
    e = (email or "").strip().lower()
    return e.endswith(DOMAINE_AUTORISE) and not e.endswith(SUFFIXE_ELEVE) and e.count("@") == 1


@dataclass
class EntraConfig:
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    public_url: str = ""                       # ex. https://guide-prof.acarts.be
    exempt_hosts: set[str] = field(default_factory=set)

    @classmethod
    def from_env(cls) -> "EntraConfig":
        hosts = os.environ.get("AUTH_EXEMPT_HOSTS", "guide.intra.acarts.be,localhost,127.0.0.1")
        return cls(
            tenant_id=os.environ.get("ENTRA_TENANT_ID", "").strip(),
            client_id=os.environ.get("ENTRA_CLIENT_ID", "").strip(),
            client_secret=os.environ.get("ENTRA_CLIENT_SECRET", "").strip(),
            public_url=os.environ.get("GUIDE_PUBLIC_URL", "").strip().rstrip("/"),
            exempt_hosts={h.strip().lower() for h in hosts.split(",") if h.strip()},
        )

    @property
    def enabled(self) -> bool:
        return all((self.tenant_id, self.client_id, self.client_secret, self.public_url))

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_url}/auth/callback"

    @property
    def authority(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}"

    @property
    def issuer(self) -> str:
        return f"{self.authority}/v2.0"


class EntraClient:
    """Échanges avec Microsoft. Isolé pour pouvoir être simulé dans les tests."""

    def __init__(self, cfg: EntraConfig):
        self.cfg = cfg
        self._jwks = jwt.PyJWKClient(f"{cfg.authority}/discovery/v2.0/keys", cache_keys=True,
                                     lifespan=3600, timeout=10) if cfg.enabled else None

    def authorize_url(self, state: str, nonce: str, challenge: str) -> str:
        return f"{self.cfg.authority}/oauth2/v2.0/authorize?" + urlencode({
            "client_id": self.cfg.client_id, "response_type": "code",
            "redirect_uri": self.cfg.redirect_uri, "response_mode": "query",
            "scope": "openid profile email", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })

    def exchange_code(self, code: str, verifier: str) -> str:
        """Code d'autorisation → id_token (JWT brut)."""
        r = requests.post(f"{self.cfg.authority}/oauth2/v2.0/token", timeout=15, data={
            "client_id": self.cfg.client_id, "client_secret": self.cfg.client_secret,
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": self.cfg.redirect_uri, "code_verifier": verifier,
            "scope": "openid profile email",
        })
        r.raise_for_status()
        return r.json()["id_token"]

    def signing_key(self, token: str):
        assert self._jwks is not None
        return self._jwks.get_signing_key_from_jwt(token).key

    def validate(self, id_token: str, nonce: str) -> dict:
        claims = jwt.decode(
            id_token, self.signing_key(id_token), algorithms=["RS256"],
            audience=self.cfg.client_id, issuer=self.cfg.issuer, leeway=60,
            options={"require": ["exp", "iat", "aud", "iss", "nonce", "tid"]},
        )
        if not secrets.compare_digest(str(claims.get("nonce")), nonce):
            raise jwt.InvalidTokenError("nonce")
        if claims.get("tid") != self.cfg.tenant_id:
            raise jwt.InvalidTokenError("tid")
        return claims


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _next_path(value: str | None) -> str:
    """Retour après connexion : chemin local uniquement (pas de redirection ouverte)."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


bp = Blueprint("auth", __name__)


def _cfg() -> EntraConfig:
    return current_app.extensions["entra_config"]


def _client() -> EntraClient:
    return current_app.extensions["entra_client"]


def connexion_requise() -> bool:
    if request.headers.get(ENTETE_PUBLIC, "").lower() == "public":
        return True
    host = request.host.split(":")[0].lower()
    return host not in _cfg().exempt_hosts


def utilisateur() -> dict | None:
    user = session.get("user")
    return user if isinstance(user, dict) and adresse_autorisee(user.get("email")) else None


@bp.get("/auth/login")
def login():
    if not _cfg().enabled:
        return render_template("acces.html", titre="Connexion indisponible",
                               message="La connexion Microsoft n'est pas configurée."), 503
    verifier = _b64(secrets.token_bytes(32))
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    session["oidc"] = {"state": state, "nonce": nonce, "verifier": verifier,
                       "next": _next_path(request.args.get("next"))}
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    return redirect(_client().authorize_url(state, nonce, challenge))


@bp.get("/auth/callback")
def callback():
    pending = session.pop("oidc", None)
    if request.args.get("error"):
        log.info("Connexion annulée ou refusée par Microsoft : %s", request.args.get("error"))
        return render_template("acces.html", titre="Connexion interrompue",
                               message="La connexion Microsoft n'a pas abouti.", reessayer=True), 400
    if not pending or not secrets.compare_digest(request.args.get("state", ""), pending["state"]):
        return render_template("acces.html", titre="Session expirée",
                               message="La demande de connexion a expiré.", reessayer=True), 400
    try:
        claims = _client().validate(_client().exchange_code(request.args.get("code", ""),
                                                           pending["verifier"]), pending["nonce"])
    except (requests.RequestException, jwt.PyJWTError, KeyError, ValueError) as e:
        log.warning("Échec de la validation de connexion : %s", e.__class__.__name__)
        return render_template("acces.html", titre="Connexion impossible",
                               message="La connexion n'a pas pu être vérifiée.", reessayer=True), 400

    email = (claims.get("preferred_username") or claims.get("email") or claims.get("upn") or "").lower()
    if not adresse_autorisee(email):
        log.info("Accès refusé : %s", email)
        session.clear()
        return render_template("acces.html", titre="Accès réservé au personnel",
                               message="Le Guide du professeur est réservé au personnel de "
                                       "l'Académie (adresse @acarts.be).", deconnexion=True), 403

    session.clear()
    session.permanent = True
    session["user"] = {"email": email, "nom": claims.get("name") or email}
    log.info("Connexion : %s", email)
    return redirect(pending["next"])


@bp.get("/auth/logout")
def logout():
    session.clear()
    cfg = _cfg()
    if cfg.enabled:
        return redirect(f"{cfg.authority}/oauth2/v2.0/logout?"
                        + urlencode({"post_logout_redirect_uri": cfg.public_url + "/"}))
    return redirect("/")


def init_auth(app: Flask, cfg: EntraConfig | None = None, client: EntraClient | None = None) -> None:
    cfg = cfg or EntraConfig.from_env()
    app.extensions["entra_config"] = cfg
    app.extensions["entra_client"] = client or EntraClient(cfg)

    secret = os.environ.get("SESSION_SECRET", "")
    if cfg.enabled and len(secret) < 32:
        raise RuntimeError("SESSION_SECRET (32 caractères minimum) est requis quand la connexion Entra est active.")
    app.config.update(
        SECRET_KEY=secret or secrets.token_hex(32),
        SESSION_COOKIE_NAME="guide_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=cfg.public_url.startswith("https://"),
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=dt.timedelta(days=SESSION_JOURS),
    )
    app.register_blueprint(bp)

    @app.before_request
    def _controle_acces():
        if request.path.startswith(CHEMINS_LIBRES) or not connexion_requise():
            return None
        if not cfg.enabled:
            return Response("Accès Internet non configuré.", 503,
                            {"Content-Type": "text/plain; charset=utf-8"})
        if utilisateur() is None:
            return redirect("/auth/login?" + urlencode({"next": request.full_path.rstrip("?")}))
        return None

    @app.after_request
    def _entetes(resp: Response) -> Response:
        resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        if connexion_requise():
            resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @app.get("/robots.txt")
    def _robots():
        return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")

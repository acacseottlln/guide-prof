"""Connexion Entra : fournisseur Microsoft simulé (clé RSA de test, aucun appel réseau)."""
from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask

from auth import EntraClient, EntraConfig, adresse_autorisee, init_auth

ROOT = Path(__file__).resolve().parents[1]
TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PUBLIC = "guide-prof.acarts.be"
CLE = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FauxEntra(EntraClient):
    """Remplace les échanges réseau : le « code » reçu porte directement les claims voulues."""

    def __init__(self, cfg):
        super().__init__(EntraConfig())          # pas de client JWKS réseau
        self.cfg = cfg
        self.claims: dict = {}

    def exchange_code(self, code, verifier):
        return jwt.encode(self.claims, CLE, algorithm="RS256", headers={"kid": "test"})

    def signing_key(self, token):
        return CLE.public_key()


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    cfg = EntraConfig(tenant_id=TENANT, client_id=CLIENT, client_secret="s",
                      public_url=f"https://{PUBLIC}", exempt_hosts={"guide.intra.acarts.be"})
    faux = FauxEntra(cfg)
    app = Flask(__name__, template_folder=str(ROOT / "templates" / "web"))
    init_auth(app, cfg, faux)

    @app.get("/")
    def accueil():
        return "guide"

    @app.get("/guide-du-professeur.pdf")
    def pdf():
        return "pdf"

    @app.get("/healthz")
    def healthz():
        return "ok"

    return app.test_client(), faux


def claims(email="prof@acarts.be", nonce=None, tid=TENANT, aud=CLIENT, exp_dans=600):
    now = int(time.time())
    return {"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "aud": aud, "tid": tid,
            "iat": now, "exp": now + exp_dans, "nonce": nonce, "preferred_username": email,
            "name": "Prof Test"}


def connecter(client, faux, **kw):
    r = client.get("/auth/login?next=/guide-du-professeur.pdf", base_url=f"https://{PUBLIC}")
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["Location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == [f"https://{PUBLIC}/auth/callback"]
    faux.claims = claims(nonce=q["nonce"][0], **kw)
    return client.get(f"/auth/callback?code=x&state={q['state'][0]}", base_url=f"https://{PUBLIC}")


@pytest.mark.parametrize("email,ok", [
    ("prof@acarts.be", True), ("PROF@ACARTS.BE", True),
    ("jean.dupont.eleve@acarts.be", False), ("x@gmail.com", False),
    ("x@acarts.be.evil.com", False), ("a@b@acarts.be", False), ("", False), (None, False),
])
def test_regle_adresse(email, ok):
    assert adresse_autorisee(email) is ok


def test_lan_sans_connexion(ctx):
    client, _ = ctx
    assert client.get("/", base_url="https://guide.intra.acarts.be").data == b"guide"


def test_internet_redirige_vers_connexion(ctx):
    client, _ = ctx
    r = client.get("/guide-du-professeur.pdf", base_url=f"https://{PUBLIC}")
    assert r.status_code == 302 and r.headers["Location"].startswith("/auth/login?next=")


def test_entete_traefik_force_la_connexion_meme_avec_hote_lan(ctx):
    client, _ = ctx
    r = client.get("/", base_url="https://guide.intra.acarts.be", headers={"X-Guide-Acces": "public"})
    assert r.status_code == 302


def test_healthz_libre(ctx):
    client, _ = ctx
    assert client.get("/healthz", base_url=f"https://{PUBLIC}").status_code == 200


def test_connexion_prof_puis_acces(ctx):
    client, faux = ctx
    r = connecter(client, faux)
    assert r.status_code == 302 and r.headers["Location"] == "/guide-du-professeur.pdf"
    r = client.get("/guide-du-professeur.pdf", base_url=f"https://{PUBLIC}")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "private, no-store"
    assert "noindex" in r.headers["X-Robots-Tag"]


def test_eleve_refuse(ctx):
    client, faux = ctx
    r = connecter(client, faux, email="jean.dupont.eleve@acarts.be")
    assert r.status_code == 403
    assert client.get("/", base_url=f"https://{PUBLIC}").status_code == 302


@pytest.mark.parametrize("kw", [{"tid": "autre-tenant"}, {"aud": "autre-appli"}, {"exp_dans": -3600}])
def test_jeton_invalide_refuse(ctx, kw):
    client, faux = ctx
    assert connecter(client, faux, **kw).status_code == 400
    assert client.get("/", base_url=f"https://{PUBLIC}").status_code == 302


def test_mauvais_nonce_refuse(ctx):
    client, faux = ctx
    r = client.get("/auth/login", base_url=f"https://{PUBLIC}")
    state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
    faux.claims = claims(nonce="pas-le-bon")
    assert client.get(f"/auth/callback?code=x&state={state}", base_url=f"https://{PUBLIC}").status_code == 400


def test_state_inconnu_refuse(ctx):
    client, faux = ctx
    client.get("/auth/login", base_url=f"https://{PUBLIC}")
    assert client.get("/auth/callback?code=x&state=forge", base_url=f"https://{PUBLIC}").status_code == 400


@pytest.mark.parametrize("cible,attendu", [("//evil.com", "/"), ("https://evil.com", "/"), ("/ok", "/ok")])
def test_pas_de_redirection_ouverte(ctx, cible, attendu):
    client, faux = ctx
    r = client.get(f"/auth/login?next={cible}", base_url=f"https://{PUBLIC}")
    q = parse_qs(urlparse(r.headers["Location"]).query)
    faux.claims = claims(nonce=q["nonce"][0])
    r = client.get(f"/auth/callback?code=x&state={q['state'][0]}", base_url=f"https://{PUBLIC}")
    assert r.headers["Location"] == attendu


def test_non_configure_refuse_internet(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    app = Flask(__name__, template_folder=str(ROOT / "templates" / "web"))
    init_auth(app, EntraConfig(exempt_hosts={"guide.intra.acarts.be"}))
    app.add_url_rule("/", "a", lambda: "guide")
    c = app.test_client()
    assert c.get("/", base_url=f"https://{PUBLIC}").status_code == 503
    assert c.get("/", base_url="https://guide.intra.acarts.be").status_code == 200

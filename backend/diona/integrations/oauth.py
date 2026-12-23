"""Authorisation-code OAuth. Passwords are never collected."""
import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import urlencode

from ..config import get_settings
from ..security import sign, unsign
from .base import call

G = "https://www.googleapis.com/auth/"
FLOWS = {
    "gmail": ("google", [G + "gmail.send", G + "gmail.readonly"]),
    "gcal": ("google", [G + "calendar.events", G + "calendar.readonly"]),
    "youtube": ("google", [G + "youtube.upload", G + "youtube.readonly"]),
    "instagram": ("meta", ["instagram_basic", "instagram_content_publish", "instagram_manage_comments",
                           "instagram_manage_messages", "instagram_manage_insights", "pages_show_list"]),
    "facebook": ("meta", ["pages_manage_posts", "pages_read_engagement", "pages_messaging", "pages_show_list"]),
    "linkedin": ("linkedin", ["w_organization_social", "r_organization_admin"]),
    "x": ("x", ["tweet.read", "tweet.write", "users.read", "offline.access"]),
}


def _app(vendor: str) -> tuple[str, str, str, str]:
    s = get_settings()
    v = s.meta_graph_version
    return {
        "google": (s.google_client_id, s.google_client_secret,
                   "https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token"),
        "meta": (s.meta_app_id, s.meta_app_secret, f"https://www.facebook.com/{v}/dialog/oauth",
                 f"https://graph.facebook.com/{v}/oauth/access_token"),
        "linkedin": (s.linkedin_client_id, s.linkedin_client_secret,
                     "https://www.linkedin.com/oauth/v2/authorization", "https://www.linkedin.com/oauth/v2/accessToken"),
        "x": (s.x_client_id, s.x_client_secret, "https://x.com/i/oauth2/authorize", "https://api.x.com/2/oauth2/token"),
    }[vendor]


def redirect_uri() -> str:
    return f"{get_settings().public_base_url}/api/oauth/callback"


def _verifier(nonce: str) -> str:
    """PKCE verifier derived server-side, so it never appears in a URL."""
    return hmac.new(get_settings().secret_key.encode(), nonce.encode(), hashlib.sha256).hexdigest()


def start_url(provider: str) -> str:
    vendor, scopes = FLOWS[provider]
    client_id, _, authorize, _ = _app(vendor)
    if not client_id:
        raise LookupError(f"no OAuth app configured for {vendor}; set its client id and secret")
    nonce = secrets.token_urlsafe(24)
    params = {"client_id": client_id, "redirect_uri": redirect_uri(), "response_type": "code",
              "scope": ("," if vendor == "meta" else " ").join(scopes),
              "state": sign({"p": provider, "n": nonce}, 600, "oauth")}
    if vendor == "google":
        params |= {"access_type": "offline", "prompt": "consent"}
    if vendor == "x":
        challenge = base64.urlsafe_b64encode(hashlib.sha256(_verifier(nonce).encode()).digest()).rstrip(b"=").decode()
        params |= {"code_challenge": challenge, "code_challenge_method": "S256"}
    return f"{authorize}?{urlencode(params)}"


def exchange(code: str, state: str) -> tuple[str, dict]:
    claims = unsign(state, "oauth")
    provider = claims["p"]
    vendor = FLOWS[provider][0]
    client_id, secret, _, token_url = _app(vendor)
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(), "client_id": client_id}
    kwargs = {}
    if vendor == "x":
        data["code_verifier"] = _verifier(claims["n"])
        kwargs["auth"] = (client_id, secret)
    else:
        data["client_secret"] = secret
    tokens = call("POST", token_url, data=data, **kwargs).json()
    return provider, _tokens(vendor, tokens)


def _tokens(vendor: str, response: dict) -> dict:
    out = {k: response[k] for k in ("access_token", "refresh_token") if k in response}
    if vendor == "x" and "expires_in" in response:  # Google adapters refresh on every use instead
        out["expires_at"] = time.time() + int(response["expires_in"])
    return out


def refresh(provider: str, refresh_token: str) -> dict:
    vendor = FLOWS[provider][0]
    client_id, secret, _, token_url = _app(vendor)
    data = {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id}
    return _tokens(vendor, call("POST", token_url, data=data, auth=(client_id, secret)).json())

"""Public mode sign-in: StatRails is the OAuth authorization server for MCP
clients (Claude Code's `/mcp`), and hands the actual login to Google.

Flow: the MCP client registers (dynamic client registration) and calls
/authorize. `authorize()` stores the client's request under a random `state`
and sends the browser to Google (`openid email`, PKCE). Google redirects to
GET /oauth/google/callback, which exchanges Google's code at Google's token
endpoint, checks the ID-token claims (verified email, invited and enabled
account, pinned `sub`), and redirects to the MCP client with a StatRails
authorization code. The SDK's /token handler then exchanges that code (and
checks the client's PKCE verifier) through this provider.

The ID token is read without checking its signature: it arrives directly
from Google's token endpoint over TLS in response to our own request (OpenID
Connect Core 3.1.3.7). Its `iss`, `aud` and `exp` are still checked.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

import httpx
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from statrails.server.accounts import Accounts, new_secret, sha256

log = logging.getLogger("statrails.oauth")

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CALLBACK_PATH = "/oauth/google/callback"


@dataclass(frozen=True)
class PublicConfig:
    """Settings for public mode (STATRAILS_AUTH=google)."""

    public_url: str  # e.g. https://api.statrails.com (no trailing slash)
    google_client_id: str
    google_client_secret: str
    data_notice_url: str = "https://github.com/statrails/statrails/blob/main/docs/collaborators.md#data-notice"

    def __post_init__(self):
        object.__setattr__(self, "public_url", self.public_url.rstrip("/"))

    @property
    def resource_url(self) -> str:
        return f"{self.public_url}/mcp"

    @property
    def callback_url(self) -> str:
        return f"{self.public_url}{CALLBACK_PATH}"

    @property
    def host(self) -> str:
        return urlparse(self.public_url).netloc


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt_claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _page(status: int, title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
        f"<body><h1>{html.escape(title)}</h1><p>{html.escape(body)}</p></body></html>",
        status_code=status,
    )


class GoogleProxyProvider:
    """OAuthAuthorizationServerProvider backed by the account store, with Google as the identity provider."""

    def __init__(self, accounts: Accounts, config: PublicConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.accounts = accounts
        self.config = config
        self.transport = transport  # tests pass an httpx.MockTransport standing in for Google

    # ------------------------------------------------------------ clients

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = self.accounts.get_client(client_id)
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.accounts.put_client(client_info.client_id, client_info.model_dump(mode="json", exclude_none=True))

    # ---------------------------------------------------------- authorize

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != self.config.resource_url:
            raise AuthorizeError("invalid_target", f"This server only issues tokens for {self.config.resource_url}.")
        state, verifier = new_secret(), new_secret()
        self.accounts.put_pending_login(state, client.client_id,
                                        {"params": params.model_dump(mode="json"), "verifier": verifier})
        query = {
            "client_id": self.config.google_client_id,
            "redirect_uri": self.config.callback_url,
            "response_type": "code",
            "scope": "openid email",
            "state": state,
            "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{GOOGLE_AUTHORIZE_URL}?{urlencode(query)}"

    async def google_callback(self, request: Request) -> Response:
        """GET /oauth/google/callback: finish the Google sign-in and redirect to the MCP client."""
        q = request.query_params
        pending = self.accounts.pop_pending_login(q.get("state", ""))
        if pending is None:
            return _page(400, "Sign-in expired", "This sign-in link has expired or was already used. "
                         "Start again from your MCP client (/mcp in Claude Code).")
        client_id, data = pending
        if q.get("error") or not q.get("code"):
            return _page(403, "Sign-in cancelled", "Google did not complete the sign-in.")
        claims = await self._google_claims(q["code"], data["verifier"])
        if claims is None:
            return _page(502, "Sign-in failed", "Could not complete the sign-in with Google. Try again.")
        verified = claims.get("email_verified") in (True, "true")
        email = self.accounts.sign_in(claims.get("email", ""), claims.get("sub", "")) if verified else None
        if email is None:
            log.info("sign-in refused for %s (verified=%s)", claims.get("email"), verified)
            return _page(403, "Not invited", "This Google account is not invited to StatRails, or its access "
                         "was disabled. Ask the StatRails operator for an invitation.")
        params = AuthorizationParams.model_validate(data["params"])
        code = new_secret()
        self.accounts.put_auth_code(code, client_id, email, {
            "scopes": params.scopes or [],
            "code_challenge": params.code_challenge,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "resource": params.resource,
        })
        log.info("sign-in ok for %s", email)
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
                                status_code=302)

    async def _google_claims(self, code: str, verifier: str) -> dict | None:
        """Exchange Google's code; return the ID-token claims, or None."""
        form = {
            "code": code,
            "client_id": self.config.google_client_id,
            "client_secret": self.config.google_client_secret,
            "redirect_uri": self.config.callback_url,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        }
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15) as http:
                resp = await http.post(GOOGLE_TOKEN_URL, data=form)
            if resp.status_code != 200:
                log.warning("Google token endpoint returned %s", resp.status_code)
                return None
            claims = _jwt_claims(resp.json()["id_token"])
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            log.warning("Google token exchange failed: %s", type(e).__name__)
            return None
        aud = claims.get("aud")
        aud_ok = aud == self.config.google_client_id or (isinstance(aud, list) and self.config.google_client_id in aud)
        if claims.get("iss") not in GOOGLE_ISSUERS or not aud_ok or float(claims.get("exp", 0)) < time.time():
            log.warning("Google ID token rejected (iss/aud/exp)")
            return None
        return claims

    # -------------------------------------------------------------- codes

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        row = self.accounts.get_auth_code(authorization_code, client.client_id)
        if row is None:
            return None
        d = row["data"]
        return AuthorizationCode(
            code=authorization_code, scopes=d["scopes"], expires_at=row["expires_at"], client_id=client.client_id,
            code_challenge=d["code_challenge"], redirect_uri=d["redirect_uri"],
            redirect_uri_provided_explicitly=d["redirect_uri_provided_explicitly"], resource=d.get("resource"),
            subject=row["email"],
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if not self.accounts.delete_auth_code(authorization_code.code):  # single use
            raise TokenError("invalid_grant", "Authorization code already used.")
        if not self.accounts.is_enabled(authorization_code.subject or ""):
            raise TokenError("invalid_grant", "Account is disabled.")
        return self._tokens(client.client_id, authorization_code.subject, authorization_code.scopes)

    def _tokens(self, client_id: str, email: str, scopes: list[str]) -> OAuthToken:
        t = self.accounts.issue_tokens(client_id, email, scopes, self.config.resource_url)
        return OAuthToken(access_token=t["access_token"], token_type="Bearer", expires_in=t["expires_in"],
                          refresh_token=t["refresh_token"], scope=" ".join(scopes) or None)

    # ------------------------------------------------------------- tokens

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        row = self.accounts.refresh_token(refresh_token)
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=row["client_id"], scopes=row["scopes"],
                            expires_at=int(row["expires_at"]), resource=row["resource"], subject=row["email"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        if self.accounts.refresh_token(refresh_token.token) is None:
            raise TokenError("invalid_grant", "Refresh token is no longer valid.")
        self.accounts.revoke_refresh(sha256(refresh_token.token))  # rotate: the old one stops working
        return self._tokens(client.client_id, refresh_token.subject, scopes or refresh_token.scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self.accounts.access_token(token)
        if row is None:
            return None
        return AccessToken(token=token, client_id=row["client_id"], scopes=row["scopes"],
                           expires_at=int(row["expires_at"]), resource=self.config.resource_url, subject=row["email"])

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.accounts.revoke_token(token.token)

"""GitHub App installation tokens for harness-owned publishing.

The App's private key stays in a file outside every repository
(HARNESS_GH_APP_PRIVATE_KEY_PATH, owner-only permissions). A short JWT
signed with it mints an installation token limited to the four publishing
permissions; the token is cached and renewed before it expires (GitHub
issues them for one hour). Tokens are kept in memory only, are never put
in a URL, argument or log, and every token issued is registered so the
pre-commit secret scan looks for it.
"""

from __future__ import annotations

import os
import stat
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx
import jwt

API = "https://api.github.com"
PERMISSIONS = {"administration": "write", "contents": "write", "issues": "write", "metadata": "read"}
RENEW_BEFORE_S = 600
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
           "User-Agent": "verified-delivery-harness"}
_ISSUED: set[str] = set()


class AppAuthError(Exception):
    pass


def issued_tokens() -> list[str]:
    """Every installation token minted in this process (for secret scans)."""
    return sorted(_ISSUED)


def read_private_key(path) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        raise AppAuthError("HARNESS_GH_APP_PRIVATE_KEY_PATH does not name a file")
    if p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise AppAuthError("GitHub App private key must be readable by its owner only (chmod 600)")
    return p.read_text()


class AppTokens:
    """Installation tokens for one GitHub App installation."""

    def __init__(self, app_id, installation_id, private_key, api=API, transport=None,
                 clock=time.time, retries=3, sleep=time.sleep):
        if not str(app_id).strip() or not str(installation_id).strip().isdigit():
            raise AppAuthError("HARNESS_GH_APP_ID and a numeric HARNESS_GH_APP_INSTALLATION_ID are required")
        self.app_id = str(app_id).strip()
        self.installation_id = str(installation_id).strip()
        self._key = private_key
        self.api = api.rstrip("/")
        self.clock = clock
        self.retries = retries
        self.sleep = sleep
        self._client = httpx.Client(transport=transport, timeout=20, headers=HEADERS)
        self._lock = threading.Lock()
        self._token = None
        self._expires = 0.0
        self.minted = 0

    @classmethod
    def from_env(cls, **kw):
        return cls(os.getenv("HARNESS_GH_APP_ID", ""), os.getenv("HARNESS_GH_APP_INSTALLATION_ID", ""),
                   read_private_key(os.getenv("HARNESS_GH_APP_PRIVATE_KEY_PATH", "")),
                   api=os.getenv("HARNESS_GH_API_URL", API), **kw)

    def app_jwt(self) -> str:
        now = int(self.clock())
        try:
            # iat 60 s in the past tolerates clock drift; GitHub allows up to 10 minutes.
            return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": self.app_id}, self._key, algorithm="RS256")
        except (ValueError, TypeError, jwt.PyJWTError) as exc:
            raise AppAuthError("GitHub App private key is not a valid RSA key") from exc

    def _request(self, method, path, auth, **kw):
        """Bounded retries for transient failures; permanent errors stop at once."""
        for attempt in range(self.retries):
            try:
                response = self._client.request(method, self.api + path,
                                                headers={"Authorization": f"Bearer {auth}"}, **kw)
            except httpx.TransportError as exc:
                if attempt == self.retries - 1:
                    raise AppAuthError(f"GitHub API unreachable for {path}") from exc
            else:
                if response.status_code < 400:
                    return response.json()
                if response.status_code < 500 and response.status_code != 429:
                    message = ""
                    try:
                        message = str(response.json().get("message", ""))[:120]
                    except ValueError:
                        pass
                    raise AppAuthError(f"GitHub API {method} {path} refused ({response.status_code}): {message}")
                if attempt == self.retries - 1:
                    raise AppAuthError(f"GitHub API {method} {path} failed ({response.status_code})")
            self.sleep(2 ** attempt)
        raise AssertionError("unreachable")

    def token(self) -> str:
        """A token valid for at least RENEW_BEFORE_S more seconds."""
        with self._lock:
            if self._token is None or self._expires - self.clock() < RENEW_BEFORE_S:
                body = self._request("POST", f"/app/installations/{self.installation_id}/access_tokens",
                                     self.app_jwt(), json={"permissions": PERMISSIONS})
                token = body.get("token")
                if not isinstance(token, str) or not token:
                    raise AppAuthError("GitHub returned no installation token")
                granted = body.get("permissions") or {}
                missing = [k for k, v in PERMISSIONS.items() if granted.get(k) not in (v, "write")]
                if missing:
                    raise AppAuthError("installation token lacks permissions: " + ", ".join(missing))
                _ISSUED.add(token)
                self._token = token
                self._expires = datetime.fromisoformat(body["expires_at"]).timestamp()
                self.minted += 1
            return self._token

    def invalidate(self):
        """Mint afresh on next use (e.g. after creating a repository)."""
        with self._lock:
            self._token = None

    def app(self) -> dict:
        return self._request("GET", "/app", self.app_jwt())

    def installation(self) -> dict:
        return self._request("GET", f"/app/installations/{self.installation_id}", self.app_jwt())

    def bot_identity(self) -> tuple[str, str, dict]:
        """(name, email, app) GitHub attributes commits to for this App's bot user."""
        app = self.app()
        name = f"{app['slug']}[bot]"
        user = self._request("GET", f"/users/{name}", self.token())
        return name, f"{user['id']}+{name}@users.noreply.github.com", app

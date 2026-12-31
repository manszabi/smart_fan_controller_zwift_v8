"""Zwift HTTPS API – OAuth2 token lifecycle and REST calls."""
from __future__ import annotations

import json
import logging
import time
from typing import Any, cast

import requests

from .decoder import _parse_protobuf_player_state

log = logging.getLogger("zwift_api_polling")

ZWIFT_AUTH_URL = (
    "https://secure.zwift.com/auth/realms/zwift/protocol/openid-connect/token"
)
ZWIFT_API_BASE = "https://us-or-rly101.zwift.com"
ZWIFT_CLIENT_ID = "Zwift_Mobile_Link"

# How many seconds before expiry to proactively refresh the token
TOKEN_REFRESH_BUFFER = 30  # seconds


class RateLimitError(Exception):
    """Raised when the Zwift API returns HTTP 429.

    ``retry_after`` holds the seconds the server asked for, None without a
    usable Retry-After header.
    """

    def __init__(self, resp: requests.Response) -> None:
        super().__init__("Rate limited (429)")
        value = resp.headers.get("Retry-After", "")
        self.retry_after = float(value) if value.isdecimal() else None


class AuthExpiredError(Exception):
    """Raised when the Zwift API rejects the access token (HTTP 401).

    The token can be revoked or invalidated before its advertised expiry
    (e.g. a login from another device, a server-side session reset). The
    polling loop answers it with a forced token refresh instead of
    retrying with the same dead token until the expiry time passes.
    """


class ZwiftAuth:
    """Authenticates with Zwift and manages access/refresh tokens in memory."""

    def __init__(self, username: str, password: str, *, debug: bool = False):
        self._username = username
        self._password = password
        self._debug = debug
        self._access_token: str = ""
        self._refresh_token: str = ""
        self._expires_at: float = 0.0  # Unix timestamp when access_token expires
        # Session: TLS connection reuse between login + token refresh
        # (consistent with ZwiftAPIClient)
        self._session = requests.Session()

    def login(self) -> None:
        """Perform initial username/password authentication."""
        data = {
            "client_id": ZWIFT_CLIENT_ID,
            "grant_type": "password",
            "username": self._username,
            "password": self._password,
        }
        resp = self._session.post(ZWIFT_AUTH_URL, data=data, timeout=15)
        resp.raise_for_status()
        self._store_tokens(resp.json())
        log.debug("Bejelentkezés sikeres / Login successful")

    def close(self) -> None:
        self._session.close()

    def ensure_valid_token(self) -> None:
        """Refresh the access token proactively if it is close to expiry."""
        if time.time() >= self._expires_at - TOKEN_REFRESH_BUFFER:
            self._refresh()

    def invalidate(self) -> None:
        """Mark the access token expired: the next ensure_valid_token() refreshes."""
        self._expires_at = 0.0

    @property
    def access_token(self) -> str:
        return self._access_token

    def _refresh(self) -> None:
        """Attempt a token refresh; re-authenticates on failure."""
        log.debug("Token frissítése / Refreshing token …")
        try:
            data = {
                "client_id": ZWIFT_CLIENT_ID,
                "grant_type": "refresh_token",
                "refresh_token": self._refresh_token,
            }
            resp = self._session.post(ZWIFT_AUTH_URL, data=data, timeout=15)
            resp.raise_for_status()
            self._store_tokens(resp.json())
            log.debug("Token frissítve / Token refreshed")
        except (requests.RequestException, ValueError) as exc:
            # ValueError: token-less refresh response (_store_tokens) – the
            # right move is re-login here too, not endless refresh attempts
            log.warning(
                f"⚠️  Token frissítés sikertelen, újra bejelentkezés / "
                f"Token refresh failed, re-logging in: {exc}"
            )
            self.login()

    def _store_tokens(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise ValueError(
                f"Váratlan Zwift auth válasz ({type(payload).__name__})"
            )
        token = payload.get("access_token")
        if not token:
            # E.g. a Keycloak error response ({"error": "invalid_grant"}) –
            # raise a clean, readable error instead of a raw KeyError
            detail = payload.get("error_description") or payload.get("error") or "?"
            raise ValueError(f"Zwift auth válaszból hiányzik az access_token ({detail})")
        self._access_token = token
        self._refresh_token = payload.get("refresh_token", "")
        expires_in = int(payload.get("expires_in", 3600))
        self._expires_at = time.time() + expires_in


class ZwiftAPIClient:
    """Thin wrapper around the Zwift HTTPS REST API."""

    def __init__(self, auth: ZwiftAuth, *, debug: bool = False):
        self._auth = auth
        self._stale_world: int | None = None
        self._debug = debug
        self._session = requests.Session()

    def _headers(self) -> dict[str, str]:
        """Base headers without Accept – callers add their own Accept if needed."""
        return {
            "Authorization": f"Bearer {self._auth.access_token}",
            "Zwift-Api-Version": "2.6",
        }

    def _json_headers(self) -> dict[str, str]:
        """Headers for endpoints that support JSON responses."""
        h = self._headers()
        h["Accept"] = "application/json"
        return h

    def get_profile(self) -> dict[str, Any]:
        """Return the authenticated user's profile (contains ``id``)."""
        url = f"{ZWIFT_API_BASE}/api/profiles/me"
        resp = self._session.get(url, headers=self._json_headers(), timeout=10)
        resp.raise_for_status()
        return resp.json()

    def get_player_state(self, world_id: int, rider_id: int) -> dict[str, Any] | None:
        """Return the latest player state dict or *None* if not riding.

        Tries the relay/worlds endpoint which returns real-time protobuf data.
        Falls back gracefully when the player is not in a world.
        The relay endpoint only supports protobuf; JSON is never requested.
        """
        url = f"{ZWIFT_API_BASE}/relay/worlds/{world_id}/players/{rider_id}"
        resp = self._session.get(url, headers=self._headers(), timeout=10)
        if resp.status_code == 404:
            self._stale_world = world_id
            return None  # try profile discovery on the next scheduled poll
        if resp.status_code == 406:
            return None  # relay endpoint does not support the requested format
        if resp.status_code == 429:
            raise RateLimitError(resp)
        if resp.status_code == 401:
            raise AuthExpiredError("Access token rejected (401)")
        resp.raise_for_status()

        if log.isEnabledFor(logging.DEBUG):
            content_type = resp.headers.get("Content-Type", "")
            log.debug(
                f"Player state response | Content-Type: {content_type!r} | "
                f"bytes[:64]: {resp.content[:64]!r}"
            )
        state = _parse_protobuf_player_state(resp.content)
        if state is not None and state["riderId"] == rider_id:
            self._stale_world = None
            return state
        return None

    def get_active_world(self, rider_id: int) -> int | None:
        """Try to determine the world the rider is currently in (1=Watopia etc.).

        Queries the activities endpoint and returns the worldId of the most
        recent activity (which is not necessarily still in progress – a
        stale world is caught by get_player_state() answering 404, after
        which the caller re-discovers), or *None* if there is none.
        Falls back to the profile endpoint when the activities response is not
        valid JSON (e.g. protobuf) or contains no worldId.
        """
        # Alternate discovery sources instead of hammering a stale world.
        # Only one profile retry per miss, so activities can recover too.
        if self._stale_world is not None:
            stale = self._stale_world
            profile_world = self._get_world_from_profile(rider_id)
            self._stale_world = None
            if profile_world and profile_world != stale:
                return profile_world
            return None
        url = f"{ZWIFT_API_BASE}/api/profiles/{rider_id}/activities"
        params = {"limit": 1}
        resp = self._session.get(
            url, headers=self._json_headers(), params=params, timeout=10
        )
        if resp.status_code in (404, 204):
            return self._get_world_from_profile(rider_id)
        if resp.status_code == 429:
            raise RateLimitError(resp)
        if resp.status_code == 401:
            raise AuthExpiredError("Access token rejected (401)")
        resp.raise_for_status()

        content_type = resp.headers.get("Content-Type", "")
        activities = None
        if "application/json" in content_type:
            try:
                activities = resp.json()
            except json.JSONDecodeError as exc:
                log.debug(
                    f"JSON decode error on activities: {exc} | "
                    f"Content-Type: {content_type} | "
                    f"bytes[:64]: {resp.content[:64]!r}"
                )
        else:
            log.debug(
                f"Non-JSON activities response | Content-Type: {content_type!r} | "
                f"bytes[:64]: {resp.content[:64]!r}"
            )

        if activities:
            latest = cast(Any, activities[0] if isinstance(activities, list) else activities)
            world_id = latest.get("worldId") or latest.get("world_id")
            if world_id:
                return world_id

        # Fallback: try the profile endpoint which may carry a current worldId
        return self._get_world_from_profile(rider_id)

    def _get_world_from_profile(self, rider_id: int) -> int | None:
        """Return the worldId from the rider's profile endpoint, or *None*."""
        url = f"{ZWIFT_API_BASE}/api/profiles/{rider_id}"
        try:
            resp = self._session.get(url, headers=self._json_headers(), timeout=10)
            if resp.status_code == 429:
                raise RateLimitError(resp)
            if resp.status_code == 401:
                raise AuthExpiredError("Access token rejected (401)")
            if resp.status_code != 200:
                return None
            content_type = resp.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                log.debug(
                    f"Non-JSON profile response | Content-Type: {content_type!r} | "
                    f"bytes[:64]: {resp.content[:64]!r}"
                )
                return None
            profile: Any = resp.json()
            if not isinstance(profile, dict):
                return None
            prof = cast(dict[str, Any], profile)
            return prof.get("worldId") or prof.get("world_id") or None
        except (json.JSONDecodeError, requests.RequestException):
            return None

    def close(self) -> None:
        self._session.close()

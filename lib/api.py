import time
import requests
from lib.models import Stream


class DispatcharrAPIError(Exception):
    """Raised for unrecoverable Dispatcharr API errors."""

    def __init__(self, status_code: int, endpoint: str, message: str):
        self.status_code = status_code
        self.endpoint = endpoint
        self.message = message
        super().__init__(
            f"HTTP {status_code} on {endpoint}: {message}"
        )


# Sentinel used internally to detect 401 re-auth loops
_REAUTH_SENTINEL = object()


class DispatcharrClient:
    """
    HTTP client for the Dispatcharr REST API.

    All API calls go through _request(), which handles:
    - Bearer token auth (with automatic re-auth on 401)
    - Retry with exponential backoff on 429 / 5xx
    - dry_run mode: GET calls always execute; POST/DELETE return stubs
    """

    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        dry_run: bool = False,
    ):
        self.base_url = url.rstrip("/")
        self.username = username
        self.password = password
        self.dry_run = dry_run
        self.token: str | None = None
        self.session = requests.Session()
        # Track re-auth attempts per request to prevent infinite loops
        self._in_reauth = False

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def authenticate(self) -> None:
        """Obtain a Bearer token from POST /api/accounts/login/."""
        url = f"{self.base_url}/api/accounts/login/"
        try:
            resp = self.session.post(
                url,
                json={"username": self.username, "password": self.password},
                timeout=15,
            )
        except requests.ConnectionError as exc:
            raise DispatcharrAPIError(0, url, f"Connection refused: {exc}") from exc
        except requests.Timeout as exc:
            raise DispatcharrAPIError(0, url, f"Request timed out: {exc}") from exc

        if resp.status_code not in (200, 201):
            raise DispatcharrAPIError(
                resp.status_code,
                url,
                resp.text[:500],
            )

        data = resp.json()
        # Token may be under "token" or "access" depending on Dispatcharr version
        self.token = data.get("token") or data.get("access") or data.get("key")
        if not self.token:
            raise DispatcharrAPIError(
                resp.status_code,
                url,
                f"No token in login response. Keys present: {list(data.keys())}",
            )
        self.session.headers.update({"Authorization": f"Bearer {self.token}"})

    # ------------------------------------------------------------------
    # Core HTTP layer
    # ------------------------------------------------------------------

    def _request(self, method: str, path: str, _reauth_attempt: bool = False, **kwargs) -> dict:
        """
        Execute an HTTP request against the Dispatcharr API.

        - In dry_run mode, POST/DELETE/PATCH/PUT return a stub response without
          making network calls. GET always executes so matching uses real data.
        - Retries up to 3 times (1s, 2s, 4s backoff) on 429 or 5xx.
        - Re-authenticates once on 401, then retries the original request.
        """
        url = f"{self.base_url}{path}"
        upper = method.upper()

        # Dry-run: skip mutating calls
        if self.dry_run and upper in ("POST", "DELETE", "PATCH", "PUT"):
            return {"id": 0, "name": "dry-run", "_dry_run": True}

        kwargs.setdefault("timeout", 30)

        last_error: DispatcharrAPIError | None = None
        for attempt in range(3):
            try:
                resp = self.session.request(upper, url, **kwargs)
            except requests.ConnectionError as exc:
                raise DispatcharrAPIError(0, path, f"Connection error: {exc}") from exc
            except requests.Timeout as exc:
                raise DispatcharrAPIError(0, path, f"Request timed out: {exc}") from exc

            # Success range
            if resp.status_code < 400:
                if resp.status_code == 204 or not resp.content:
                    return {}
                try:
                    return resp.json()
                except ValueError:
                    return {}

            # 401 — re-authenticate once, then retry
            if resp.status_code == 401:
                if _reauth_attempt:
                    # Already tried re-auth; give up
                    raise DispatcharrAPIError(401, path, "Unauthorized even after re-authentication.")
                self.authenticate()
                return self._request(method, path, _reauth_attempt=True, **kwargs)

            # 429 or 5xx — retry with backoff
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = DispatcharrAPIError(resp.status_code, path, resp.text[:500])
                if attempt < 2:
                    time.sleep(2 ** attempt)  # 1s, 2s, (would be 4s but loop ends)
                    continue
                raise last_error

            # 4xx (non-401/429) — immediate failure
            raise DispatcharrAPIError(resp.status_code, path, resp.text[:500])

        # Should not reach here, but raise last known error
        if last_error:
            raise last_error
        raise DispatcharrAPIError(0, path, "Request failed after retries.")

    def _get_paginated(self, path: str) -> list[dict]:
        """Fetch all pages of a paginated endpoint, returning a flat list of results."""
        results = []
        # Determine separator for query string
        separator = "&" if "?" in path else "?"
        page = 1
        while True:
            data = self._request("GET", f"{path}{separator}page={page}")
            page_results = data.get("results", [])
            results.extend(page_results)
            if not data.get("next"):
                break
            page += 1
        return results

    # ------------------------------------------------------------------
    # Group methods
    # ------------------------------------------------------------------

    def list_groups(self) -> list[dict]:
        """Return all channel groups."""
        data = self._request("GET", "/api/channels/groups/")
        # May be paginated or a plain list
        if isinstance(data, list):
            return data
        return data.get("results", data.get("groups", []))

    def create_group(self, name: str) -> dict:
        """Create a channel group. Returns the created group dict (includes 'id')."""
        return self._request("POST", "/api/channels/groups/", json={"name": name})

    def delete_group(self, group_id: int) -> None:
        """Delete a channel group by ID."""
        self._request("DELETE", f"/api/channels/groups/{group_id}/")

    # ------------------------------------------------------------------
    # Channel methods
    # ------------------------------------------------------------------

    def list_channels(self) -> list[dict]:
        """Return all channels (all pages)."""
        return self._get_paginated("/api/channels/")

    def create_channel(self, payload: dict) -> dict:
        """
        Create a channel. payload example:
          {
            "name": "ESPN",
            "channel_number": "201",
            "channel_group_id": 5,
            "streams": [{"stream_id": 1042, "order": 1}, ...]
          }
        """
        return self._request("POST", "/api/channels/", json=payload)

    def delete_channel(self, channel_id: int) -> None:
        """Delete a channel by ID."""
        self._request("DELETE", f"/api/channels/{channel_id}/")

    # ------------------------------------------------------------------
    # Stream methods
    # ------------------------------------------------------------------

    def list_streams(self, provider_field: str = "provider") -> list[Stream]:
        """
        Fetch all streams (all pages) and return them as Stream dataclass instances.

        provider_field: the key on each stream dict that identifies the M3U account.
        Falls back to checking common alternatives if the specified key is absent.
        """
        raw = self._get_paginated("/api/m3u/streams/")
        streams = []
        warned_missing_provider = False

        for item in raw:
            stream_id = item.get("id", 0)
            name = item.get("name", "")

            # Resolve provider field — try configured name, then common alternatives
            provider_name = (
                item.get(provider_field)
                or item.get("provider")
                or item.get("account_name")
                or item.get("m3u_account")
                or ""
            )
            if not provider_name and not warned_missing_provider:
                warned_missing_provider = True
                # Caller (builder) will surface this warning
                provider_name = "__unknown__"

            streams.append(Stream(id=stream_id, name=name, provider_name=str(provider_name)))

        return streams

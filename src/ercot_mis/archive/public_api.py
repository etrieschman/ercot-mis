"""ERCOT's Public API: the archive of posted documents for products classified Public.

The repository takes the archive, not the API's JSON rows, so a public product arrives as
the original bytes, like an EWS one, and the archive keeps years of history. Access needs
the account's user name and password (traded for an ID token) and a subscription key; all
three come from ``load_secret`` and never reach a log. A listing gives a document id, a
posting time and a link, and no size, report group or operating date.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone

import requests

from ..clock import TZ
from ..config import SECRET_VARIABLES, ConfigError, load_secret
from .documents import CHUNK, RemoteDoc, posted_at, retrying
from .products import Product

TOKEN_URL = "https://ercotb2c.b2clogin.com/ercotb2c.onmicrosoft.com/B2C_1_PUBAPI-ROPC-FLOW/oauth2/v2.0/token"
# The public client id of ERCOT's B2C tenant, from the Public API user guide; not a secret.
CLIENT_ID = "fec253ea-0d06-4272-a5e6-b478baeecd70"
CATALOGUE_URL = "https://api.ercot.com/api/public-reports"
ARCHIVE_URL = f"{CATALOGUE_URL}/archive"

TOKEN_LIFETIME = timedelta(minutes=55)  # ERCOT's tokens last an hour
PAGE_SIZE = 1000
MIN_INTERVAL = 2.1  # seconds between calls: the API allows 30 a minute


class PublicApiError(RuntimeError):
    """The Public API refused a call; the message carries the HTTP status, never a credential."""


class _Transient(PublicApiError):
    """Throttled (HTTP 429) or a gateway error (5xx); retried."""


class PublicApiClient:
    """Lists and downloads the archived documents of a public product, paced to the API's rate limit."""

    def __init__(self, username: str, password: str, subscription_key: str, *, timeout: float = 300,
                 session: requests.Session | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._username, self._password, self._key = username, password, subscription_key
        self.timeout = timeout
        self.session = session or requests.Session()
        self._clock, self._sleep = clock, sleep
        self._token: str | None = None
        self._token_at: datetime | None = None
        self._last_call: float | None = None

    def __repr__(self) -> str:
        return "PublicApiClient()"

    @classmethod
    def from_secrets(cls) -> PublicApiClient:
        values = [load_secret(name) for name in SECRET_VARIABLES]
        missing = [name for name, value in zip(SECRET_VARIABLES, values) if not value]
        if missing:
            raise ConfigError(f"Missing {', '.join(missing)}: set them in .env or the Keychain (see README, Credentials).")
        return cls(*values)

    # ------------------------------------------------------------------ the Source interface

    def list_documents(self, product: Product, start: datetime | None = None, end: datetime | None = None) -> list[RemoteDoc]:
        """Every archived document of ``product`` posted within ``start`` and ``end``, oldest first."""
        params = {"size": PAGE_SIZE}
        if start is not None:
            params["postDatetimeFrom"] = _local(start)
        if end is not None:
            params["postDatetimeTo"] = _local(end)
        docs: list[RemoteDoc] = []
        page, pages = 1, 1
        while page <= pages:
            body = self._get(f"{ARCHIVE_URL}/{product.emil_id.lower()}", {**params, "page": page}).json()
            docs += parse_archive(body, product.emil_id)
            pages = int((body.get("_meta") or {}).get("totalPages") or 1)
            page += 1
        return sorted(docs, key=lambda d: (d.posted_at is None, d.posted_at, d.doc_id))

    def catalogue(self) -> list[dict]:
        """ERCOT's list of public products: each with its ``emilId``, ``name``, ``generationFrequency`` and ``archiveDuration`` (days kept)."""
        return self._get(CATALOGUE_URL, None).json()["_embedded"]["products"]

    def download(self, url: str) -> Iterator[bytes]:
        """The bytes of one archived document, in chunks."""
        with self._get(url, None, stream=True) as response:
            yield from response.iter_content(CHUNK)

    # ------------------------------------------------------------------ transport

    def token(self) -> str:
        """An ID token that is still valid: the one in hand, else a new one from the token endpoint."""
        now = datetime.now(timezone.utc)
        if self._token is None or self._token_at is None or now - self._token_at > TOKEN_LIFETIME:
            response = self.session.post(TOKEN_URL, timeout=self.timeout, data={
                "grant_type": "password", "username": self._username, "password": self._password,
                "response_type": "id_token", "scope": f"openid {CLIENT_ID} offline_access", "client_id": CLIENT_ID})
            if response.status_code != 200:
                # The reply body can echo the user name; only the status is reported.
                raise PublicApiError(f"HTTP {response.status_code} from the token endpoint; check the Public API user name and password")
            self._token, self._token_at = response.json()["id_token"], now
        return self._token

    def _get(self, url: str, params: dict | None, stream: bool = False) -> requests.Response:
        return retrying(lambda: self._get_once(url, params, stream), (requests.RequestException, _Transient))

    def _get_once(self, url: str, params: dict | None, stream: bool) -> requests.Response:
        for fresh in (False, True):
            self._pace()
            response = self.session.get(url, params=params, stream=stream, timeout=self.timeout, headers={
                "Authorization": f"Bearer {self.token()}", "Ocp-Apim-Subscription-Key": self._key})
            if response.status_code == 401 and not fresh:
                self._token = None  # the token expired early; one more try with a new one
                continue
            break
        if response.status_code == 429 or response.status_code >= 500:
            raise _Transient(f"HTTP {response.status_code}")
        if response.status_code != 200:
            raise PublicApiError(f"HTTP {response.status_code}")
        return response

    def _pace(self) -> None:
        now = self._clock()
        if self._last_call is not None and now - self._last_call < MIN_INTERVAL:
            self._sleep(MIN_INTERVAL - (now - self._last_call))
        self._last_call = self._clock()


def parse_archive(body: dict, emil_id: str) -> list[RemoteDoc]:
    """The documents of one page of an archive listing."""
    docs = []
    for item in body.get("archives") or []:
        name = item.get("friendlyName") or ""
        docs.append(RemoteDoc(
            report_type_id=None, doc_id=str(item["docId"]), file_name=name, report_group="", operating_date="",
            posted_at=posted_at(item.get("postDatetime")), size_bytes=0, format="zip",
            url=((item.get("_links") or {}).get("endpoint") or {}).get("href") or f"{ARCHIVE_URL}/{emil_id.lower()}?download={item['docId']}"))
    return docs


def _local(t: datetime) -> str:
    """A time bound as the API reads it: ERCOT local time without an offset."""
    if t.tzinfo is None:
        raise ValueError("Public API time bounds must be timezone-aware datetimes")
    return t.astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S")

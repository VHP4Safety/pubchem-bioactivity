"""Client for the PubChem PUG-REST API.

Only three PUG-REST calls are used: name -> CIDs, CID -> title, and CID -> assay summary
(the bioactivity table). Results are cached, upstream calls are rate limited, and a few
example compounds are bundled as snapshots so the service still answers when PubChem is down.
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from cachetools import TTLCache

from app.config import Settings

log = logging.getLogger("pubchem")

# PubChem's assay summary columns, mapped to the field names this service returns.
# "Panel Member ID" and "RNAi" are left out: they are almost always empty.
COLUMNS = {
    "AID": "aid",
    "SID": "sid",
    "CID": "cid",
    "Activity Outcome": "outcome",
    "Target Accession": "target_accession",
    "Target GeneID": "target_geneid",
    "Activity Value [uM]": "activity_value_um",
    "Activity Name": "activity_name",
    "Assay Name": "assay_name",
    "Assay Type": "assay_type",
    "PubMed ID": "pmid",
}
INT_FIELDS = {"aid", "sid", "cid", "pmid"}


class PubChemError(Exception):
    """Base error; status_code is the HTTP status this service should answer with."""

    status_code = 502

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NotFound(PubChemError):
    status_code = 404


class Unavailable(PubChemError):
    status_code = 503


@dataclass
class BioactivityResult:
    cid: int
    title: str | None
    csv_text: str  # raw assay summary CSV; parsed per request to keep the cache small
    source: str  # "pubchem" or "snapshot"
    retrieved_at: str
    upstream_url: str

    def rows(self) -> list[dict]:
        return parse_assay_summary(self.csv_text)


@dataclass
class _Limiter:
    """At most `concurrency` calls in flight, and at least `interval` seconds between starts."""

    concurrency: int
    interval: float
    _sem: asyncio.Semaphore = field(init=False)
    _lock: asyncio.Lock = field(init=False)
    _last: float = field(init=False, default=0.0)

    def __post_init__(self):
        self._sem = asyncio.Semaphore(self.concurrency)
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        await self._sem.acquire()
        async with self._lock:
            wait = self._last + self.interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def __aexit__(self, *exc):
        self._sem.release()


def _to_value(name: str, raw: str):
    raw = raw.strip()
    if raw == "":
        return None
    if name in INT_FIELDS:
        try:
            return int(raw)
        except ValueError:
            return raw
    if name == "activity_value_um":
        try:
            return float(raw)
        except ValueError:
            return raw
    return raw


def parse_assay_summary(text: str) -> list[dict]:
    """Turn PubChem's assay summary CSV into a list of row dicts."""
    rows = []
    for record in csv.DictReader(io.StringIO(text)):
        row = {new: _to_value(new, record.get(old) or "") for old, new in COLUMNS.items()}
        row["aid_url"] = f"https://pubchem.ncbi.nlm.nih.gov/bioassay/{row['aid']}"
        rows.append(row)
    return rows


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class Snapshots:
    """Bundled assay summaries for a few example compounds (data/snapshots)."""

    def __init__(self, directory: Path):
        self.directory = directory
        index_file = directory / "index.json"
        self.index: dict[str, dict] = (
            json.loads(index_file.read_text()) if index_file.exists() else {}
        )

    def cid_for_name(self, name: str) -> int | None:
        key = name.strip().lower()
        for cid, meta in self.index.items():
            if key in (n.lower() for n in meta.get("names", [])):
                return int(cid)
        return None

    def load(self, cid: int) -> BioactivityResult | None:
        meta = self.index.get(str(cid))
        path = self.directory / f"CID{cid}.csv.gz"
        if meta is None or not path.exists():
            return None
        text = gzip.decompress(path.read_bytes()).decode("utf-8")
        return BioactivityResult(
            cid=cid,
            title=meta.get("title"),
            csv_text=text,
            source="snapshot",
            retrieved_at=meta.get("retrieved_at", ""),
            upstream_url=meta.get("upstream_url", ""),
        )


class PubChemClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.base = settings.pubchem_base.rstrip("/")
        self._http = httpx.AsyncClient(
            timeout=settings.timeout_seconds,
            transport=transport,
            headers={"User-Agent": "pubchem-bioactivity (VHP4Safety workshop service)"},
        )
        self._limiter = _Limiter(settings.max_concurrency, settings.min_interval_seconds)
        # Sized in bytes of CSV text, so one very large compound cannot exhaust memory.
        self._cache: TTLCache = TTLCache(
            maxsize=settings.cache_bytes,
            ttl=settings.cache_ttl_seconds,
            getsizeof=lambda r: max(len(r.csv_text), 1),
        )
        self._titles: TTLCache = TTLCache(maxsize=1000, ttl=settings.cache_ttl_seconds)
        # Bounded too: an evicted lock only means a rare duplicate upstream call.
        self._key_locks: TTLCache = TTLCache(maxsize=1000, ttl=600)
        self.snapshots = Snapshots(settings.snapshot_dir)
        self.upstream_calls = 0

    async def aclose(self):
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """One upstream call with rate limiting and retries on 503 / network errors.

        Returns the response for 2xx and 404; raises Unavailable or PubChemError otherwise.
        """
        url = f"{self.base}{path}"
        last_problem = "no response"
        for attempt in range(self.settings.max_retries + 1):
            if attempt:
                await asyncio.sleep(self.settings.backoff_seconds * 2 ** (attempt - 1))
            try:
                async with self._limiter:
                    self.upstream_calls += 1
                    started = time.monotonic()
                    resp = await self._http.request(method, url, **kwargs)
                log.info(
                    "upstream %s %s -> %s in %.2fs (%s)",
                    method,
                    path,
                    resp.status_code,
                    time.monotonic() - started,
                    resp.headers.get("X-Throttling-Control", "-"),
                )
            except httpx.TransportError as exc:
                last_problem = f"{type(exc).__name__}"
                log.warning("upstream %s %s failed: %s", method, path, last_problem)
                continue
            if resp.status_code in (200, 404):
                return resp
            if resp.status_code in (500, 502, 503, 504):
                last_problem = f"HTTP {resp.status_code}"
                continue
            raise PubChemError(f"PubChem answered HTTP {resp.status_code}")
        raise Unavailable(f"PubChem is not reachable right now ({last_problem})")

    async def resolve_name(self, name: str) -> list[int]:
        """Compound name -> PubChem CIDs. POST keeps any character in the name out of the URL."""
        try:
            resp = await self._request("POST", "/compound/name/cids/JSON", data={"name": name})
        except Unavailable:
            cid = self.snapshots.cid_for_name(name)
            if cid is not None:
                return [cid]
            raise
        if resp.status_code == 404:
            raise NotFound(f"No PubChem compound found for the name '{name}'")
        return list(resp.json().get("IdentifierList", {}).get("CID", []))

    async def title(self, cid: int) -> str:
        """The compound's PubChem title; raises NotFound if the CID does not exist."""
        if cid in self._titles:
            return self._titles[cid]
        resp = await self._request("GET", f"/compound/cid/{cid}/property/Title/JSON")
        if resp.status_code == 404:
            raise NotFound(f"No PubChem compound with CID {cid}")
        props = resp.json().get("PropertyTable", {}).get("Properties", [{}])
        title = props[0].get("Title") or f"CID {cid}"
        self._titles[cid] = title
        return title

    async def bioactivity(self, cid: int) -> BioactivityResult:
        """All bioactivity rows for a CID, from cache, PubChem or a bundled snapshot."""
        lock = self._key_locks.get(cid)
        if lock is None:
            lock = self._key_locks[cid] = asyncio.Lock()
        async with lock:  # concurrent requests for one CID share one upstream call
            if cid in self._cache:
                return self._cache[cid]
            try:
                result = await self._fetch(cid)
            except Unavailable:
                snapshot = self.snapshots.load(cid)
                if snapshot is None:
                    raise
                log.warning("serving snapshot for CID %s", cid)
                return snapshot
            if len(result.csv_text) < self.settings.cache_bytes:
                self._cache[cid] = result
            return result

    async def _fetch(self, cid: int) -> BioactivityResult:
        title = await self.title(cid)
        path = f"/compound/cid/{cid}/assaysummary/CSV"
        resp = await self._request("GET", path)
        # A 404 here means "no assay data" for a compound that exists (title lookup passed).
        text = "" if resp.status_code == 404 else resp.text
        return BioactivityResult(
            cid=cid,
            title=title,
            csv_text=text,
            source="pubchem",
            retrieved_at=_now(),
            upstream_url=f"{self.base}{path}",
        )

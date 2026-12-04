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
from dataclasses import dataclass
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


_MISSING = object()  # cache marker for "PubChem says this does not exist"


@dataclass
class BioactivityResult:
    cid: int
    title: str | None
    csv_gz: bytes  # gzip-compressed assay summary CSV; ~9x smaller than the text
    source: str  # "pubchem" or "snapshot"
    retrieved_at: str
    upstream_url: str


class _Limiter:
    """At most `concurrency` calls in flight, at least `interval` seconds between starts, and
    at most `max_waiting` callers queued; beyond that the caller gets Unavailable at once."""

    def __init__(self, concurrency: int, interval: float, max_waiting: int):
        self._interval = interval
        self._sem = asyncio.Semaphore(concurrency)
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._waiting = 0
        self._max_waiting = max_waiting

    async def __aenter__(self):
        if self._waiting >= self._max_waiting:
            raise Unavailable("The service is busy; please try again in a minute")
        self._waiting += 1
        try:
            await self._sem.acquire()
        finally:
            self._waiting -= 1
        try:
            async with self._lock:
                wait = self._last + self._interval - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
        except BaseException:
            self._sem.release()  # never leak a slot when cancelled while waiting
            raise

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
        return BioactivityResult(
            cid=cid,
            title=meta.get("title"),
            csv_gz=path.read_bytes(),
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
        self._limiter = _Limiter(
            settings.max_concurrency, settings.min_interval_seconds, settings.max_waiting
        )
        self._paused_until = 0.0
        ttl = settings.cache_ttl_seconds
        # Sized in compressed bytes, so a few very large compounds cannot exhaust memory.
        self._cache: TTLCache = TTLCache(
            maxsize=settings.cache_bytes, ttl=ttl, getsizeof=lambda r: max(len(r.csv_gz), 1)
        )
        self._parsed: TTLCache = TTLCache(maxsize=4, ttl=ttl)  # parsed rows of recent compounds
        self._titles: TTLCache = TTLCache(maxsize=2000, ttl=ttl)  # also remembers missing CIDs
        self._names: TTLCache = TTLCache(maxsize=2000, ttl=ttl)  # also remembers unknown names
        # Bounded too: an evicted lock only means a rare duplicate upstream call.
        self._key_locks: TTLCache = TTLCache(maxsize=1000, ttl=600)
        self.snapshots = Snapshots(settings.snapshot_dir)
        self.upstream_calls = 0

    async def aclose(self):
        await self._http.aclose()

    def _pause(self, reason: str):
        self._paused_until = time.monotonic() + self.settings.pause_seconds
        log.warning("PubChem asked us to slow down (%s); pausing upstream calls", reason)

    async def _request(self, method: str, path: str, **kwargs) -> tuple[int, bytes]:
        """One upstream call, rate limited, with the body capped in size.

        Returns (status, body) for 200 and 404. Raises Unavailable when PubChem is down, busy or
        throttling us: then all calls pause for a while instead of retrying, and the caller falls
        back to a snapshot where one exists.
        """
        if time.monotonic() < self._paused_until:
            raise Unavailable("PubChem is busy right now; please try again in a minute")
        url = f"{self.base}{path}"
        last_problem = "no response"
        for attempt in range(self.settings.max_retries + 1):
            if attempt:
                await asyncio.sleep(self.settings.backoff_seconds * 2 ** (attempt - 1))
            try:
                async with self._limiter:
                    self.upstream_calls += 1
                    started = time.monotonic()
                    async with self._http.stream(method, url, **kwargs) as resp:
                        body = bytearray()
                        async for chunk in resp.aiter_bytes():
                            body += chunk
                            if len(body) > self.settings.max_response_bytes:
                                raise PubChemError("PubChem's answer is too large to serve")
            except httpx.TransportError as exc:  # network trouble: retry a little
                last_problem = type(exc).__name__
                log.warning("upstream %s %s failed: %s", method, path, last_problem)
                continue
            throttle = resp.headers.get("X-Throttling-Control", "")
            log.info(
                "upstream %s %s -> %s in %.2fs (%s)",
                method,
                path,
                resp.status_code,
                time.monotonic() - started,
                throttle or "-",
            )
            if "Black" in throttle.split("Service status")[0]:
                self._pause("our request budget is used up")
            if resp.status_code in (200, 404):
                return resp.status_code, bytes(body)
            if resp.status_code in (500, 502, 503, 504):
                if resp.status_code == 503:
                    self._pause("HTTP 503")
                raise Unavailable(f"PubChem is not available right now (HTTP {resp.status_code})")
            raise PubChemError(f"PubChem answered HTTP {resp.status_code}")
        raise Unavailable(f"PubChem is not reachable right now ({last_problem})")

    async def resolve_name(self, name: str) -> list[int]:
        """Compound name -> PubChem CIDs. POST keeps any character in the name out of the URL."""
        key = name.strip().lower()
        cached = self._names.get(key)
        if cached is None:
            try:
                status, body = await self._request(
                    "POST", "/compound/name/cids/JSON", data={"name": name}
                )
            except Unavailable:
                cid = self.snapshots.cid_for_name(name)
                if cid is not None:
                    return [cid]
                raise
            cids = []
            if status == 200:
                raw = json.loads(body).get("IdentifierList", {}).get("CID", [])
                cids = [int(c) for c in raw if int(c) > 0]
            cached = self._names[key] = cids or _MISSING
        if cached is _MISSING:
            raise NotFound(f"No PubChem compound found for the name '{name}'")
        return cached

    async def title(self, cid: int) -> str:
        """The compound's PubChem title; raises NotFound if the CID does not exist."""
        cached = self._titles.get(cid)
        if cached is None:
            status, body = await self._request("GET", f"/compound/cid/{cid}/property/Title/JSON")
            if status == 404:
                cached = _MISSING
            else:
                props = json.loads(body).get("PropertyTable", {}).get("Properties", [{}])
                cached = props[0].get("Title") or f"CID {cid}"
            self._titles[cid] = cached
        if cached is _MISSING:
            raise NotFound(f"No PubChem compound with CID {cid}")
        return cached

    async def bioactivity(self, cid: int) -> BioactivityResult:
        """The bioactivity table for a CID, from cache, PubChem or a bundled snapshot."""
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
            if len(result.csv_gz) < self.settings.cache_bytes:
                self._cache[cid] = result
            return result

    async def rows(self, result: BioactivityResult) -> list[dict]:
        """Parsed rows; parsing runs in a thread and recent results are kept parsed."""
        key = (result.cid, result.source, result.retrieved_at)
        rows = self._parsed.get(key)
        if rows is None:
            rows = await asyncio.to_thread(_parse_gz, result.csv_gz)
            self._parsed[key] = rows
        return rows

    async def _fetch(self, cid: int) -> BioactivityResult:
        title = await self.title(cid)
        path = f"/compound/cid/{cid}/assaysummary/CSV"
        status, body = await self._request("GET", path)
        # A 404 here means "no assay data" for a compound that exists (title lookup passed).
        compressed = await asyncio.to_thread(gzip.compress, b"" if status == 404 else body, 6)
        return BioactivityResult(
            cid=cid,
            title=title,
            csv_gz=compressed,
            source="pubchem",
            retrieved_at=_now(),
            upstream_url=f"{self.base}{path}",
        )


def _parse_gz(data: bytes) -> list[dict]:
    return parse_assay_summary(gzip.decompress(data).decode("utf-8"))

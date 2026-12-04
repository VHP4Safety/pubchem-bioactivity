"""FastAPI app: PubChem bioactivity data for one compound, as JSON or CSV."""

import csv
import io
import logging
from collections import Counter
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import ROOT, Settings
from app.models import (
    BioactivityResponse,
    Compound,
    CompoundLookup,
    Outcome,
    Provenance,
)
from app.pubchem import PubChemClient, PubChemError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

STATIC = ROOT / "app" / "static"
MAX_CID = 2_147_483_647  # PubChem rejects larger IDs
CSV_FIELDS = [
    "aid",
    "aid_url",
    "sid",
    "cid",
    "outcome",
    "target_accession",
    "target_geneid",
    "activity_value_um",
    "activity_name",
    "assay_name",
    "assay_type",
    "pmid",
]

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.client = PubChemClient(settings)
    yield
    await app.state.client.aclose()


app = FastAPI(
    title="PubChem bioactivity",
    version=__version__,
    description=(
        "Returns the bioactivity data that PubChem holds for one compound: every assay it was "
        "tested in, the outcome, the target and the activity value. Look a compound up by "
        "PubChem CID or by name. Data come from the PubChem PUG-REST API; please cite PubChem "
        "when you use them. Built as the example tool for the VHP4Safety workshop on adding "
        "tools to the Virtual Human Platform."
    ),
    license_info={"name": "MIT", "url": "https://opensource.org/licenses/MIT"},
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path == "/" or request.url.path.startswith("/static"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'self' https://*.vhp4safety.nl",
        )
    return response


@app.exception_handler(PubChemError)
async def pubchem_error(request: Request, exc: PubChemError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


def _client(request: Request) -> PubChemClient:
    return request.app.state.client


def _csv_safe(value):
    """Stop spreadsheet programs from running a text cell as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


@app.get("/health", tags=["service"], summary="Liveness check")
async def health():
    return {"status": "ok", "version": __version__}


@app.get(
    "/compound",
    response_model=CompoundLookup,
    tags=["bioactivity"],
    summary="Find the PubChem CID(s) for a compound name",
)
async def compound(
    request: Request,
    name: Annotated[str, Query(min_length=1, max_length=200, examples=["bisphenol A"])],
):
    client = _client(request)
    cids = await client.resolve_name(name)
    title = await client.title(cids[0]) if cids else None
    return CompoundLookup(name=name, cids=cids, title=title)


@app.get(
    "/bioactivity",
    response_model=BioactivityResponse,
    tags=["bioactivity"],
    summary="Bioactivity data for one compound",
    responses={
        200: {"content": {"text/csv": {}}, "description": "JSON, or CSV with format=csv"},
        400: {"description": "Give exactly one of cid or name"},
        404: {"description": "Compound not found"},
        503: {"description": "PubChem unreachable and no bundled snapshot for this compound"},
    },
)
async def bioactivity(
    request: Request,
    cid: Annotated[
        int | None, Query(ge=1, le=MAX_CID, description="PubChem CID", examples=[2244])
    ] = None,
    name: Annotated[
        str | None,
        Query(min_length=1, max_length=200, description="Compound name", examples=["aspirin"]),
    ] = None,
    outcome: Annotated[Outcome | None, Query(description="Only rows with this outcome")] = None,
    with_target: Annotated[bool, Query(description="Only rows that name a target")] = False,
    limit: Annotated[int, Query(ge=1, le=settings.max_limit)] = settings.default_limit,
    offset: Annotated[int, Query(ge=0)] = 0,
    format: Annotated[Literal["json", "csv"], Query()] = "json",
):
    if (cid is None) == (name is None):
        return JSONResponse(status_code=400, content={"detail": "Give exactly one of cid or name"})

    client = _client(request)
    other_cids: list[int] = []
    if cid is None:
        cids = await client.resolve_name(name)
        cid, other_cids = cids[0], cids[1:]

    result = await client.bioactivity(cid)
    rows = await client.rows(result)
    counts = Counter((r["outcome"] or "Unspecified").lower() for r in rows)

    if outcome:
        rows = [r for r in rows if (r["outcome"] or "unspecified").lower() == outcome]
    if with_target:
        rows = [r for r in rows if r["target_accession"] or r["target_geneid"]]
    n_rows = len(rows)
    page = rows[offset : offset + limit]

    if format == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for r in page:
            writer.writerow({k: _csv_safe(v) for k, v in r.items()})
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="pubchem_CID{cid}_bioactivity.csv"',
                "X-Data-Source": result.source,
            },
        )

    return BioactivityResponse(
        compound=Compound(
            cid=cid,
            title=result.title,
            url=f"https://pubchem.ncbi.nlm.nih.gov/compound/{cid}",
            other_cids=other_cids[:20],
        ),
        counts_by_outcome=dict(counts),
        n_rows=n_rows,
        offset=offset,
        limit=limit,
        rows=page,
        provenance=Provenance(
            source=result.source,
            upstream_url=result.upstream_url,
            retrieved_at=result.retrieved_at,
        ),
    )

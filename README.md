# PubChem bioactivity

A small web service that returns the bioactivity data PubChem holds for one compound: every assay
the compound was tested in, the outcome (active, inactive, inconclusive), the protein target and
the activity value. You look a compound up by name or by PubChem CID and get the result as JSON,
as CSV, or as a table in the browser.

It was built as the example tool for the VHP4Safety workshop "Co-Creating Content: Integrating
your tools and case studies into VHP" (Scientific Meeting, 21 January 2027). Participants who do
not bring their own tool use this one to practise adding a tool to the Virtual Human Platform.

- Instance: https://pubchem-bioactivity.vhp4safety.nl
- API documentation (OpenAPI): https://pubchem-bioactivity.vhp4safety.nl/docs
- Container image: `ghcr.io/vhp4safety/pubchem-bioactivity`

## Endpoints

| Method and path | What it returns |
|---|---|
| `GET /` | A search page with a results table and a CSV download |
| `GET /bioactivity?cid=2244` or `?name=aspirin` | Bioactivity rows for one compound |
| `GET /compound?name=bisphenol A` | The PubChem CID(s) that match a name |
| `GET /health` | `{"status": "ok"}` when the service is up |
| `GET /docs`, `GET /openapi.json` | Interactive API documentation and the OpenAPI description |

Options for `/bioactivity`:

- `outcome`: `active`, `inactive`, `inconclusive` or `unspecified`
- `with_target=true`: only rows that name a protein or gene target
- `limit` (1 to 10000, default 1000) and `offset`: paging
- `format=csv`: CSV instead of JSON

Examples:

```bash
curl "https://pubchem-bioactivity.vhp4safety.nl/bioactivity?name=bisphenol%20A&outcome=active&limit=5"
curl -o bpa.csv "https://pubchem-bioactivity.vhp4safety.nl/bioactivity?cid=6623&format=csv&limit=10000"
```

The JSON answer has the compound (CID, title, PubChem link), counts per outcome over all assays,
the number of rows that match the filters, the rows themselves, and a `provenance` block with the
PubChem URL that was called, when, and how to cite PubChem.

Each row has: `aid`, `aid_url`, `sid`, `cid`, `outcome`, `target_accession`, `target_geneid`,
`activity_value_um` (µM), `activity_name` (IC50, EC50, ...), `assay_name`, `assay_type` and `pmid`.

## Where the data come from

All data come from PubChem through its PUG-REST API, one call per compound:
`https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/<CID>/assaysummary/CSV`. Names are
resolved with `/compound/name/cids/JSON`. This is the same table as the "Biological Test Results"
section on a PubChem compound page.

PubChem asks for no more than 5 requests per second. The service keeps well under that: answers
are cached for 24 hours, at most two calls to PubChem run at once, and calls are spaced at least
0.25 s apart. When PubChem is busy (HTTP 503) the call is retried with a growing pause.

If PubChem cannot be reached, the service falls back to copies bundled in `data/snapshots/` for a
few example compounds (aspirin, bisphenol A, rotenone, tacrolimus and propylthiouracil). The
answer then says `"source": "snapshot"` and gives the date of the copy. Refresh the copies with
`python scripts/refresh_snapshots.py`.

Please cite PubChem when you use the data:

> Kim S, Chen J, Cheng T, et al. PubChem 2025 update. Nucleic Acids Res. 2025;53(D1):D1516-D1525.
> doi:10.1093/nar/gkae1059

PubChem records are contributed by depositors. Check the source assay (`aid_url`) for who
deposited it and any terms that apply. See the
[NCBI policies](https://www.ncbi.nlm.nih.gov/home/about/policies/).

## Run it

With Docker:

```bash
docker run --rm -p 8000:8000 ghcr.io/vhp4safety/pubchem-bioactivity:latest
# open http://localhost:8000
```

From source (Python 3.12):

```bash
uv venv && uv pip install -e ".[dev]"
uv run uvicorn app.main:app --reload
```

Settings are read from environment variables with the prefix `PCB_`, for example
`PCB_CACHE_TTL_SECONDS` or `PCB_PUBCHEM_BASE`. See `app/config.py`.

## Tests

```bash
uv run pytest            # unit and API tests, PubChem is mocked
uv run pytest -m live    # also checks the result against the real PubChem API
uv run ruff check . && uv run ruff format --check .
```

## Licence and citation

The code is MIT licensed (see `LICENSE`). To cite the service itself, see `CITATION.cff`.

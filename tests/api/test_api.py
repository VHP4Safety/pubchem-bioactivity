import csv
import io

import pytest


def test_health(api):
    assert api.get("/health").json()["status"] == "ok"


def test_index_page_and_csp(api):
    resp = api.get("/")
    assert resp.status_code == 200
    assert "PubChem bioactivity" in resp.text
    assert "default-src 'self'" in resp.headers["content-security-policy"]


def test_openapi_lists_endpoints(api):
    paths = api.get("/openapi.json").json()["paths"]
    assert {"/bioactivity", "/compound", "/health"} <= set(paths)


def test_bioactivity_by_cid(api):
    data = api.get("/bioactivity", params={"cid": 2244}).json()
    assert data["compound"]["title"] == "Aspirin"
    assert data["n_rows"] == 4
    assert data["counts_by_outcome"] == {"inactive": 1, "active": 2, "inconclusive": 1}
    assert data["provenance"]["source"] == "pubchem"
    assert "PubChem 2025 update" in data["provenance"]["citation"]


def test_bioactivity_by_name_reports_other_cids(api):
    data = api.get("/bioactivity", params={"name": "aspirin"}).json()
    assert data["compound"]["cid"] == 2244
    assert data["compound"]["other_cids"] == [9999]


def test_filters_and_paging(api):
    data = api.get(
        "/bioactivity", params={"cid": 2244, "outcome": "active", "with_target": True, "limit": 1}
    ).json()
    assert data["n_rows"] == 2
    assert len(data["rows"]) == 1
    assert data["counts_by_outcome"]["inactive"] == 1  # counts are before filters


def test_csv_output_escapes_formulas(api):
    resp = api.get("/bioactivity", params={"cid": 2244, "format": "csv"})
    assert resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(rows) == 4
    assert rows[2]["assay_name"] == "'=HYPERLINK(1)"


@pytest.mark.parametrize(
    "params",
    [
        {"cid": -1},
        {"cid": 0},
        {"cid": "abc"},
        {"cid": 2_147_483_648},
        {"name": "x" * 201},
        {"cid": 2244, "limit": 0},
        {"cid": 2244, "limit": 10_001},
        {"cid": 2244, "outcome": "maybe"},
        {"cid": 2244, "format": "xml"},
    ],
)
def test_invalid_input_rejected(api, params):
    assert api.get("/bioactivity", params=params).status_code == 422


def test_needs_exactly_one_of_cid_or_name(api):
    assert api.get("/bioactivity").status_code == 400
    assert api.get("/bioactivity", params={"cid": 2244, "name": "aspirin"}).status_code == 400


def test_unknown_name_is_404(api, mock_pubchem):
    mock_pubchem.post("/compound/name/cids/JSON").respond(404)
    resp = api.get("/bioactivity", params={"name": "notachemical"})
    assert resp.status_code == 404
    assert "notachemical" in resp.json()["detail"]


def test_pubchem_down_without_snapshot_is_503(api, mock_pubchem):
    mock_pubchem.get("/compound/cid/5/property/Title/JSON").respond(503)
    resp = api.get("/bioactivity", params={"cid": 5})
    assert resp.status_code == 503


def test_compound_lookup(api):
    data = api.get("/compound", params={"name": "aspirin"}).json()
    assert data == {"name": "aspirin", "cids": [2244, 9999], "title": "Aspirin"}

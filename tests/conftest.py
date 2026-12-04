import gzip
import json

import pytest
import respx
from fastapi.testclient import TestClient

BASE = "https://pubchem.test/rest/pug"

CSV_TEXT = (
    '"AID","Panel Member ID","SID","CID","Activity Outcome","Target Accession","Target GeneID",'
    '"Activity Value [uM]","Activity Name","Assay Name","Assay Type","PubMed ID","RNAi"\n'
    '1,"",87798,2244,"Inactive","","","","","Tumor cell line assay","Confirmatory","",""\n'
    '1000,"",87798,2244,"Active","P23219",5742,4.5,"IC50","COX-1 assay","Confirmatory",123,""\n'
    '2000,"",87798,2244,"Active","P35354",5743,30,"IC50","=HYPERLINK(1)","Other","",""\n'
    '3000,"",87798,2244,"Inconclusive","","","","","Screen","Screening","",""\n'
)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Settings pointing at a fake PubChem host and a temporary snapshot directory."""
    snap = tmp_path / "snapshots"
    snap.mkdir()
    (snap / "CID2244.csv.gz").write_bytes(gzip.compress(CSV_TEXT.encode()))
    (snap / "index.json").write_text(
        json.dumps(
            {
                "2244": {
                    "title": "Aspirin",
                    "names": ["Aspirin", "acetylsalicylic acid"],
                    "retrieved_at": "2026-12-04T00:00:00+00:00",
                    "upstream_url": f"{BASE}/compound/cid/2244/assaysummary/CSV",
                }
            }
        )
    )
    from app.config import Settings

    return Settings(
        pubchem_base=BASE,
        snapshot_dir=snap,
        min_interval_seconds=0,
        backoff_seconds=0,
        max_retries=2,
    )


@pytest.fixture
def mock_pubchem():
    with respx.mock(base_url=BASE, assert_all_called=False) as router:
        router.post("/compound/name/cids/JSON").respond(
            200, json={"IdentifierList": {"CID": [2244, 9999]}}
        )
        router.get("/compound/cid/2244/property/Title/JSON").respond(
            200, json={"PropertyTable": {"Properties": [{"CID": 2244, "Title": "Aspirin"}]}}
        )
        router.get("/compound/cid/2244/assaysummary/CSV").respond(200, text=CSV_TEXT)
        yield router


@pytest.fixture
def api(settings, mock_pubchem, monkeypatch):
    import app.main as main

    monkeypatch.setattr(main, "settings", settings)
    with TestClient(main.app) as client:
        yield client

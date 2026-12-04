"""Calls the real PubChem API. Run with: pytest -m live"""

import csv
import io

import httpx
import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.live

PUG = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"


def test_bisphenol_a_matches_pubchem_directly():
    from app.main import app

    with TestClient(app) as client:
        data = client.get("/bioactivity", params={"name": "bisphenol A", "limit": 10_000}).json()
    assert data["compound"]["cid"] == 6623
    direct = httpx.get(f"{PUG}/compound/cid/6623/assaysummary/CSV", timeout=60).text
    assert data["n_rows"] == len(list(csv.DictReader(io.StringIO(direct))))

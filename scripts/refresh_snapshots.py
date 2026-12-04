"""Refresh the bundled bioactivity snapshots in data/snapshots/.

The service serves these when PubChem cannot be reached, so a live demo keeps working.
Run from the repository root:  python scripts/refresh_snapshots.py
"""

import gzip
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

BASE = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
OUT = Path(__file__).resolve().parent.parent / "data" / "snapshots"

# Example compounds: two well-known ones plus one per VHP4Safety case study.
COMPOUNDS = {
    "aspirin": ["aspirin", "acetylsalicylic acid"],
    "bisphenol A": ["bisphenol A", "BPA"],
    "rotenone": ["rotenone"],  # Parkinson case study
    "tacrolimus": ["tacrolimus", "FK506"],  # kidney case study
    "propylthiouracil": ["propylthiouracil", "PTU"],  # thyroid case study
}


def get(client: httpx.Client, method: str, path: str, **kwargs) -> httpx.Response:
    time.sleep(0.3)  # stay far below PubChem's 5 requests/second
    resp = client.request(method, f"{BASE}{path}", **kwargs)
    resp.raise_for_status()
    return resp


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    index = {}
    with httpx.Client(timeout=60) as client:
        for name, names in COMPOUNDS.items():
            cid = get(client, "POST", "/compound/name/cids/JSON", data={"name": name}).json()[
                "IdentifierList"
            ]["CID"][0]
            title = get(client, "GET", f"/compound/cid/{cid}/property/Title/JSON").json()[
                "PropertyTable"
            ]["Properties"][0]["Title"]
            path = f"/compound/cid/{cid}/assaysummary/CSV"
            text = get(client, "GET", path).text
            (OUT / f"CID{cid}.csv.gz").write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
            index[str(cid)] = {
                "title": title,
                "names": sorted({title, *names}),
                "retrieved_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
                "upstream_url": f"{BASE}{path}",
                "n_rows": max(text.count("\n") - 1, 0),
            }
            print(f"CID {cid} {title}: {index[str(cid)]['n_rows']} rows")
    (OUT / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

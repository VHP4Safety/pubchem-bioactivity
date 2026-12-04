import asyncio

import httpx
import pytest

from app.pubchem import NotFound, PubChemClient, PubChemError, Unavailable, parse_assay_summary
from tests.conftest import CSV_TEXT


def test_parse_assay_summary_types_and_columns():
    rows = parse_assay_summary(CSV_TEXT)
    assert len(rows) == 4
    active = rows[1]
    assert active["aid"] == 1000
    assert active["sid"] == 87798
    assert active["activity_value_um"] == 4.5
    assert active["pmid"] == 123
    assert active["target_accession"] == "P23219"
    assert active["aid_url"] == "https://pubchem.ncbi.nlm.nih.gov/bioassay/1000"
    assert rows[0]["activity_value_um"] is None
    assert "rnai" not in active and "panel_member_id" not in active


async def test_bioactivity_from_pubchem(settings, mock_pubchem):
    client = PubChemClient(settings)
    result = await client.bioactivity(2244)
    assert result.source == "pubchem"
    assert result.title == "Aspirin"
    assert len(await client.rows(result)) == 4
    await client.aclose()


async def test_concurrent_requests_share_one_upstream_call(settings, mock_pubchem):
    client = PubChemClient(settings)
    results = await asyncio.gather(*(client.bioactivity(2244) for _ in range(15)))
    assert all(r.cid == 2244 for r in results)
    assert mock_pubchem.routes[2].call_count == 1  # assaysummary fetched once
    await client.aclose()


async def test_503_pauses_all_calls_and_uses_snapshot(settings, mock_pubchem):
    route = mock_pubchem.get("/compound/cid/2244/assaysummary/CSV").respond(503)
    client = PubChemClient(settings)
    assert (await client.bioactivity(2244)).source == "snapshot"
    assert route.call_count == 1  # no retry hammering on a 503
    calls = client.upstream_calls
    with pytest.raises(Unavailable):
        await client.title(5)  # paused: answered without calling PubChem
    assert client.upstream_calls == calls
    await client.aclose()


async def test_network_error_is_retried_once(settings, mock_pubchem):
    mock_pubchem.get("/compound/cid/2244/assaysummary/CSV").mock(
        side_effect=[httpx.ConnectError("blip"), httpx.Response(200, text=CSV_TEXT)]
    )
    client = PubChemClient(settings)
    assert (await client.bioactivity(2244)).source == "pubchem"
    await client.aclose()


async def test_unknown_names_and_cids_are_cached(settings, mock_pubchem):
    names = mock_pubchem.post("/compound/name/cids/JSON").respond(404)
    cids = mock_pubchem.get("/compound/cid/8/property/Title/JSON").respond(404)
    client = PubChemClient(settings)
    for _ in range(3):
        with pytest.raises(NotFound):
            await client.resolve_name("notachemical")
        with pytest.raises(NotFound):
            await client.title(8)
    assert names.call_count == 1 and cids.call_count == 1
    await client.aclose()


async def test_queue_is_capped(settings, mock_pubchem):
    settings.max_concurrency = 1
    settings.max_waiting = 2
    gate = asyncio.Event()

    async def slow(request):
        await gate.wait()
        return httpx.Response(200, json={"PropertyTable": {"Properties": [{"Title": "X"}]}})

    mock_pubchem.get(url__regex=r".*/property/Title/JSON").mock(side_effect=slow)
    client = PubChemClient(settings)
    tasks = [asyncio.create_task(client.title(n)) for n in range(10, 16)]
    await asyncio.sleep(0.05)
    gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    busy = [r for r in results if isinstance(r, Unavailable)]
    assert len(busy) == 3  # 1 in flight + 2 waiting, the other 3 told "busy"
    await client.aclose()


async def test_oversized_answer_is_refused(settings, mock_pubchem):
    settings.max_response_bytes = 100
    client = PubChemClient(settings)
    with pytest.raises(PubChemError):
        await client.bioactivity(2244)
    await client.aclose()


async def test_snapshot_when_pubchem_down(settings, mock_pubchem):
    mock_pubchem.get("/compound/cid/2244/property/Title/JSON").mock(
        side_effect=httpx.ConnectError("down")
    )
    client = PubChemClient(settings)
    result = await client.bioactivity(2244)
    assert result.source == "snapshot"
    assert len(await client.rows(result)) == 4
    await client.aclose()


async def test_unavailable_without_snapshot(settings, mock_pubchem):
    mock_pubchem.get("/compound/cid/5/property/Title/JSON").respond(503)
    client = PubChemClient(settings)
    with pytest.raises(Unavailable):
        await client.bioactivity(5)
    await client.aclose()


async def test_existing_compound_without_assays_gives_no_rows(settings, mock_pubchem):
    mock_pubchem.get("/compound/cid/7/property/Title/JSON").respond(
        200, json={"PropertyTable": {"Properties": [{"CID": 7, "Title": "X"}]}}
    )
    mock_pubchem.get("/compound/cid/7/assaysummary/CSV").respond(404, text="No assay data")
    client = PubChemClient(settings)
    result = await client.bioactivity(7)
    assert await client.rows(result) == []
    await client.aclose()


async def test_unknown_cid_is_not_found(settings, mock_pubchem):
    mock_pubchem.get("/compound/cid/8/property/Title/JSON").respond(404)
    client = PubChemClient(settings)
    with pytest.raises(NotFound):
        await client.bioactivity(8)
    await client.aclose()


async def test_name_lookup_posts_the_name_in_the_body(settings, mock_pubchem):
    client = PubChemClient(settings)
    assert await client.resolve_name("../../assay/aid/1") == [2244, 9999]
    request = mock_pubchem.routes[0].calls.last.request
    assert request.url.path.endswith("/compound/name/cids/JSON")
    assert b"name=..%2F..%2Fassay%2Faid%2F1" in request.content
    await client.aclose()


async def test_name_lookup_falls_back_to_snapshot_names(settings, mock_pubchem):
    mock_pubchem.post("/compound/name/cids/JSON").mock(side_effect=httpx.ConnectError("down"))
    client = PubChemClient(settings)
    assert await client.resolve_name("Acetylsalicylic Acid") == [2244]
    with pytest.raises(Unavailable):
        await client.resolve_name("caffeine")
    await client.aclose()

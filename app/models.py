from typing import Literal

from pydantic import BaseModel, Field

Outcome = Literal["active", "inactive", "inconclusive", "unspecified"]

PUBCHEM_CITATION = (
    "Kim S, Chen J, Cheng T, et al. PubChem 2025 update. "
    "Nucleic Acids Res. 2025;53(D1):D1516-D1525. doi:10.1093/nar/gkae1059"
)
DATA_TERMS = (
    "Data from PubChem (NCBI/NLM). PubChem records are contributed by depositors; "
    "check the source assay (aid_url) for its depositor and any terms of use. "
    "See https://www.ncbi.nlm.nih.gov/home/about/policies/"
)


class Row(BaseModel):
    aid: int | str | None = Field(description="PubChem BioAssay ID")
    aid_url: str
    sid: int | str | None = Field(description="PubChem Substance ID that was tested")
    cid: int | str | None
    outcome: str | None = Field(description="Active, Inactive, Inconclusive or Unspecified")
    target_accession: str | None = Field(description="Protein accession of the assay target")
    target_geneid: str | int | None
    activity_value_um: float | str | None = Field(description="Activity value in micromolar")
    activity_name: str | None = Field(description="e.g. IC50, EC50, Ki, AC50")
    assay_name: str | None
    assay_type: str | None = Field(description="Screening, Confirmatory, Summary or Other")
    pmid: int | str | None = Field(description="PubMed ID of the source publication")


class Compound(BaseModel):
    cid: int
    title: str | None
    url: str
    other_cids: list[int] = Field(
        default_factory=list, description="Other CIDs that matched the name, if any"
    )


class Provenance(BaseModel):
    source: Literal["pubchem", "snapshot"] = Field(
        description="'snapshot' means PubChem was unreachable and a bundled copy was used"
    )
    upstream_url: str
    retrieved_at: str
    citation: str = PUBCHEM_CITATION
    data_terms: str = DATA_TERMS


class BioactivityResponse(BaseModel):
    compound: Compound
    counts_by_outcome: dict[str, int] = Field(description="Counts over all rows, before filters")
    n_rows: int = Field(description="Rows matching the filters, before limit/offset")
    offset: int
    limit: int
    rows: list[Row]
    provenance: Provenance


class CompoundLookup(BaseModel):
    name: str
    cids: list[int]
    title: str | None = Field(description="PubChem title of the first CID")

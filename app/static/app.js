// Calls /bioactivity and fills the table. All values go in with textContent, never innerHTML.
(function () {
  const SHOW = 500;
  const $ = (id) => document.getElementById(id);

  function params() {
    const q = $("query").value.trim();
    const p = new URLSearchParams();
    if (/^\d+$/.test(q)) p.set("cid", q); else p.set("name", q);
    if ($("outcome").value) p.set("outcome", $("outcome").value);
    if ($("with_target").checked) p.set("with_target", "true");
    return p;
  }

  function cell(tr, value, cls) {
    const td = document.createElement("td");
    if (cls) td.className = cls;
    td.textContent = value === null || value === undefined ? "" : String(value);
    tr.appendChild(td);
    return td;
  }

  function link(td, href, text) {
    td.textContent = "";
    const a = document.createElement("a");
    a.href = href;
    a.rel = "noopener";
    a.target = "_blank";
    a.textContent = text;
    td.appendChild(a);
  }

  async function search(event) {
    event.preventDefault();
    const p = params();
    $("status").className = "";
    $("status").textContent = "Searching PubChem…";
    $("result").hidden = true;

    const jsonParams = new URLSearchParams(p);
    jsonParams.set("limit", String(SHOW));
    let data;
    try {
      const resp = await fetch("/bioactivity?" + jsonParams.toString());
      data = await resp.json();
      if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Invalid input");
    } catch (err) {
      $("status").className = "error";
      $("status").textContent = err.message;
      return;
    }

    const c = data.compound;
    $("compound").textContent = (c.title || "CID " + c.cid) + " (CID " + c.cid + ")";
    const counts = Object.entries(data.counts_by_outcome)
      .map(([k, v]) => v + " " + k).join(", ");
    $("summary").textContent = data.n_rows + " matching rows. All assays: " + (counts || "none") + ".";

    const csvParams = new URLSearchParams(p);
    csvParams.set("format", "csv");
    csvParams.set("limit", "10000");
    $("csv").href = "/bioactivity?" + csvParams.toString();

    const tbody = $("rows");
    tbody.replaceChildren();
    for (const r of data.rows) {
      const tr = document.createElement("tr");
      link(cell(tr, r.aid), r.aid_url, String(r.aid));
      cell(tr, r.outcome);
      cell(tr, r.target_accession || r.target_geneid);
      cell(tr, r.activity_name);
      cell(tr, r.activity_value_um, "num");
      cell(tr, r.assay_name);
      cell(tr, r.assay_type);
      const pm = cell(tr, r.pmid);
      if (r.pmid) link(pm, "https://pubmed.ncbi.nlm.nih.gov/" + encodeURIComponent(r.pmid) + "/", String(r.pmid));
      tbody.appendChild(tr);
    }
    $("more").textContent = data.n_rows > data.rows.length
      ? "Showing the first " + data.rows.length + " rows; download the CSV for all of them." : "";

    const prov = data.provenance;
    $("provenance").textContent =
      (prov.source === "snapshot" ? "PubChem is unreachable; showing a bundled copy from " : "Retrieved from PubChem at ") +
      prov.retrieved_at + ". Cite: " + prov.citation;

    $("status").textContent = "";
    $("result").hidden = false;
  }

  $("lookup").addEventListener("submit", search);
})();

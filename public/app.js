// Calls the FastAPI backend (same origin). Every value from the server is set with textContent, never innerHTML:
// the email text is untrusted.
let mode = "claim";
const $ = (id) => document.getElementById(id);
const status = $("status");

document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    mode = t.dataset.mode;
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("on", x === t));
    document.querySelectorAll("[data-show]").forEach((d) => (d.hidden = d.dataset.show !== mode));
  })
);

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

function table(headers, rows) {
  const t = el("table");
  const h = t.insertRow();
  headers.forEach((x) => h.appendChild(el("th", null, x)));
  rows.forEach((r) => {
    const tr = t.insertRow();
    r.forEach((c) => tr.appendChild(el("td", null, c)));
  });
  return t;
}

function tone(rec) {
  if (rec.startsWith("Straight through")) return "ok";
  if (rec.startsWith("Not found") || rec.startsWith("Not run")) return "warn";
  if (rec.startsWith("Needs a person")) return "person";
  return "info";
}

function render(data) {
  $("summary").textContent = data.summary || "";
  $("summary").appendChild(el("div", "hint", `Note written by: ${data.summary_source} · ${data.model_calls} model call(s)`));
  const flags = $("flags");
  flags.replaceChildren();
  const hidden = Object.entries(data.screen.hidden || {}).map(([k, n]) => `${n} ${k}`).join(", ");
  if (hidden) flags.appendChild(el("p", "flag", `Hidden before the model saw it: ${hidden}`));
  (data.screen.flags || []).forEach((f) => flags.appendChild(el("p", "flag", f)));

  const box = $("results");
  box.replaceChildren();
  data.results.forEach((r) => {
    const card = el("article", "card");
    const head = [r.claim_no, r.batch_no, r.product, r.qty_packs != null ? `${r.qty_packs} packs` : null].filter(Boolean).join(" · ");
    card.appendChild(el("div", "hint", head || r.kind));
    card.appendChild(el("div", `rec ${tone(r.recommendation)}`, r.recommendation));
    card.appendChild(el("div", "hint", `Decides: ${r.owner}`));
    if (r.reasons.length) {
      const ul = el("ul");
      r.reasons.forEach((x) => ul.appendChild(el("li", null, x)));
      card.appendChild(ul);
    }
    if (r.checks.length) {
      card.appendChild(el("h3", null, "Checks"));
      card.appendChild(table(["Rule", "Policy", "Result", "Detail"],
        r.checks.map((c) => [c.rule, c.clause, c.passed === true ? "pass" : c.passed === false ? "fail" : "a person", c.detail])));
    }
    if (r.evidence.length) {
      card.appendChild(el("h3", null, "Evidence"));
      card.appendChild(table(["File", "Row", "Values used"],
        r.evidence.map((e) => [e.file, e.row ?? "", Object.entries(e.values).map(([k, v]) => `${k}: ${v}`).join(" · ")])));
    }
    (r.clauses || []).forEach((c) => card.appendChild(el("p", "clause", `${c.clause}: ${c.text}`)));
    box.appendChild(card);
  });
  $("out").hidden = false;
}

$("run").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = mode === "claim"
    ? { claim_no: $("claim_no").value.trim() }
    : { text: $("text").value, stockist_code: $("stockist_code").value.trim(), claim_date: $("claim_date").value || null };
  body.approval = $("approval").value.trim() || null;
  if (!body.claim_no && !body.text) { status.textContent = "Enter a claim number or paste an email."; return; }
  status.textContent = "Checking…";
  $("go").disabled = true;
  $("out").hidden = true;
  try {
    const res = await fetch("/api/claim", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
    render(data);
    status.textContent = "";
  } catch (err) {
    status.textContent = `Error: ${err.message}`;
  } finally {
    $("go").disabled = false;
  }
});

// Calls the FastAPI backend (same origin). Every value from the server is set with textContent, never innerHTML:
// the email text is untrusted.
let mode = "claim";
const $ = (id) => document.getElementById(id);
const status = $("status");
const lastResult = {};   // each tab keeps its last answer; switching back shows it again

document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    mode = t.dataset.mode;
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("on", x === t));
    document.querySelectorAll("[data-show]").forEach((d) => (d.hidden = d.dataset.show !== mode));
    document.querySelectorAll("[data-show-not]").forEach((d) => (d.hidden = d.dataset.showNot.split(" ").includes(mode)));
    $("go").textContent = ["scheme", "allocation", "expiry"].includes(mode) ? "Show evidence" : "Check";
    status.textContent = "";
    hidePop();
    if (lastResult[mode]) render(lastResult[mode]);
    else $("out").hidden = true;
  })
);

// ---------- policy references: link + popover with the clause text ----------
let POLICIES = {};
// §7.1 p.4 · Sch 2 §2.5 · C&F agreement 6.3 p.2 · (6.3) · Annexure B p.5
const REF = /(?:C&F )?Sch 2 §(2\.\d)(?: p\.\d)?|(?:C&F )?agreement,? (\d\.\d)(?: p\.\d)?|\((6\.3|4\.3)\)|Annexure B(?: p\.\d)?|§(\d\.\d)(?: p\.\d)?/g;

function refKey(m) {
  if (m[1]) return "S" + m[1];
  const a = m[2] || m[3];
  if (a) return a === "4.3" ? "4.3a" : a;
  if (m[0].startsWith("Annexure")) return "B";
  return m[4];
}

// Text in, nodes out: plain text stays text (never innerHTML); each known reference becomes a link.
function linkify(text) {
  const frag = document.createDocumentFragment();
  const str = String(text ?? "");
  let last = 0;
  for (const m of str.matchAll(REF)) {
    const key = refKey(m);
    if (!POLICIES[key]) continue;
    frag.appendChild(document.createTextNode(str.slice(last, m.index)));
    const a = el("a", "pol", m[0]);
    a.href = "#";
    a.dataset.key = key;
    frag.appendChild(a);
    last = m.index + m[0].length;
  }
  frag.appendChild(document.createTextNode(str.slice(last)));
  return frag;
}

function linkEl(tag, cls, text) {
  const e = el(tag, cls);
  e.appendChild(linkify(text));
  return e;
}

const pop = el("div", "pop");
pop.id = "pop";
pop.setAttribute("role", "tooltip");
pop.hidden = true;
document.body.appendChild(pop);
let popFor = null;

function showPop(a) {
  const p = POLICIES[a.dataset.key];
  if (!p) return;
  pop.replaceChildren(el("div", "pop-src", `${p.source} · ${p.label}`), el("div", null, p.text));
  pop.hidden = false;
  const r = a.getBoundingClientRect();
  const w = Math.min(360, window.innerWidth - 32);
  pop.style.width = `${w}px`;
  pop.style.left = `${Math.max(16, Math.min(r.left, window.innerWidth - w - 16))}px`;
  const below = r.bottom + 6;
  pop.style.top = below + pop.offsetHeight > window.innerHeight ? `${Math.max(8, r.top - pop.offsetHeight - 6)}px` : `${below}px`;
  a.setAttribute("aria-describedby", "pop");
  popFor = a;
}

function hidePop() {
  pinned = false;
  pop.hidden = true;
  if (popFor) popFor.removeAttribute("aria-describedby");
  popFor = null;
}

// Hover or focus opens it; a click (or tap) also opens it and keeps it open until you click elsewhere or press Escape.
let pinned = false;
document.addEventListener("mouseover", (e) => { const a = e.target.closest("a.pol"); if (a && !pinned) showPop(a); });
document.addEventListener("mouseout", (e) => {
  const a = e.target.closest("a.pol");
  if (a && !pinned && !(e.relatedTarget && (e.relatedTarget.closest("#pop") || e.relatedTarget.closest("a.pol") === a))) hidePop();
});
document.addEventListener("focusin", (e) => { const a = e.target.closest("a.pol"); if (a) showPop(a); });
document.addEventListener("focusout", (e) => { if (e.target.closest("a.pol") && !pinned) hidePop(); });
document.addEventListener("click", (e) => {
  const a = e.target.closest("a.pol");
  if (a) { e.preventDefault(); pinned = true; showPop(a); }
  else if (!e.target.closest("#pop")) { pinned = false; hidePop(); }
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { pinned = false; hidePop(); } });
// Keep it next to its link while the page or a table scrolls, instead of closing it.
document.addEventListener("scroll", () => { if (popFor && !pop.hidden) showPop(popFor); }, { passive: true, capture: true });

fetch("/api/policies").then((r) => (r.ok ? r.json() : {})).then((p) => {
  POLICIES = p || {};
  document.querySelectorAll(".hint, .lede").forEach((h) => {   // the static tab explanations
    if (h.children.length && [...h.children].some((c) => c.tagName !== "B")) return;
    const parts = [...h.childNodes];
    h.replaceChildren();
    parts.forEach((n) => (n.nodeType === Node.TEXT_NODE ? h.appendChild(linkify(n.textContent)) : h.appendChild(n)));
  });
}).catch(() => {});

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

function table(headers, rows, links = true) {
  const t = el("table");
  const h = t.insertRow();
  headers.forEach((x) => h.appendChild(el("th", null, x)));
  rows.forEach((r) => {
    const tr = t.insertRow();
    r.forEach((c) => tr.appendChild(links ? linkEl("td", null, c) : el("td", null, c)));
  });
  return t;
}

function tone(rec) {
  if (rec.startsWith("Straight through") || rec.startsWith("Proposed: keep") || rec.startsWith("No stockist")) return "ok";
  if (rec.startsWith("Proposed: drop") || rec.startsWith("Not offered")) return "person";
  if (rec.startsWith("Can take")) return "ok";
  if (rec.startsWith("Confirm stock")) return "warn";
  if (rec.startsWith("Not on the scheme list")) return "warn";
  if (rec.startsWith("Raise the share") || rec.startsWith("Request")) return "warn";
  if (rec.startsWith("Out of") || rec.startsWith("FEFO broken")) return "person";
  if (rec.startsWith("FEFO holding") || rec.startsWith("Nothing at") || rec.startsWith("No dispatch")) return "ok";
  if (/^\d+ (batch|dispatch)/.test(rec) || rec.startsWith("Pick list")) return "warn";
  if (rec.startsWith("Lower the share")) return "info";
  if (rec.startsWith("Keep the share") || rec.startsWith("No return")) return "ok";
  if (rec.startsWith("Not found") || rec.startsWith("Not run")) return "warn";
  if (rec.startsWith("Needs a person")) return "person";
  return "info";
}

function render(data) {
  $("summary").replaceChildren(linkify(data.summary || ""));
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
    const head = [r.claim_no, r.cnf_code, r.sku_code, r.tier ? `Tier ${r.tier}` : null, r.batch_no, r.product,
      r.qty_packs != null ? `${r.qty_packs} packs` : null, r.scope].filter(Boolean).join(" · ");
    card.appendChild(el("div", "hint", head || r.kind));
    card.appendChild(el("div", `rec ${tone(r.recommendation)}`, r.recommendation));
    card.appendChild(linkEl("div", "hint", `Decides: ${r.owner}`));
    if (r.reasons.length) {
      const ul = el("ul");
      r.reasons.forEach((x) => ul.appendChild(linkEl("li", null, x)));
      card.appendChild(ul);
    }
    if (r.table && r.table.rows.length) {
      card.appendChild(el("h3", null, r.table.title));
      const wrap = el("div", "tablewrap");
      wrap.appendChild(table(r.table.headers, r.table.rows));
      card.appendChild(wrap);
    }
    if (r.checks.length) {
      card.appendChild(el("h3", null, "Checks"));
      card.appendChild(table(["Rule", "Policy", "Result", "Detail"],
        r.checks.map((c) => [c.rule, c.clause, c.passed === true ? "pass" : c.passed === false ? "fail" : "a person", c.detail])));
    }
    if (r.evidence.length) {
      // Evidence is hidden until asked for: the card stays readable, every number is still one click from its row.
      const box = el("details", "evidence");
      box.appendChild(el("summary", null, `Show evidence (${r.evidence.length} row${r.evidence.length === 1 ? "" : "s"})`));
      const wrap = el("div", "tablewrap");
      wrap.appendChild(table(["File", "Row", "Values used"],
        r.evidence.map((e) => [e.file, e.row ?? "", Object.entries(e.values).map(([k, v]) => `${k}: ${v}`).join(" · ")]),
        false));
      box.appendChild(wrap);
      box.addEventListener("toggle", () => {
        box.querySelector("summary").textContent = box.open ? "Hide evidence" :
          `Show evidence (${r.evidence.length} row${r.evidence.length === 1 ? "" : "s"})`;
      });
      card.appendChild(box);
    }
    (r.clauses || []).forEach((c) => {
      const p = el("p", "clause");
      p.appendChild(linkify(c.clause));
      p.appendChild(document.createTextNode(`: ${c.text}`));
      card.appendChild(p);
    });
    box.appendChild(card);
  });
  $("out").hidden = false;
}

$("run").addEventListener("submit", async (e) => {
  e.preventDefault();
  let url = "/api/claim", body;
  if (mode === "expiry") {
    url = "/api/expiry";
    body = { cnf_code: $("exp_cnf").value.trim() || null, sku_code: $("exp_sku").value.trim() || null };
  } else if (mode === "allocation") {
    url = "/api/allocation";
    body = { cnf_code: $("alloc_cnf").value.trim() || null, sku_code: $("alloc_sku").value.trim() || null };
  } else if (mode === "scheme") {
    url = "/api/scheme";
    body = { sku_code: $("sku_code").value.trim() || null, stockist_code: $("scheme_stockist").value.trim() || null };
  } else {
    body = mode === "claim"
      ? { claim_no: $("claim_no").value.trim() }
      : { text: $("text").value, stockist_code: $("stockist_code").value.trim(), claim_date: $("claim_date").value || null };
    body.approval = $("approval").value.trim() || null;
    if (!body.claim_no && !body.text) { status.textContent = "Enter a claim number or paste an email."; return; }
  }
  const asked = mode;
  status.textContent = "Checking…";
  $("go").disabled = true;
  $("out").hidden = true;
  try {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Server returned ${res.status}`);
    lastResult[asked] = data;
    if (mode === asked) { render(data); status.textContent = ""; }
  } catch (err) {
    if (mode === asked) status.textContent = `Error: ${err.message}`;
  } finally {
    $("go").disabled = false;
  }
});

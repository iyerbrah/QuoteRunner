// Review page: show a value's source in its document, edit values, resolve conflicts, approve.
(function () {
  const root = document.getElementById("submission");
  const id = root.dataset.id;
  const docs = JSON.parse(document.getElementById("docs-data").textContent);
  const view = document.getElementById("doc-view");
  const docName = document.getElementById("doc-name");
  const failed = document.getElementById("failed");

  // Render a document's text, with page markers and the cited span highlighted.
  // Built from text nodes, so document text can never become HTML.
  function showDoc(docId, start, end) {
    const doc = docs.find((d) => d.id === docId) || docs[0];
    if (!doc) return;
    document.querySelectorAll("[data-tab]").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === doc.id)));
    docName.textContent = doc.name;
    view.replaceChildren();
    const cuts = new Set([0, doc.text.length, ...doc.page_starts]);
    if (start != null && end != null) { cuts.add(start); cuts.add(end); }
    const points = [...cuts].filter((n) => n >= 0 && n <= doc.text.length).sort((a, b) => a - b);
    let mark = null;
    for (let i = 0; i < points.length - 1; i++) {
      const a = points[i], b = points[i + 1];
      const page = doc.page_starts.indexOf(a);
      if (page > 0) {
        const br = document.createElement("span");
        br.className = "page-break";
        br.textContent = "Page " + (page + 1);
        view.appendChild(br);
      }
      const piece = doc.text.slice(a, b);
      if (start != null && a >= start && b <= end) {
        const m = document.createElement("mark");
        m.textContent = piece;
        view.appendChild(m);
        mark = mark || m;
      } else {
        view.appendChild(document.createTextNode(piece));
      }
    }
    if (mark) {
      const top = mark.offsetTop - view.offsetTop - 40;
      view.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    } else {
      view.scrollTop = 0;
    }
  }

  document.querySelectorAll("[data-tab]").forEach((t) => t.addEventListener("click", () => showDoc(t.dataset.tab)));
  document.querySelectorAll("button.chip[data-doc]").forEach((c) =>
    c.addEventListener("click", () => {
      showDoc(c.dataset.doc, Number(c.dataset.start), Number(c.dataset.end));
      if (window.matchMedia("(max-width: 900px)").matches) view.scrollIntoView({ behavior: "smooth", block: "center" });
    })
  );
  if (docs.length) showDoc(docs[0].id);

  async function post(path, body) {
    failed.hidden = true;
    const res = await fetch(`/api/submissions/${id}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      failed.textContent = data.error || "Something went wrong. Please try again.";
      failed.hidden = false;
      failed.scrollIntoView({ behavior: "smooth", block: "center" });
      return false;
    }
    location.reload();
    return true;
  }

  document.querySelectorAll(".field").forEach((row) => {
    const field = row.dataset.field;
    const edit = row.querySelector("form.edit");
    row.querySelector(".edit-btn")?.addEventListener("click", () => {
      row.classList.add("editing");
      edit.querySelector("input,select")?.focus();
    });
    row.querySelector(".cancel")?.addEventListener("click", () => row.classList.remove("editing"));
    edit?.addEventListener("submit", (e) => {
      e.preventDefault();
      let value = edit.elements.value.value;
      if (value === "true" || value === "false") value = value === "true";
      post(`/fields/${field}`, { value });
    });
    row.querySelector(".unknown-btn")?.addEventListener("click", () => post(`/fields/${field}`, { unknown: true }));
    row.querySelector("form.resolve")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const choice = Number(new FormData(e.target).get(`choice-${field}`));
      post(`/conflicts/${field}`, { choice });
    });
  });

  document.getElementById("approve")?.addEventListener("click", () => post("/approve"));

  // Carriers: save the broker's picks and retry limit, then submit. While the agent
  // works, refresh every few seconds until the run finishes.
  const carrierForm = document.getElementById("carrier-form");
  carrierForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const carriers = [...carrierForm.querySelectorAll("input[name=carrier]:checked")].map((c) => c.value);
    const raw = carrierForm.elements.retry_deductible_max.value.replace(/[$,\s]/g, "");
    const body = { carriers, retry_deductible_max: raw === "" ? null : Number(raw) };
    document.getElementById("submit-carriers").disabled = true;
    const res = await fetch(`/api/submissions/${id}/carriers`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      failed.textContent = data.error || "Couldn't save the carriers.";
      failed.hidden = false;
      document.getElementById("submit-carriers").disabled = false;
      return;
    }
    post("/submit");
  });
  if (document.getElementById("carriers")?.dataset.status === "submitting") {
    const shown = document.querySelectorAll("#carriers td.result .badge:not([data-s=submitting])").length;
    const timer = setInterval(async () => {
      const res = await fetch(`/api/submissions/${id}`);
      const data = await res.json().catch(() => ({}));
      const done = (data.carriers || []).filter((c) => c.result).length;
      // Show each carrier's result as it arrives, and stop when the run is over.
      if ((data.status && data.status !== "submitting") || done > shown) { clearInterval(timer); location.reload(); }
    }, 2500);
  }
})();

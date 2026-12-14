// The run theatre: every chosen carrier worked at once, one lane per carrier, each with the
// latest portal screenshot on top and a step log below (docs/DESIGN.md, "Motion").
//
// Steps are the live feed's JSON (interface B):
//   {seq, carrier, carrier_name, kind, text, shot, status, at}
// kind: start | login | page | map | fill | recover | retry | fallback | question | result | done
//
// Reusable: the replay page can draw the same steps from a file with
//   const t = Theatre.create(document.getElementById("theatre")); steps.forEach((s) => t.render(s));
// or just Theatre.render(step), which draws into #theatre.
(function () {
  const label = window.qrLabel || ((s) => String(s || ""));
  const friendly = window.qrFriendly || String;
  const FINAL = new Set(["quoted", "declined", "needs_info", "not_offered", "skipped", "error"]);
  const CAUTION = new Set(["recover", "retry", "question", "fallback"]);
  const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;        // text only: a portal's words never become HTML
    return node;
  }

  function seconds(a, b) {
    const t = (Date.parse(b) - Date.parse(a)) / 1000;
    return Number.isFinite(t) ? Math.max(0, Math.round(t)) : null;
  }

  function create(root, options) {
    const opts = options || {};
    const seen = new Set();
    let firstAt = null;
    let finished = false;

    // A lane, server-rendered (run.html) or built here the first time a carrier shows up (replay).
    function lane(step) {
      const slug = step.carrier;
      let node = root.querySelector(`.lane[data-carrier="${CSS.escape(slug)}"]`);
      if (node) return node;
      node = el("section", "lane");
      node.dataset.carrier = slug;
      const head = el("header", "lane-head");
      head.append(el("h2", null, step.carrier_name || label(slug)));
      const chip = el("span", "badge lane-status", label("working"));
      chip.dataset.s = "working";
      head.append(chip);
      const frame = el("div", "frame");
      frame.append(el("span", "frame-empty", "No screenshot yet"));
      const premium = el("p", "lane-premium mono");
      premium.hidden = true;
      node.append(head, el("div", "sweep"), frame, premium, el("ol", "steps-log"));
      root.append(node);
      const count = root.querySelectorAll(".lane").length;
      root.style.setProperty("--lanes", count);
      root.classList.toggle("many", count >= 6);     // six or more: three to a row, wide enough to read
      return node;
    }

    function setStatus(node, status) {
      const chip = node.querySelector(".lane-status");
      chip.dataset.s = status;
      chip.textContent = label(status);
      if (FINAL.has(status)) node.classList.remove("working");
    }

    // New screenshot: crossfade over the previous one inside the fixed 4:3 frame.
    function showShot(node, step) {
      const frame = node.querySelector(".frame");
      const img = new Image();
      const token = String((Number(frame.dataset.latest) || 0) + 1);
      frame.dataset.latest = token;          // only the newest shot may land: loads can finish out of order
      img.alt = `${step.carrier_name || "Carrier"} portal: ${step.text || ""}`;
      img.decoding = "async";
      img.onload = () => {
        if (frame.dataset.latest !== token) return;
        frame.querySelector(".frame-empty")?.remove();
        frame.append(img);
        requestAnimationFrame(() => img.classList.add("show"));
        const old = [...frame.querySelectorAll("img")].filter((i) => i !== img);
        setTimeout(() => old.forEach((i) => i.remove()), reduced() ? 0 : 220);
      };
      img.src = step.shot;
    }

    function addStep(node, step) {
      const li = el("li", "step");
      li.dataset.kind = step.kind || "page";
      if (CAUTION.has(step.kind)) li.classList.add("caution");
      const at = firstAt && step.at ? seconds(firstAt, step.at) : null;
      li.append(el("time", "mono", at == null ? "" : `+${at}s`));
      li.append(el("span", step.kind === "map" ? "t mono" : "t", friendly(step.text || label(step.kind))));
      const log = node.querySelector(".steps-log");
      log.append(li);
      log.scrollTop = log.scrollHeight;
      // At most one moving thing per lane: the sweep holds still while a step slides in.
      node.classList.add("stepping");
      setTimeout(() => node.classList.remove("stepping"), 180);
    }

    function render(step) {
      if (!step || typeof step !== "object") return;
      const key = step.seq != null ? `${step.seq}:${step.kind}` : JSON.stringify(step);
      if (seen.has(key)) return;
      seen.add(key);
      if (!firstAt && step.at) firstAt = step.at;
      if (step.kind === "done" && !step.carrier) {
        if (step.status === "error" && step.text && opts.note) { opts.note.textContent = friendly(step.text); opts.note.hidden = false; }
        finish(step);
        return;
      }
      if (!step.carrier) {                                   // a run-wide note
        if (step.text && opts.summary) opts.summary.textContent = friendly(step.text);
        return;
      }
      const node = lane(step);
      if (!FINAL.has(node.querySelector(".lane-status").dataset.s) && step.kind !== "result") {
        node.classList.add("working");
        setStatus(node, "working");
      }
      addStep(node, step);
      if (step.shot) showShot(node, step);
      if (step.status && (step.kind === "result" || FINAL.has(step.status))) {
        setStatus(node, step.status);
        const money = step.status === "quoted" && /\$[\d,]+/.exec(step.text || "");
        const premium = node.querySelector(".lane-premium");
        if (money) { premium.textContent = `${money[0]} a year`; premium.hidden = false; }
      }
    }

    // "Done in 41 s · 4 quotes · 1 needs info": counted from the lanes, not from the step's words.
    function finish(step) {
      if (finished) return;
      finished = true;
      const counts = {};
      root.querySelectorAll(".lane").forEach((node) => {
        node.classList.remove("working");
        const s = node.querySelector(".lane-status").dataset.s;
        if (s === "working" || s === "waiting") setStatus(node, "error");
        const final = node.querySelector(".lane-status").dataset.s;
        counts[final] = (counts[final] || 0) + 1;
      });
      const parts = [];
      const took = firstAt && step && step.at ? seconds(firstAt, step.at) : null;
      parts.push(took == null ? "Done" : `Done in ${took} s`);
      if (counts.quoted) parts.push(`${counts.quoted} quote${counts.quoted === 1 ? "" : "s"}`);
      for (const s of ["needs_info", "declined", "not_offered", "error"]) {
        if (counts[s]) parts.push(`${counts[s]} ${label(s).toLowerCase()}`);
      }
      if (opts.summary) { opts.summary.textContent = parts.join(" · "); opts.summary.classList.add("done"); }
      if (opts.onDone) opts.onDone(counts);
    }

    function reset() {
      seen.clear();
      firstAt = null;
      finished = false;
      root.querySelectorAll(".lane").forEach((node) => {
        node.querySelector(".steps-log").replaceChildren();
        const frame = node.querySelector(".frame");
        frame.replaceChildren(el("span", "frame-empty", "No screenshot yet"));
        node.querySelector(".lane-premium").hidden = true;
        setStatus(node, "waiting");
      });
    }

    return { render, finish, reset, get done() { return finished; }, get count() { return seen.size; } };
  }

  // Follow a submission's run: the SSE feed first, the JSON poll if the stream drops, and if
  // there is no feed at all, each carrier's result from the submission itself.
  function follow(id, theatre, note) {
    let after = null;     // null: the server starts from the latest run's first step
    const take = (step) => { if (step.seq != null && (after == null || step.seq > after)) after = step.seq; theatre.render(step); };
    const since = () => (after == null ? "" : `?after=${after}`);

    function results() {
      fetch(`/api/submissions/${id}`).then((r) => r.json()).then((data) => {
        (data.carriers || []).filter((c) => c.chosen && c.result).forEach((c) => {
          const q = c.result;
          const text = q.status === "quoted" ? `Quoted $${(q.premium || 0).toLocaleString("en-US")} a year`
            : (q.reason || label(q.status));
          theatre.render({ seq: `r-${c.slug}-${q.status}`, carrier: c.slug, carrier_name: c.name, kind: "result",
                           text, status: q.status, shot: null, at: null });
        });
        if (data.status && data.status !== "submitting") theatre.finish(null);
        else setTimeout(results, 2500);
      }).catch(() => setTimeout(results, 4000));
    }

    function poll() {
      fetch(`/api/submissions/${id}/run${since()}`).then((res) => {
        if (res.status === 404) {
          if (note) { note.textContent = "Step-by-step detail isn't available for this run. Each carrier's result appears as it comes back."; note.hidden = false; }
          results();
          return null;
        }
        return res.json();
      }).then((data) => {
        if (!data) return;
        (data.steps || []).forEach(take);
        if (theatre.done) return;
        if (data.status === "submitting") setTimeout(poll, 1500);
        else if (!theatre.count) results();          // an older run with no recorded steps
        else theatre.finish(null);
      }).catch(() => setTimeout(poll, 3000));
    }

    if (!window.EventSource) { poll(); return; }
    const source = new EventSource(`/submissions/${id}/run/events`);
    source.onmessage = (e) => {
      let step;
      try { step = JSON.parse(e.data); } catch { return; }
      take(step);
      if (step.kind === "done") source.close();
    };
    source.onerror = () => { source.close(); if (!theatre.done) poll(); };
  }

  let main = null;
  const page = document.getElementById("run");
  const theatreRoot = document.getElementById("theatre");
  if (theatreRoot) {
    const summary = document.getElementById("run-summary");
    main = create(theatreRoot, {
      summary,
      note: document.getElementById("run-note"),
      onDone() {
        document.getElementById("compare-link")?.removeAttribute("hidden");
        const h1 = page?.querySelector("h1");
        if (h1) h1.textContent = "The run, carrier by carrier";
        document.title = document.title.replace(/^Submitting /, "Run: ");
      },
    });
    if (page && page.dataset.feed) follow(page.dataset.id, main, document.getElementById("run-note"));
  }

  window.Theatre = {
    create,
    follow,
    render: (step) => main && main.render(step),
    finish: (step) => main && main.finish(step),
    reset: () => main && main.reset(),
  };
})();

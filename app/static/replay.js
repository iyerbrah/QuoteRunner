// Watch it work: plays a recorded run from a file (app/routes/replay.py describes the format).
// No model call and no portal: every line was written down before the page loaded.
//
// A recording is a list of beats on one clock. A beat is either a caption (a stage explained to
// the visitor) or a step of the live run feed, drawn by the run page's own theatre
// (window.Theatre from run.js), so the replay looks exactly like a live run.
//
// Controls: Play/Pause, Back, Next, Restart. Nothing plays until the visitor presses Play.
(function () {
  const page = document.getElementById("replay");
  if (!page) return;
  const $ = (id) => document.getElementById(id);
  const playBtn = $("replay-play");
  const captionBox = $("replay-caption");
  const runBox = $("replay-run");
  const lanesRoot = $("replay-lanes");
  const summary = $("replay-summary");
  const where = $("replay-where");
  const bars = [...$("replay-stagebar").children];

  const BASE = Date.UTC(2026, 11, 14, 10, 0, 0);   // any fixed instant: only differences are shown
  let rec = null;
  let beats = [];
  let shown = 0;            // how many beats are on screen
  let timer = null;
  let theatre = null;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;     // text only, never HTML
    return node;
  }

  // The run page's theatre if it's loaded; otherwise a plain list per carrier.
  function newTheatre() {
    lanesRoot.replaceChildren();
    summary.textContent = "";
    if (window.Theatre && window.Theatre.create) return window.Theatre.create(lanesRoot, { summary });
    return {
      render(step) {
        if (!step.carrier) { summary.textContent = step.text || ""; return; }
        let lane = lanesRoot.querySelector(`[data-carrier="${CSS.escape(step.carrier)}"]`);
        if (!lane) {
          lane = el("section", "lane");
          lane.dataset.carrier = step.carrier;
          lane.append(el("h2", "lane-head", step.carrier_name || step.carrier), el("ol", "steps-log"));
          lanesRoot.append(lane);
        }
        lane.querySelector("ol").append(el("li", "step", step.text));
      },
    };
  }

  function stageOf(n) {
    let stage = 1;
    for (let k = 0; k < n; k++) if (beats[k].caption) stage = beats[k].caption.stage;
    return stage;
  }

  function showCaption(c) {
    const box = [el("p", "eyebrow", `Stage ${c.stage} of ${rec.stages}`), el("h2", null, c.title), el("p", null, c.text)];
    if (c.chat && c.chat.length) {
      const ul = el("ul", "chat");
      c.chat.forEach(([who, words]) => {
        const li = el("li", null, words);
        li.dataset.who = who;
        li.setAttribute("aria-label", `${who === "owner" ? "The owner" : "The agent"}: ${words}`);
        ul.append(li);
      });
      box.push(ul);
    }
    if (c.facts && c.facts.length) {
      const ul = el("ul", "facts");
      c.facts.forEach(([label, value, source]) => {
        const li = el("li");
        li.append(el("span", "k", label), el("span", "v", value), el("span", "s", source || ""));
        ul.append(li);
      });
      box.push(ul);
    }
    if (c.flags && c.flags.length) {
      const ul = el("ul", "flags");
      c.flags.forEach(([sev, title, detail]) => {
        const li = el("li");
        li.dataset.sev = sev;
        li.append(el("div", "ft", title), el("div", "fd", detail));
        ul.append(li);
      });
      box.push(ul);
    }
    if (c.recommendation && c.recommendation.length) {
      const [carrier, ...reasons] = c.recommendation;
      const div = el("div", "rec");
      div.append(el("strong", null, `Memo recommends ${carrier}`));
      const ul = el("ul");
      reasons.forEach((r) => ul.append(el("li", null, r)));
      div.append(ul);
      box.push(div);
    }
    captionBox.replaceChildren(...box);
  }

  function apply(beat) {
    if (beat.caption) showCaption(beat.caption);
    if (beat.step) {
      runBox.hidden = false;
      theatre.render({ ...beat.step, at: new Date(BASE + beat.t * 1000).toISOString() });
    }
  }

  function update() {
    const stage = stageOf(shown);
    where.textContent = shown >= beats.length ? `Stage ${stage} of ${rec.stages} · end of the replay`
      : `Stage ${stage} of ${rec.stages}`;
    bars.forEach((b, k) => b.classList.toggle("on", k < stage));
    $("replay-back").disabled = shown <= 1;
    $("replay-next").disabled = shown >= beats.length;
  }

  function next() {
    if (shown >= beats.length) return false;
    apply(beats[shown]);
    shown += 1;
    update();
    return true;
  }

  // Back: draw the first n beats again from scratch (the theatre only adds, it never removes).
  function rebuild(n) {
    theatre = newTheatre();
    runBox.hidden = true;
    shown = 0;
    while (shown < n) { apply(beats[shown]); shown += 1; }
    update();
  }

  function setPlaying(on) {
    playBtn.textContent = on ? "Pause" : (shown >= beats.length ? "Play again" : "Play");
    playBtn.setAttribute("aria-pressed", on ? "true" : "false");
  }

  function pause() {
    clearTimeout(timer);
    timer = null;
    setPlaying(false);
  }

  function tick() {
    if (!next()) { pause(); return; }
    if (shown >= beats.length) { pause(); return; }
    const wait = Math.max(0, beats[shown].t - beats[shown - 1].t) * 1000;
    timer = setTimeout(tick, wait);
  }

  function play() {
    if (shown >= beats.length) rebuild(1);
    setPlaying(true);
    const wait = shown < beats.length && shown > 0 ? Math.max(0, beats[shown].t - beats[shown - 1].t) * 1000 : 0;
    timer = setTimeout(tick, Math.min(wait, 1200));
  }

  playBtn.addEventListener("click", () => (timer ? pause() : play()));
  $("replay-next").addEventListener("click", () => { pause(); next(); setPlaying(false); });
  $("replay-back").addEventListener("click", () => { pause(); rebuild(Math.max(1, shown - 1)); setPlaying(false); });
  $("replay-restart").addEventListener("click", () => { pause(); rebuild(1); setPlaying(false); });

  fetch(page.dataset.src).then((r) => r.json()).then((data) => {
    rec = data;
    beats = (data.beats || []).slice().sort((a, b) => a.t - b.t);
    rebuild(1);              // the first caption, waiting for Play
  }).catch(() => {
    captionBox.replaceChildren(el("p", "notice bad", "The recording didn't load. Reload the page to try again."));
    playBtn.disabled = true;
  });
})();

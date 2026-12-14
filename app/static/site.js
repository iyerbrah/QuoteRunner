// Every page: the "Under the hood" switch, and human labels for raw values.
(function () {
  const KEY = "qr-hood";
  const root = document.documentElement;
  const toggle = document.getElementById("hood-toggle");

  function set(on) {
    root.classList.toggle("hood-on", on);
    if (toggle) toggle.setAttribute("aria-pressed", String(on));
    try { localStorage.setItem(KEY, on ? "1" : "0"); } catch (e) { /* private mode: just this page */ }
  }
  if (toggle) {
    toggle.setAttribute("aria-pressed", String(root.classList.contains("hood-on")));
    toggle.addEventListener("click", () => set(!root.classList.contains("hood-on")));
  }

  // The same labels the server uses (web.py STATUS_LABELS), for text built in the browser.
  const labels = window.QR_LABELS || {};
  window.qrLabel = function (value) {
    if (value == null) return "";
    const text = String(value);
    if (labels[text]) return labels[text];
    const plain = text.replace(/_/g, " ").trim();
    return plain.charAt(0).toUpperCase() + plain.slice(1);
  };
  // The broker memo (memo.js) announces every change. When it's signed off, the "Client proposal"
  // links appear at once (and go again if an edit withdraws the sign-off), and the sign-off line
  // always carries its time.
  function hhmm(iso) {
    const d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  document.addEventListener("memo:change", (e) => {
    const memo = e.detail || {};
    document.querySelectorAll("[data-proposal-link]").forEach((a) => { a.hidden = !memo.approved; });
    const status = e.target.querySelector && e.target.querySelector(".memo-status");
    if (!status || !memo.approved) return;
    const time = status.querySelector(".mono");
    if (time && time.textContent.trim()) return;
    const at = hhmm(memo.approved_at);
    status.replaceChildren(at ? "Signed off by you at " : "Signed off by you", ...(at ? [Object.assign(document.createElement("span"), { className: "mono", textContent: at })] : []),
      ". The proposal can go to the owner.");
  });

  // "The agent stopped (TimeoutError)." -> "The agent stopped."
  window.qrFriendly = function (text) {
    return String(text || "").replace(/\s*\((?:[A-Za-z_.]+\.)?[A-Z][A-Za-z]*(?:Error|Exception|Exceeded|Timeout)\)/g, "");
  };
})();

// The landing page's demo loop: plays only while on screen, and never by itself for visitors who
// asked for reduced motion (they get the poster and the browser's own play button).
(function () {
  const video = document.getElementById("hero-demo");
  if (!video) return;
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  if (still.matches) { video.controls = true; return; }
  if (!("IntersectionObserver" in window)) { video.play().catch(() => {}); return; }
  new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (e.isIntersecting) video.play().catch(() => { video.controls = true; });
      else video.pause();
    }
  }, { threshold: 0.25 }).observe(video);
})();

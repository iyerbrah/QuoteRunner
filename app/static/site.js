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
  // "The agent stopped (TimeoutError)." -> "The agent stopped."
  window.qrFriendly = function (text) {
    return String(text || "").replace(/\s*\((?:[A-Za-z_.]+\.)?[A-Z][A-Za-z]*(?:Error|Exception|Exceeded|Timeout)\)/g, "");
  };
})();

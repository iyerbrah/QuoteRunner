// Broker desk: start a submission from a sample or from uploaded files.
(function () {
  const working = document.getElementById("working");
  const failed = document.getElementById("failed");
  const form = document.getElementById("upload");
  const input = document.getElementById("files");

  async function start(body) {
    failed.hidden = true;
    working.hidden = false;
    document.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try {
      const res = await fetch("/api/submissions", { method: "POST", body });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "The documents weren't read. Try again.");
      location.href = data.url;
    } catch (e) {
      working.hidden = true;
      failed.textContent = e instanceof TypeError ? "Couldn't reach the server. Check your connection and try again."
        : (window.qrFriendly || String)(e.message);
      failed.hidden = false;
      document.querySelectorAll("button").forEach((b) => (b.disabled = false));
    }
  }

  document.querySelectorAll("[data-sample]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const body = new FormData();
      body.append("sample", btn.dataset.sample);
      start(body);
    })
  );

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!input.files.length) { input.click(); return; }
    const body = new FormData();
    for (const f of input.files) body.append("files", f);
    start(body);
  });
  ["dragover", "dragenter"].forEach((t) => form.addEventListener(t, (e) => { e.preventDefault(); form.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => form.addEventListener(t, () => form.classList.remove("over")));
  form.addEventListener("drop", (e) => { e.preventDefault(); input.files = e.dataTransfer.files; });
})();

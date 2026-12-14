// Carrier follow-ups (_followup.html): answer a carrier's question, then (broker only)
// send that carrier the application again and go watch the run.
(function () {
  const section = document.querySelector(".followups");
  if (!section) return;
  const friendly = window.qrFriendly || String;

  function showError(box, message) {
    const p = box.querySelector(".followup-error");
    if (p) { p.textContent = friendly(message); p.hidden = false; }
  }

  async function post(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, data };
  }

  section.querySelectorAll(".followup-form").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const box = form.closest(".followup");
      const values = {};
      let note = "";
      form.querySelectorAll("input, select").forEach((el) => {
        if (el.name === "_note") note = el.value.trim();
        else if (el.name) values[el.name] = el.value.trim();
      });
      if (Object.values(values).some((v) => v === "")) {
        showError(box, "Fill in every box first.");
        return;
      }
      const button = form.querySelector("button");
      button.disabled = true;
      const { ok, data } = await post(`${section.dataset.url}/${box.dataset.carrier}`, { values, note });
      button.disabled = false;
      if (!ok) { showError(box, data.error || "That didn't go through. Please try again."); return; }
      window.location.reload();
    });
  });

  section.querySelectorAll(".followup-resubmit").forEach((button) => {
    button.addEventListener("click", async () => {
      const box = button.closest(".followup");
      button.disabled = true;
      const { ok, data } = await post(`${section.dataset.resubmit}/${button.dataset.carrier}/resubmit`);
      if (!ok) {
        button.disabled = false;
        showError(box, data.error || "That didn't go through. Please try again.");
        return;
      }
      window.location.href = data.run_url || window.location.href;
    });
  });
})();

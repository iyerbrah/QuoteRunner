// The broker memo: save a note, dismiss or restore a flag, sign off.
// Every change goes to POST /api/submissions/{id}/memo; the page is redrawn from the memo JSON it returns.
(function () {
  const root = document.getElementById("memo");
  if (!root) return;
  const id = root.dataset.id;
  const note = root.querySelector(".memo-note-input");
  const status = root.querySelector(".memo-status");
  const approveButton = root.querySelector(".memo-approve");
  const errorBox = root.querySelector(".memo-error");

  function dismissedIds() {
    return [...root.querySelectorAll(".memo-flag.is-dismissed")].map((li) => li.dataset.flag);
  }

  function localTime(iso) {
    const d = new Date(iso);
    return isNaN(d) ? iso : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function showSignoff(memo) {
    root.dataset.approved = String(memo.approved);
    status.replaceChildren();
    if (memo.approved) {
      const at = document.createElement("span");
      at.className = "mono";
      at.textContent = localTime(memo.approved_at);
      status.append("Signed off by you at ", at, ". The proposal can go to the owner.");
    } else {
      status.textContent = "Not signed off. The proposal needs your sign-off.";
    }
    approveButton.hidden = memo.approved;
  }

  // Redraw what can change without a reload: which flags are dismissed, the note, the sign-off.
  function render(memo) {
    root.querySelectorAll(".memo-flag").forEach((li) => {
      const off = memo.dismissed.includes(li.dataset.flag);
      li.classList.toggle("is-dismissed", off);
      const b = li.querySelector(".memo-dismiss");
      b.textContent = off ? "Restore" : "Dismiss";
      b.setAttribute("aria-pressed", String(off));
    });
    if (document.activeElement !== note) note.value = memo.note;
    showSignoff(memo);
    // Other parts of the page (e.g. the proposal link) can listen for this.
    root.dispatchEvent(new CustomEvent("memo:change", { detail: memo, bubbles: true }));
  }

  async function send(body) {
    errorBox.hidden = true;
    try {
      const res = await fetch(`/api/submissions/${id}/memo`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Couldn't save the memo. Try again.");
      render(data);
      return data;
    } catch (e) {
      errorBox.textContent = e.message;
      errorBox.hidden = false;
    }
  }

  root.querySelectorAll(".memo-dismiss").forEach((b) =>
    b.addEventListener("click", () => {
      const ids = new Set(dismissedIds());
      if (ids.has(b.dataset.flag)) ids.delete(b.dataset.flag);
      else ids.add(b.dataset.flag);
      send({ dismissed: [...ids] });
    })
  );
  root.querySelector(".memo-save").addEventListener("click", () => send({ note: note.value }));
  approveButton.addEventListener("click", () => send({ note: note.value, approve: true }));

  const at = status.querySelector("[data-at]");
  if (at) {
    status.replaceChildren("Signed off by you at ", Object.assign(at, { textContent: localTime(at.dataset.at) }), ".");
  }
})();

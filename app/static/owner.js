// The owner's gap-fill chat.
(function () {
  const chat = document.getElementById("owner-chat");
  const list = document.getElementById("messages");
  const form = document.getElementById("composer");
  const box = document.getElementById("message");
  const token = chat.dataset.token;

  function add(role, text) {
    const div = document.createElement("div");
    div.className = "msg " + role;
    div.textContent = text;
    list.appendChild(div);
    list.scrollTop = list.scrollHeight;
    return div;
  }
  list.scrollTop = list.scrollHeight;

  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = box.value.trim();
    if (!text) return;
    add("user", text);
    box.value = "";
    const button = form.querySelector("button");
    button.disabled = true;
    const typing = add("agent", "…");
    try {
      const res = await fetch(`/api/owner/${token}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text }),
      });
      const data = await res.json().catch(() => ({}));
      typing.remove();
      if (!res.ok) { add("error", data.error || "Something went wrong. Please send that again."); return; }
      add("agent", data.reply);
      if (data.done) form.hidden = true;
    } catch {
      typing.remove();
      add("error", "Couldn't reach the server. Please send that again.");
    } finally {
      button.disabled = false;
      box.focus();
    }
  });
})();

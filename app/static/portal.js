// A carrier portal's own checks, as real portals have them: fields that appear
// only for some answers, formats checked as you type, money shown with commas.
(function () {
  const form = document.getElementById("portal-form");
  if (!form) return;

  function value(name) {
    const el = form.elements[name];
    return el ? el.value : "";
  }
  function toggle() {
    form.querySelectorAll("[data-show-field]").forEach((row) => {
      const values = JSON.parse(row.dataset.showValues);
      const shown = values.includes(value(row.dataset.showField));
      row.hidden = !shown;
      row.querySelectorAll("input,select").forEach((el) => (el.disabled = !shown));
    });
  }
  function check(el) {
    const err = document.getElementById("e-" + el.name);
    let message = "";
    if (el.required && !el.disabled && !el.value.trim()) message = "Required.";
    else if (el.dataset.pattern && el.value && !new RegExp(el.dataset.pattern).test(el.value.trim()))
      message = el.dataset.patternError || "Wrong format.";
    else if (el.hasAttribute("data-money") && el.value && !/^[\d,]+$/.test(el.value.trim()))
      message = "Digits only (commas allowed).";
    if (err) { err.textContent = message; err.hidden = !message; }
    el.setAttribute("aria-invalid", message ? "true" : "false");
    return !message;
  }
  form.addEventListener("change", (e) => { toggle(); if (e.target.name) check(e.target); });
  form.querySelectorAll("[data-money]").forEach((el) =>
    el.addEventListener("blur", () => {
      const digits = el.value.replace(/,/g, "");
      if (/^\d+$/.test(digits)) el.value = Number(digits).toLocaleString("en-US");
    })
  );
  form.addEventListener("submit", (e) => {
    const fields = [...form.querySelectorAll("input,select")].filter((el) => el.name && !el.disabled);
    const ok = fields.map(check).every(Boolean);
    if (!ok) e.preventDefault();
  });
  toggle();
})();

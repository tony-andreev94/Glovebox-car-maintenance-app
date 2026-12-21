// Date pickers: always DD-MM-YYYY, in Bulgarian, weeks start on Monday. Typing a date works too.
function initDatePickers(root) {
  if (!window.flatpickr) return;
  root.querySelectorAll("input.datepicker").forEach((input) => {
    if (input._flatpickr) return;
    flatpickr(input, {
      dateFormat: "d-m-Y",
      allowInput: true,
      disableMobile: true,
      locale: { ...(flatpickr.l10ns.bg || {}), firstDayOfWeek: 1 },
    });
  });
}
document.addEventListener("DOMContentLoaded", () => {
  initDatePickers(document);
  // Re-run after htmx swaps in a new page.
  if (window.htmx) htmx.onLoad((el) => initDatePickers(el));
});

// Small bits of client-side behaviour. Uses event delegation so it keeps
// working after htmx swaps in new page content.

document.addEventListener("change", (event) => {
  const el = event.target;

  // Vignette: grey out the expiry date unless "Yes" is selected.
  if (el.name === "has_vignette") {
    const form = el.closest("form");
    const hasVignette = form.querySelector('input[name="has_vignette"]:checked')?.value === "yes";
    const dateInput = form.querySelector('input[name="vignette_valid_until"]');
    if (dateInput) {
      dateInput.disabled = !hasVignette;
      dateInput.closest("label")?.classList.toggle("is-disabled", !hasVignette);
      if (hasVignette) dateInput.focus();
    }
  }

  // Photo picker: show the chosen file name next to the button.
  if (el.type === "file" && el.closest(".file-btn")) {
    const label = el.closest(".file-btn").parentElement.querySelector(".file-name");
    if (label) label.textContent = el.files.length ? el.files[0].name : "Няма избран файл";
  }

  // Theme: preview immediately; "Save settings" stores it.
  if (el.name === "theme") {
    document.documentElement.dataset.theme = el.value;
  }
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}

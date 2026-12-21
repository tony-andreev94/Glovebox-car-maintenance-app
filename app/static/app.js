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

  // Theme: preview immediately; "Save settings" stores it.
  if (el.name === "theme") {
    document.documentElement.dataset.theme = el.value;
  }
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}

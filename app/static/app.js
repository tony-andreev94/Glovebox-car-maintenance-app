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

  // Theme: apply and save right away, so it sticks on every page.
  if (el.name === "theme") applyTheme(el.value, true);
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}

function applyTheme(theme, save) {
  document.documentElement.dataset.theme = theme;
  const dark = document.getElementById("flatpickr-dark");
  if (dark) dark.disabled = theme !== "dark";
  const color = document.getElementById("theme-color");
  if (color) color.content = theme === "dark" ? "#14161a" : "#1447E6";
  if (save) {
    fetch("/settings/theme", { method: "POST", body: new URLSearchParams({ theme }) }).catch(() => {});
  }
}

// Keep the Settings switch in step with the theme actually shown (e.g. after
// the browser restores a page from its back/forward cache).
function syncThemeSwitch(root) {
  const current = document.documentElement.dataset.theme;
  root.querySelectorAll('input[name="theme"]').forEach((input) => {
    input.checked = input.value === current;
  });
}
document.addEventListener("DOMContentLoaded", () => {
  syncThemeSwitch(document);
  if (window.htmx) htmx.onLoad((el) => syncThemeSwitch(el));
});
window.addEventListener("pageshow", () => syncThemeSwitch(document));

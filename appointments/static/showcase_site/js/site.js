const root = document.documentElement;
const themeToggle = document.querySelector("#theme-toggle");
const menuToggle = document.querySelector(".menu-toggle");
const nav = document.querySelector("#site-nav");
const year = document.querySelector("#year");

root.classList.add("js");

function setTheme(theme) {
  root.dataset.theme = theme;
  themeToggle?.setAttribute(
    "aria-label",
    theme === "dark" ? "Lichte modus inschakelen" : "Donkere modus inschakelen",
  );
}

setTheme(root.dataset.theme === "dark" ? "dark" : "light");

themeToggle?.addEventListener("click", () => {
  const nextTheme = root.dataset.theme === "dark" ? "light" : "dark";
  setTheme(nextTheme);
  try {
    localStorage.setItem("theme", nextTheme);
  } catch {
    // The selected theme still applies when browser storage is unavailable.
  }
});

function setMenuOpen(isOpen, { returnFocus = false } = {}) {
  if (!menuToggle || !nav) return;
  menuToggle.setAttribute("aria-expanded", String(isOpen));
  menuToggle.setAttribute("aria-label", isOpen ? "Menu sluiten" : "Menu openen");
  nav.classList.toggle("is-open", isOpen);

  if (isOpen) {
    nav.querySelector("a")?.focus();
  } else if (returnFocus) {
    menuToggle.focus();
  }
}

menuToggle?.addEventListener("click", () => {
  setMenuOpen(menuToggle.getAttribute("aria-expanded") !== "true");
});

nav?.addEventListener("click", (event) => {
  if (event.target.closest("a")) setMenuOpen(false);
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") setMenuOpen(false, { returnFocus: true });
});

if (year) year.textContent = new Date().getFullYear();

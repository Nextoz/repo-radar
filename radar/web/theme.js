// Runs before first paint, so a saved theme never flashes.
try {
  const saved = localStorage.getItem("pref-theme");
  if (saved === "dark" || saved === "light") document.documentElement.dataset.theme = saved;
} catch { /* storage is unavailable: follow the system */ }
document.documentElement.classList.add("js");

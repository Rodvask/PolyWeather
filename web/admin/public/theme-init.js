// Apply the theme before first paint: the stored choice, else the OS
// preference. src/lib/theme.ts owns the same key and keeps it in sync.
(function () {
  var theme = null;
  try {
    theme = localStorage.getItem("polyweather:theme");
  } catch (error) {}
  if (theme !== "light" && theme !== "dark") {
    theme = window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }
  document.documentElement.dataset.theme = theme;
  if (theme === "light") {
    document.querySelector('meta[name="theme-color"]').setAttribute("content", "#f5f6f8");
  }
})();

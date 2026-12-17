(() => {
  const button = document.getElementById("lang");
  const key = "xrefkit.site.language";
  const labels = Array.from(document.querySelectorAll("[data-ja]"), (node) => ({
    node,
    en: node.textContent,
    ja: node.dataset.ja,
  }));
  const model = document.querySelector(".distribution-object");
  const englishLabel = model?.getAttribute("aria-label");

  function render(language) {
    const japanese = language === "ja";
    document.documentElement.lang = language;
    if (typeof translateHomepage === "function") translateHomepage(language);
    for (const label of labels) label.node.textContent = label[language];
    for (const table of document.querySelectorAll(
      ".landing-responsive-table",
    )) {
      const headings = Array.from(
        table.querySelectorAll("thead th"),
        (th) => th.textContent,
      );
      for (const cell of table.querySelectorAll("td[data-label]")) {
        cell.dataset.label = headings[cell.cellIndex];
      }
    }
    if (model) {
      const path = "../assets/xrefkit_mcp_" + language + ".svg";
      if (model.getAttribute("data") !== path) model.setAttribute("data", path);
      model.setAttribute(
        "aria-label",
        japanese ? model.dataset.jaLabel : englishLabel,
      );
      model.querySelector("a").href = path;
    }
    button.textContent = japanese ? "English" : "日本語";
    button.lang = japanese ? "en" : "ja";
    try {
      sessionStorage.setItem(key, language);
    } catch {
      // Switching still works on the current page if browser storage is disabled.
    }
  }

  function restore() {
    let language = "en";
    try {
      if (sessionStorage.getItem(key) === "ja") language = "ja";
    } catch {
      // An explicit language link still works.
    }
    if (location.hash === "#ja" || location.hash === "#en")
      language = location.hash.slice(1);
    render(language);
  }

  button.addEventListener("click", () => {
    const next = document.documentElement.lang === "ja" ? "en" : "ja";
    if (location.hash === "#ja" || location.hash === "#en") {
      history.replaceState(history.state, "", "#" + next);
    }
    render(next);
  });
  window.addEventListener("hashchange", restore);
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) restore();
  });
  restore();
})();

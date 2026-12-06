// Search tiles start with Scryfall's small picture. Once every preview on screen has arrived,
// the sharp ones (data-full) load a few at a time, only for tiles that are near the viewport.
(() => {
  const MAX_PARALLEL = 4;
  const watched = new WeakSet();
  const visible = new Set();
  const loading = new Map();  // tile picture -> the sharp Image being fetched for it

  const observer = new IntersectionObserver((entries) => {
    for (const e of entries) e.isIntersecting ? visible.add(e.target) : visible.delete(e.target);
    pump();
  }, { rootMargin: "200px" });

  function forget(img) {
    visible.delete(img);
    observer.unobserve(img);
  }

  function pump() {
    for (const img of [...visible]) if (!img.isConnected) forget(img);  // replaced by a new search
    if ([...visible].some((img) => !img.complete)) return;
    for (const img of [...visible]) {
      if (loading.size >= MAX_PARALLEL) return;
      upgrade(img);
    }
  }

  function upgrade(img) {
    forget(img);
    const full = new Image();
    loading.set(img, full);
    full.onload = full.onerror = (e) => {
      loading.delete(img);
      if (e.type === "load") {
        img.src = full.src;
        img.removeAttribute("data-full");
      }
      pump();
    };
    full.src = img.dataset.full;
  }

  // Stop fetching sharp pictures for results that are no longer on the page.
  function cancelStale() {
    for (const [img, full] of [...loading]) {
      if (img.isConnected) continue;
      full.onload = full.onerror = null;
      full.src = "";
      loading.delete(img);
    }
  }

  function scan() {
    cancelStale();
    for (const img of document.querySelectorAll("img[data-full]")) {
      if (watched.has(img)) continue;
      watched.add(img);
      img.addEventListener("load", pump);
      img.addEventListener("error", pump);
      observer.observe(img);
    }
  }

  scan();
  document.addEventListener("htmx:afterSettle", scan);
  document.addEventListener("htmx:historyRestore", scan);
})();

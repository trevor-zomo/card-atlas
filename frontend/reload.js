// Injected only by bun run dev. A stylesheet edit keeps the current view and form values.
(() => {
  const revision = document.currentScript.dataset.revision;
  let etag;
  async function refresh() {
    try {
      const response = await fetch("/", { cache: "no-store", headers: etag ? { "If-None-Match": etag } : {} });
      if (!response.ok) return; // Includes the usual 304 between edits.
      const next = new DOMParser().parseFromString(await response.text(), "text/html");
      if (next.querySelector("script[data-revision]")?.dataset.revision !== revision) {
        location.reload();
        return;
      }
      const current = document.querySelector('link[rel="stylesheet"]');
      const href = next.querySelector('link[rel="stylesheet"]').getAttribute("href");
      if (current.getAttribute("href") !== href) {
        const replacement = current.cloneNode();
        replacement.href = href;
        const loaded = await new Promise(resolve => {
          replacement.onload = () => resolve(true);
          replacement.onerror = () => resolve(false);
          current.after(replacement);
        });
        if (!loaded) {
          replacement.remove();
          return;
        }
        current.remove();
      }
      etag = response.headers.get("ETag");
    } catch {
      // The demo server may be restarting. Retry with the last loaded version.
    } finally {
      setTimeout(refresh, 750);
    }
  }
  refresh();
})();

/* Date drum (includes/drum.html), the same on every page (Ben, 7 Dec).
   Turning it slides the strip that way: a new day pops in at one end, the day at the
   other end shrinks out, and the newly selected day widens in the middle while the old
   one narrows.

   Meals swaps only the content under the drum (htmx), so the drum is measured before the
   swap and turned after it. Other pages load in full, so the drum is measured as a key is
   pressed, kept for the next page, and that page's drum turns from it as soon as it is
   ready (this file loads without defer, and the include calls arrive() right after the
   drum, before the page is first drawn). */
window.dagdaDrum = (() => {
  const STORE = "dagda.drum";
  const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Positions are kept in the drum's own px, so a card that is scaled down (zoom) turns right.
  const scale = (days) => (days.offsetWidth ? days.getBoundingClientRect().width / days.offsetWidth : 1) || 1;
  const measure = (nav) => {
    const days = nav.querySelector(".days");
    const box = days.getBoundingClientRect(), k = scale(days);
    return {
      drum: nav.dataset.drum,
      items: [...days.querySelectorAll(".day[data-key]")].map((el) => {
        const r = el.getBoundingClientRect();
        return { key: el.dataset.key, left: (r.left - box.left) / k, top: (r.top - box.top) / k, width: r.width / k, height: r.height / k,
          grow: getComputedStyle(el).flexGrow, html: el.outerHTML };
      }),
    };
  };

  const turn = (nav, old) => {
    if (!nav || !old || old.drum !== nav.dataset.drum || reduced()) return;
    const days = nav.querySelector(".days");
    const before = new Map(old.items.map((i) => [i.key, i]));
    const now = [...days.querySelectorAll(".day[data-key]")];
    const shared = now.filter((el) => before.has(el.dataset.key));
    if (!shared.length) return;
    // Start every kept day at its old width, then let CSS ease it to the new one.
    for (const el of shared) el.style.flexGrow = before.get(el.dataset.key).grow;
    const ref = shared[0];
    const dx = before.get(ref.dataset.key).left - (ref.getBoundingClientRect().left - days.getBoundingClientRect().left) / scale(days);
    void days.offsetWidth;
    for (const el of shared) el.style.flexGrow = "";
    days.animate([{ transform: `translateX(${dx}px)` }, { transform: "none" }], { duration: 350, easing: "cubic-bezier(.2,.8,.2,1)" });
    // New days pop in.
    for (const el of now) {
      if (!before.has(el.dataset.key)) {
        el.animate([{ opacity: 0, transform: "scale(.4)" }, { opacity: 1, transform: "none" }], { duration: 300, easing: "ease-out" });
      }
    }
    // Days that left the drum shrink away where they were.
    for (const info of old.items) {
      if (now.some((el) => el.dataset.key === info.key)) continue;
      const holder = document.createElement("template");
      holder.innerHTML = info.html.trim();
      const ghost = holder.content.firstElementChild;
      ghost.removeAttribute("href"); ghost.removeAttribute("hx-get"); ghost.setAttribute("aria-hidden", "true");
      Object.assign(ghost.style, {
        position: "absolute", left: `${info.left}px`, top: `${info.top}px`,
        width: `${info.width}px`, height: `${info.height}px`, margin: 0, pointerEvents: "none",
      });
      days.appendChild(ghost);
      ghost.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "scale(.3)" }], { duration: 280, easing: "ease-in", fill: "forwards" })
        .finished.then(() => ghost.remove());
    }
  };

  // Full page loads: remember the drum as a key is pressed.
  document.addEventListener("click", (e) => {
    const key = e.target.closest("nav[data-drum] a[href]");
    if (!key || key.hasAttribute("hx-get") || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    try { sessionStorage.setItem(STORE, JSON.stringify({ ...measure(key.closest("nav[data-drum]")), at: Date.now() })); } catch (_) {}
  });

  // htmx swaps (Meals): measure before, turn after.
  let pending = null;
  document.addEventListener("htmx:beforeSwap", (e) => {
    const target = e.detail.target;
    const nav = target && target.querySelector && target.querySelector("nav[data-drum]");
    pending = nav ? measure(nav) : null;
  });
  document.addEventListener("htmx:afterSwap", () => {
    if (!pending) return;
    const old = pending; pending = null;
    turn(document.querySelector(`nav[data-drum="${old.drum}"]`), old);
  });

  // Called by the include right after the drum is parsed.
  // The turn waits for DOMContentLoaded, after dagda.js has scaled the cards to fit (a
  // zoomed card lays its drum out at another width), with the days hidden till then so the
  // new layout never shows before the turn starts from the old one.
  const arrive = (nav) => {
    let old = null;
    try { old = JSON.parse(sessionStorage.getItem(STORE) || "null"); sessionStorage.removeItem(STORE); } catch (_) {}
    if (!old || Date.now() - old.at > 15000 || old.drum !== nav.dataset.drum || reduced()) return;
    const days = nav.querySelector(".days");
    days.style.visibility = "hidden";
    const go = () => { days.style.visibility = ""; turn(nav, old); };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", go, { once: true });
    else go();
  };
  // A record left by a page without a drum is dropped once any page has loaded.
  document.addEventListener("DOMContentLoaded", () => { try { sessionStorage.removeItem(STORE); } catch (_) {} });
  return { arrive };
})();

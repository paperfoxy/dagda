/* Date drum (includes/drum.html), the same on every page (Ben, 7 Dec).
   Turning it slides the strip that way: a new day pops in at one end, the day at the
   other end shrinks out, and the newly selected day widens in the middle while the old
   one narrows.

   Meals swaps only the content under the drum (htmx), so the drum is measured before the
   swap and turned after it. Other pages load in full, so the drum is measured as a key is
   pressed, kept for the next page, and that page's drum turns from it as soon as it is
   read (this file loads without defer, and the include calls arrive() right after the
   drum, before the page is first drawn). */
window.dagdaDrum = (() => {
  const STORE = "dagda.drum";
  const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Positions are kept in the drum's own px, so a card that is scaled down (zoom) turns right.
  const scale = (days) => (days.offsetWidth ? days.getBoundingClientRect().width / days.offsetWidth : 1) || 1;
  // Meal and portion strips (Ben, 7 Dec): a selector frame sits over the selected one and
  // slides across to the next. spot() is where the selected one is, in the drum's own px.
  const spot = (nav) => {
    const days = nav.querySelector(".days"), sel = days.querySelector(".day.is-selected");
    if (!sel) return null;
    const box = days.getBoundingClientRect(), r = sel.getBoundingClientRect(), k = scale(days);
    return { left: (r.left - box.left) / k, width: r.width / k, key: sel.dataset.key };
  };
  const frameOf = (nav) => {
    if (!nav.hasAttribute("data-frame")) return null;
    let f = nav.querySelector(".drum-frame");
    if (!f) {
      f = document.createElement("i");
      f.className = "drum-frame"; f.setAttribute("aria-hidden", "true");
      nav.querySelector(".drum").appendChild(f);
      if (window.ResizeObserver) new ResizeObserver(() => { if (!f.dataset.moving) put(f, spot(nav)); }).observe(nav.querySelector(".days"));
    }
    return f;
  };
  const put = (f, at) => { if (f && at) { f.style.left = `${at.left}px`; f.style.width = `${at.width}px`; f.hidden = false; } else if (f) f.hidden = true; };
  const slide = (nav, from) => {
    const f = frameOf(nav);
    if (!f) return;
    if (!from || reduced()) { if (!f.dataset.moving) put(f, spot(nav)); return; }
    // Follow the selected one as it settles, easing over from where the frame was.
    const start = performance.now(), T = 380, ease = (t) => 1 - Math.pow(1 - t, 3);
    f.dataset.moving = "1";
    // The one the frame leaves fades its colour off as the frame moves away.
    const left = from.key && nav.querySelector(`.day[data-key="${from.key}"]:not(.is-selected)`);
    if (left) {
      const fade = document.createElement("i");
      fade.className = "drum-fade"; fade.setAttribute("aria-hidden", "true");
      left.prepend(fade);
      fade.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 300, easing: "ease-out", fill: "forwards" }).finished.then(() => fade.remove());
    }
    // The pick's colour (meal to meal: orange) only comes on once the frame lands on it.
    const sel = nav.querySelector(".day.is-selected");
    if (sel) sel.classList.add("drum-landing");
    const step = (now) => {
      const t = Math.min(1, (now - start) / T), e = ease(t), to = spot(nav);
      if (to) put(f, { left: from.left + (to.left - from.left) * e, width: from.width + (to.width - from.width) * e });
      if (t < 1) requestAnimationFrame(step);
      else {
        delete f.dataset.moving; put(f, spot(nav));
        if (sel) { sel.classList.remove("drum-landing"); sel.animate([{ filter: "brightness(1.35)" }, { filter: "none" }], { duration: 260, easing: "ease-out" }); }
      }
    };
    requestAnimationFrame(step);
  };

  const measure = (nav) => {
    const days = nav.querySelector(".days");
    const box = days.getBoundingClientRect(), k = scale(days);
    return {
      drum: nav.dataset.drum,
      frame: spot(nav),
      items: [...days.querySelectorAll(".day[data-key]")].map((el) => {
        const r = el.getBoundingClientRect();
        return { key: el.dataset.key, left: (r.left - box.left) / k, top: (r.top - box.top) / k, width: r.width / k, height: r.height / k,
          grow: getComputedStyle(el).flexGrow, num: el.querySelector(".dnum") && getComputedStyle(el.querySelector(".dnum")).fontSize, html: el.outerHTML };
      }),
    };
  };

  const turn = (nav, old) => {
    if (!nav || !old || old.drum !== nav.dataset.drum || reduced()) { if (nav) slide(nav, null); return; }
    slide(nav, old.frame);
    const days = nav.querySelector(".days");
    const before = new Map(old.items.map((i) => [i.key, i]));
    const now = [...days.querySelectorAll(".day[data-key]")];
    const shared = now.filter((el) => before.has(el.dataset.key));
    if (!shared.length) return;
    // Every kept day eases from its old width to its new one. Driven here rather than by a CSS
    // transition, which would also ease the jump to the old width and so never start from it.
    const EASE = { duration: 350, easing: "cubic-bezier(.2,.8,.2,1)" };
    for (const el of shared) { el.style.transition = "none"; el.style.flexGrow = before.get(el.dataset.key).grow; }
    const ref = shared[0];
    const dx = before.get(ref.dataset.key).left - (ref.getBoundingClientRect().left - days.getBoundingClientRect().left) / scale(days);
    for (const el of shared) el.style.flexGrow = "";
    for (const el of shared) {
      const was = before.get(el.dataset.key).grow, to = getComputedStyle(el).flexGrow;
      if (was !== to) el.animate([{ flexGrow: was }, { flexGrow: to }], EASE);
    }
    void days.offsetWidth;
    for (const el of shared) el.style.transition = "";
    // Numbers grow or shrink with their box as it turns towards or away from the middle.
    for (const el of shared) {
      const num = el.querySelector(".dnum"), was = before.get(el.dataset.key).num;
      if (num && was && was !== getComputedStyle(num).fontSize) num.animate([{ fontSize: was }, { fontSize: getComputedStyle(num).fontSize }], { duration: 350, easing: "cubic-bezier(.2,.8,.2,1)" });
    }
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

  // Heatmaps scroll with the drum (Ben, 7 Dec): when the selected week goes past an edge the
  // server moves the 12-week window, and the columns slide over by the weeks it moved.
  const heatFirst = (root) => [...root.querySelectorAll(".heatmap")].map((h) => h.querySelector(".hm-col[data-week]")?.dataset.week || null);
  const scrollHeat = (old) => {
    document.querySelectorAll(".heatmap").forEach((h, i) => {
      const col = h.querySelector(".hm-col[data-week]");
      if (!col || !old[i] || old[i] === col.dataset.week || reduced()) return;
      const weeks = Math.round((Date.parse(col.dataset.week) - Date.parse(old[i])) / 6048e5);
      const cols = [...h.querySelectorAll(".hm-col")];
      if (cols.length < 2) return;
      const step = (cols[1].getBoundingClientRect().left - cols[0].getBoundingClientRect().left) / scale(h);
      h.style.overflow = "hidden";
      const runs = cols.map((c) => c.animate([{ transform: `translateX(${weeks * step}px)` }, { transform: "none" }], { duration: 350, easing: "cubic-bezier(.2,.8,.2,1)" }));
      Promise.all(runs.map((a) => a.finished)).then(() => { h.style.overflow = ""; }, () => {});
    });
  };

  // Tell the server which window the heatmap shows now, so it only scrolls once the selected
  // week goes past an edge (dagda/days.py heatmap_first).
  document.addEventListener("htmx:configRequest", (e) => {
    const col = document.querySelector(".heatmap .hm-col[data-week]");
    if (col) e.detail.headers["X-Heat-From"] = col.dataset.week;
  });

  // htmx swaps (every drum, Ben 7 Dec: no page reloads): measure before, turn after.
  let pending = null, heat = null;
  document.addEventListener("htmx:beforeSwap", (e) => {
    const target = e.detail.target;
    const nav = target && target.querySelector && target.querySelector("nav[data-drum]");
    pending = nav ? measure(nav) : null;
    heat = target && target.querySelector ? heatFirst(target) : null;
  });
  document.addEventListener("htmx:afterSwap", () => {
    if (heat && heat.length) { const h = heat; queueMicrotask(() => scrollHeat(h)); }
    heat = null;
    if (!pending) return;
    const old = pending; pending = null;
    // After every other afterSwap handler (dagda.js scales the new cards to fit first), but
    // still before the swapped page is drawn.
    queueMicrotask(() => turn(document.querySelector(`nav[data-drum="${old.drum}"]`), old));
  });

  // Called by the include right after the drum is parsed.
  // The turn starts at once, before the page is first drawn. A card scaled down later
  // (dagda.js) still turns right: every offset is in the drum's own px.
  const arrive = (nav) => {
    let old = null;
    try { old = JSON.parse(sessionStorage.getItem(STORE) || "null"); sessionStorage.removeItem(STORE); } catch (_) {}
    if (!old || Date.now() - old.at > 15000 || old.drum !== nav.dataset.drum || reduced()) { slide(nav, null); return; }
    turn(nav, old);
  };
  // A record left by a page without a drum is dropped once any page has loaded.
  document.addEventListener("DOMContentLoaded", () => { try { sessionStorage.removeItem(STORE); } catch (_) {} });
  return { arrive };
})();

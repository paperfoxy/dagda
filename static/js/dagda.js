// The Dagda menu in the top bar is a <details>; close it on a click elsewhere or Escape.
document.addEventListener("click", (event) => {
  for (const menu of document.querySelectorAll("details.appmenu[open]")) {
    if (!menu.contains(event.target)) menu.removeAttribute("open");
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  for (const menu of document.querySelectorAll("details.appmenu[open]")) {
    menu.removeAttribute("open");
    menu.querySelector("summary").focus();
  }
});

// The log bar: one line tall, growing as you type; Enter sends, Shift+Enter starts a new line.
function grow(box) {
  box.style.height = "auto";
  box.style.height = box.scrollHeight + "px";
}
document.addEventListener("input", (event) => {
  if (event.target.matches("textarea[data-grow]")) grow(event.target);
});
document.addEventListener("keydown", (event) => {
  const box = event.target;
  if (!box.matches("textarea[data-enter-sends]")) return;
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (box.value.trim()) box.form.requestSubmit();
});
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("textarea[data-grow]").forEach(grow);
});

// The dashboard queue: one card per job, in the order they joined. Polls the server,
// then bumps finished jobs away, slides the rest left (FLIP) and drops new ones in.
(() => {
  const POLL_MS = 2500;
  const LEAVE_MS = 380;
  const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, reduced() ? 0 : ms));

  function rects(list) {
    const out = new Map();
    for (const card of list.children) out.set(card.dataset.job, card.getBoundingClientRect());
    return out;
  }

  async function apply(list, incoming) {
    const next = new Map([...incoming.children].map((card) => [card.dataset.job, card]));
    let changed = false;

    // 1. Finished jobs get bumped away, then removed.
    const leaving = [...list.children].filter((card) => !next.has(card.dataset.job));
    if (leaving.length) {
      changed = true;
      leaving.forEach((card) => card.classList.add("leaving"));
      await wait(LEAVE_MS);
      leaving.forEach((card) => card.remove());
    }

    // 2. Everything else moves to its new place, animated from where it was.
    const before = rects(list);
    const current = new Map([...list.children].map((card) => [card.dataset.job, card]));
    for (const [id, fresh] of next) {
      let card = current.get(id);
      if (card) {
        if (card.dataset.state !== fresh.dataset.state) changed = true;
        if (card.innerHTML !== fresh.innerHTML) card.innerHTML = fresh.innerHTML;
        card.className = fresh.className;
        card.dataset.state = fresh.dataset.state;
      } else {
        card = fresh;
        card.classList.add("entering");
        card.addEventListener("animationend", () => card.classList.remove("entering"), { once: true });
        changed = true;
      }
      list.appendChild(card); // keeps arrival order
    }
    if (!reduced()) {
      for (const card of list.children) {
        const was = before.get(card.dataset.job);
        if (!was) continue;
        const now = card.getBoundingClientRect();
        const dx = was.left - now.left;
        const dy = was.top - now.top;
        if (!dx && !dy) continue;
        card.animate(
          [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }],
          { duration: 420, easing: "cubic-bezier(.2,.8,.2,1)" },
        );
      }
    }
    return changed;
  }

  function start(wrap) {
    const url = wrap.dataset.queueUrl;
    const liveUrl = wrap.dataset.liveUrl;
    let busy = false;
    async function poll() {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const response = await fetch(url, { headers: { "HX-Request": "true" } });
        if (!response.ok) return;
        const holder = document.createElement("div");
        holder.innerHTML = await response.text();
        const incoming = holder.querySelector("#queue");
        const list = wrap.querySelector("#queue");
        if (!incoming || !list) return;
        const changed = await apply(list, incoming);
        list.dataset.count = incoming.dataset.count;
        const count = document.getElementById("queue-count");
        if (count) count.textContent = incoming.dataset.count;
        // Something moved: refresh the cards above too, unless you're typing in them.
        const live = document.getElementById("dashboard-live");
        if (changed && live && window.htmx && !live.querySelector(":focus")) {
          htmx.ajax("GET", liveUrl, { target: "#dashboard-live", swap: "outerHTML" });
        }
      } catch (error) {
        // The server is restarting or unreachable; try again next time.
      } finally {
        busy = false;
      }
    }
    setInterval(poll, POLL_MS);
    document.addEventListener("dagda:logged", poll);
    document.addEventListener("visibilitychange", poll);
  }

  document.addEventListener("DOMContentLoaded", () => {
    const wrap = document.querySelector(".queue-wrap[data-queue-url]");
    if (wrap) start(wrap);
  });
})();

// Logging from the dashboard stays on the dashboard: once the entry is saved the
// bar empties and shrinks back to one line, ready for the next one.
document.addEventListener("dagda:logged", () => {
  const box = document.querySelector(".logbar textarea");
  if (!box) return;
  box.value = "";
  grow(box);
  box.focus();
  const card = box.closest(".logcard");
  if (card) {
    card.classList.remove("sent");
    void card.offsetWidth; // restart the animation
    card.classList.add("sent");
  }
});
document.addEventListener("htmx:responseError", (event) => {
  const form = event.target.closest && event.target.closest(".logbar");
  if (!form) return;
  form.classList.remove("refused");
  void form.offsetWidth;
  form.classList.add("refused");
});

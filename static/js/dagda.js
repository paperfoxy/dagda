// The header's menus (apps, bell, menu button) are <details>; close them on a click
// elsewhere or Escape, and keep only one open at a time.
document.addEventListener("toggle", (event) => {
  const opened = event.target;
  if (!(opened instanceof HTMLDetailsElement) || !opened.open || !opened.matches(".dropdown")) return;
  for (const other of document.querySelectorAll("details.dropdown[open]")) {
    if (other !== opened) other.removeAttribute("open");
  }
}, true);
document.addEventListener("click", (event) => {
  for (const menu of document.querySelectorAll("details.dropdown[open]")) {
    if (!menu.contains(event.target)) menu.removeAttribute("open");
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  for (const menu of document.querySelectorAll("details.dropdown[open]")) {
    menu.removeAttribute("open");
    menu.querySelector("summary").focus();
  }
});

// Text boxes that grow as you type ([data-grow]: the log bar, question answers, notes),
// so everything written stays in view. A box stops at its CSS max-height (if any) and
// scrolls from there. Enter only ever starts a
// new line; sending takes the send key, so nothing goes half-written (Ben, 27 Dec).
function grow(box) {
  if (!box || !box.clientWidth) return; // hidden (a closed drawer): sized when it shows
  const frame = box.offsetHeight - box.clientHeight; // borders, as box-sizing is border-box
  box.style.height = "auto";
  const want = box.scrollHeight + frame;
  box.style.height = want + "px";
  box.style.overflowY = box.offsetHeight < want - 1 ? "auto" : "hidden";
  if (box.style.overflowY === "auto" && document.activeElement === box && box.selectionEnd === box.value.length) box.scrollTop = box.scrollHeight;
}
document.addEventListener("input", (event) => {
  if (event.target.matches("textarea[data-grow]")) grow(event.target);
});
// Sized again when one comes into view or the page is reflowed: drawers, htmx swaps, rotating.
document.addEventListener("focusin", (event) => {
  if (event.target.matches?.("textarea[data-grow]")) grow(event.target);
});
// A box is watched for width changes: shown from a closed drawer, rotated, page reflowed.
const growWidths = new WeakMap();
const growWatch = window.ResizeObserver && new ResizeObserver((seen) => seen.forEach(({ target }) => {
  if (growWidths.get(target) === target.clientWidth) return; // its own height change
  growWidths.set(target, target.clientWidth); grow(target);
}));
const growAll = (root = document) => root.querySelectorAll?.("textarea[data-grow]").forEach((box) => { grow(box); growWatch?.observe(box); });
document.addEventListener("htmx:load", (event) => growAll(event.target));
document.addEventListener("DOMContentLoaded", () => growAll());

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

// The side third is sized from the screen: record the header height for its CSS.
(() => {
  const fit = () => {
    const bar = document.querySelector(".topbar");
    if (bar) document.documentElement.style.setProperty("--topbar-h", `${bar.offsetHeight}px`);
  };
  window.addEventListener("resize", fit);
  document.addEventListener("DOMContentLoaded", fit);
  document.addEventListener("htmx:afterSettle", fit);
})();

/* Side third as a pop-out sheet on narrow screens: the floating info key opens it,
   a tap outside it or Escape shuts it. */
(() => {
  const set = (open) => {
    document.body.classList.toggle("side-open", open);
    document.querySelectorAll("[data-side-toggle]").forEach((b) => b.setAttribute("aria-expanded", String(open)));
  };
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-side-toggle]")) set(!document.body.classList.contains("side-open"));
    // No close key (Ben): a tap anywhere outside the drawer shuts it.
    else if (document.body.classList.contains("side-open") && !e.target.closest(".split-side > *")) { e.preventDefault(); set(false); }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") set(false); });
  window.addEventListener("resize", () => { if (window.innerWidth >= 1200) set(false); });
})();

/* Filter a list as you type: [data-filter-input] hides [data-filter-item]s whose value
   doesn't contain the text. */
document.addEventListener("input", (e) => {
  if (!e.target.matches("[data-filter-input]")) return;
  const q = e.target.value.trim().toLowerCase();
  document.querySelectorAll("[data-filter-item]").forEach((el) => { el.hidden = q !== "" && !el.dataset.filterItem.includes(q); });
});

/* Food edit: the ring, the split bar and the energy check follow the numbers as you type.
   Same arcs as views.ring: protein, carbs, fat on a circle of 100 with small breaks. */
(() => {
  const ORDER = ["protein", "carbs", "fat"], GAP = 1.6;
  const update = (form) => {
    const v = (n) => parseFloat(form.querySelector(`[name=${n}]`)?.value) || 0;
    const kcal = v("kcal"), energy = { protein: v("protein_g") * 4, carbs: v("carbs_g") * 4, fat: v("fat_g") * 9 };
    const total = energy.protein + energy.carbs + energy.fat;
    const split = Object.fromEntries(ORDER.map((n) => [n, total ? Math.round(energy[n] * 100 / total) : 0]));
    const gap = ORDER.filter((n) => split[n]).length > 1 ? GAP : 0;
    const svg = form.querySelector(".ring");
    if (svg) {
      svg.querySelectorAll(".ring-arc").forEach((c) => c.remove());
      let start = 0;
      for (const n of ORDER) {
        const share = split[n];
        if (share) {
          const dash = Math.max(share - gap, 0);
          const c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
          c.setAttribute("class", `ring-arc ring-${n}`);
          for (const [k, val] of [["cx", 21], ["cy", 21], ["r", 15.9155]]) c.setAttribute(k, val);
          c.setAttribute("stroke-dasharray", `${dash} ${100 - dash}`);
          c.setAttribute("stroke-dashoffset", (((25 - start - gap / 2) % 100) + 100) % 100);
          svg.insertBefore(c, svg.querySelector("text"));
        }
        start += share;
      }
      const t = svg.querySelector(".ring-kcal"); if (t) t.textContent = Math.round(kcal);
    }
    const key = form.querySelectorAll(".ring-key li");
    if (key.length === 3) {
      key[0].lastChild.textContent = `P ${Math.round(v("protein_g"))}g`;
      key[1].lastChild.textContent = `C ${Math.round(v("carbs_g"))}g`;
      key[2].lastChild.textContent = `F ${Math.round(v("fat_g"))}g`;
    }
    form.querySelectorAll(".fe-split i").forEach((i) => { const n = i.className.replace("bar-", ""); i.style.flexGrow = split[n] || 0; });
    const check = form.querySelector("[data-energy-check]");
    if (check) {
      const off = kcal ? Math.abs(total - kcal) / kcal : 0;
      check.textContent = total ? `The macros add up to about ${Math.round(total)} kcal.` : "";
      check.classList.toggle("is-off", off > 0.15);
      if (off > 0.15) check.textContent += " That's quite far from the kcal: worth a second look.";
    }
  };
  const all = () => document.querySelectorAll("form[data-live-ring]").forEach(update);
  document.addEventListener("input", (e) => { const f = e.target.closest("form[data-live-ring]"); if (f) update(f); });
  document.addEventListener("DOMContentLoaded", all);
})();

/* Edit rows show kcal as seven-segment cells (includes/sevenseg.html); this relights them. */
const SEG = { 0: "abcdef", 1: "bc", 2: "abdeg", 3: "abcdg", 4: "bcfg", 5: "acdfg", 6: "acdefg", 7: "abc", 8: "abcdefg", 9: "abcdfg" };
function setKcal(el, value) {
  if (!el) return;
  const cells = [...el.querySelectorAll(".sevenseg .cell")];
  const n = Math.max(0, Math.round(value));
  el.dataset.kcal = n;
  const sr = el.querySelector(".sr-only"); if (sr) sr.textContent = `${n} kcal`;
  if (!cells.length) { el.textContent = n; return; }
  const text = String(Math.min(n, 10 ** cells.length - 1)).padStart(cells.length, " ");
  cells.forEach((cell, i) => cell.querySelectorAll("polygon").forEach((poly, j) => poly.classList.toggle("on", (SEG[text[i]] || "").includes("abcdefg"[j]))));
}

/* New rows sent up from the entry row (recipe edit, meal pages): each one's kcal and bar
   from the picked food's values for one gram or serving; returns their totals. */
function newRowTotals(form) {
  const t = { kcal: 0, p: 0, c: 0, f: 0 };
  form.querySelectorAll("[data-new-row]").forEach((row) => {
    const one = (row.dataset.one || "").split(",").map(parseFloat);
    const amt = parseFloat(row.querySelector("[data-new-amount]").value) || 0;
    const [kc, pr, cb, ft] = one.length === 4 ? one.map((v) => (v || 0) * amt) : [0, 0, 0, 0];
    setKcal(row.querySelector(".re-kcal"), kc);
    const en = { protein: pr * 4, carbs: cb * 4, fat: ft * 9 }, sum = en.protein + en.carbs + en.fat;
    row.querySelectorAll(".mvl-bar i").forEach((i) => { const n = i.className.replace("bar-", ""); i.style.flexGrow = sum ? Math.round(en[n] * 100 / sum) : 0; });
    t.kcal += kc; t.p += pr; t.c += cb; t.f += ft;
  });
  return t;
}

/* Recipe edit: each row's kcal, the ring and the whole-recipe line follow the amounts. */
document.addEventListener("input", (e) => {
  const form = e.target.closest("form[data-recipe-form]");
  if (!form) return;
  let p = 0, c = 0, f = 0, k = 0;
  form.querySelectorAll(".re-row[data-amount]").forEach((row) => {
    const was = parseFloat(row.dataset.amount) || 0;
    const now = parseFloat(row.querySelector("input[type=number]").value) || 0;
    const off = row.querySelector(".re-remove input")?.checked;
    const scale = off || !was ? 0 : now / was;
    const kcal = (parseFloat(row.dataset.kcalPer) || 0) * (row.dataset.kcalPer && was ? now : 0);
    setKcal(row.querySelector(".re-kcal"), scale ? kcal : 0);
    k += scale ? kcal : 0; p += (parseFloat(row.dataset.p) || 0) * scale; c += (parseFloat(row.dataset.c) || 0) * scale; f += (parseFloat(row.dataset.f) || 0) * scale;
  });
  const add = newRowTotals(form); k += add.kcal; p += add.p; c += add.c; f += add.f;
  const t = form.querySelector(".ring-kcal"); if (t) t.textContent = Math.round(k);
  const key = form.querySelectorAll(".ring-key li");
  if (key.length === 3) { key[0].lastChild.textContent = `P ${Math.round(p)}g`; key[1].lastChild.textContent = `C ${Math.round(c)}g`; key[2].lastChild.textContent = `F ${Math.round(f)}g`; }
  const s = parseFloat(form.querySelector("[data-servings]")?.value) || 1;
  const per = form.querySelector("[data-per-serving]");
  if (per) per.textContent = `Whole recipe ${Math.round(k)} kcal · ${Math.round(k / s)} kcal a serving (${s} serving${s === 1 ? "" : "s"}).`;
});

/* Recipe edit and meal pages: the entry row's plus key sends the picked food and its amount up into the
   list as a new row (the same food again adds to its row). A food picked but not sent up
   when the recipe is saved goes in too. */
(() => {
  const push = (form, quiet) => {
    const entry = form.querySelector("[data-re-entry]"); if (!entry) return true;
    const box = entry.querySelector("[data-food-search]"), pk = box.querySelector(".fs-value").value;
    const amtIn = entry.querySelector("[data-add-amount]"), amt = parseFloat(amtIn.value);
    if (!pk) { if (!quiet) box.querySelector(".fs-input").focus(); return !box.querySelector(".fs-input").value.trim(); }
    if (!(amt > 0)) { if (!quiet) amtIn.focus(); return false; }
    const list = form.querySelector("[data-new-rows]");
    const same = [...list.querySelectorAll("[data-new-row]")].find((r) => r.querySelector("[data-new-food]").value === pk);
    if (same) {
      const a = same.querySelector("[data-new-amount]"); a.value = +((parseFloat(a.value) || 0) + amt).toFixed(2);
    } else {
      const used = [...form.querySelectorAll('input[name^="add_food-"]')].map((i) => +i.name.split("-")[1]);
      const n = Math.max(-1, ...used) + 1;
      const tpl = document.getElementById("re-new-tpl");
      list.insertAdjacentHTML("beforeend", tpl.innerHTML.replaceAll("__i__", n));
      const row = list.lastElementChild;
      row.dataset.one = entry.dataset.one || "";
      row.querySelector("[data-new-name]").textContent = box.querySelector(".fs-input").value;
      row.querySelector("[data-new-food]").value = pk;
      row.querySelector("[data-new-amount]").value = amt;
      row.querySelector("[data-new-unit]").textContent = amtIn.parentElement.querySelector("small").textContent;
    }
    const input = box.querySelector(".fs-input");
    input.value = ""; box.querySelector(".fs-value").value = ""; box.classList.remove("is-picked");
    box.querySelector(".fs-clear").hidden = true; amtIn.value = ""; delete entry.dataset.one;
    amtIn.parentElement.querySelector("small").textContent = "g";
    form.dispatchEvent(new Event("input", { bubbles: true }));
    if (!quiet) input.focus();
    return true;
  };
  document.addEventListener("click", (e) => {
    const plus = e.target.closest("[data-re-plus]");
    if (plus) { push(plus.closest("form")); return; }
    const rm = e.target.closest("[data-new-remove]");
    if (rm) { const form = rm.closest("form"); rm.closest("[data-new-row]").remove(); form.dispatchEvent(new Event("input", { bubbles: true })); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches("[data-re-entry] [data-add-amount]")) return;
    e.preventDefault(); push(e.target.closest("form"));
  });
  document.addEventListener("submit", (e) => {
    const form = e.target.closest("form"); if (!form?.querySelector("[data-re-entry]")) return;
    if (!push(form, true)) { e.preventDefault(); push(form); }
  });
  document.querySelectorAll("form").forEach((form) => { if (form.querySelector("[data-new-row]")) form.dispatchEvent(new Event("input", { bubbles: true })); });
})();

/* LCD food search (includes/food_search.html): the box opens downwards into matching foods.
   Typing narrows them (server search), arrows move, Enter or a tap picks one. With no
   match, Enter or the "+ New food" row opens the new-food dialog with the name filled in. */
(() => {
  const esc = (t) => t.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  // Every typed word at once, on the plain name: one at a time, a word could match inside
  // the markup of the one before ("r" in <mark>).
  const mark = (name, q) => {
    const words = q.split(/\s+/).filter(Boolean).sort((a, b) => b.length - a.length).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    if (!words.length) return esc(name);
    return name.split(new RegExp(`(${words.join("|")})`, "i")).map((part, i) => (i % 2 ? `<mark>${esc(part)}</mark>` : esc(part))).join("");
  };
  const state = new WeakMap();
  const open = (box, on) => {
    box.classList.toggle("is-open", on);
    box.querySelector(".fs-list").hidden = !on;
    box.querySelector(".fs-input").setAttribute("aria-expanded", on);
  };
  const highlight = (box, i) => {
    const rows = [...box.querySelectorAll(".fs-opt")];
    if (!rows.length) return;
    const s = state.get(box); s.i = (i + rows.length) % rows.length;
    rows.forEach((r, n) => r.setAttribute("aria-selected", n === s.i));
    rows[s.i].scrollIntoView({ block: "nearest" });
  };
  const amountFor = (box) => box.closest(".re-add")?.querySelector("[data-add-amount]") || box.closest("form")?.querySelector('input[name="add_amount"]');
  const pick = (box, row) => {
    const input = box.querySelector(".fs-input");
    if (row.dataset.new !== undefined) {
      const dlg = document.getElementById(box.dataset.newDialog);
      if (dlg) dlg.forBox = box;
      const nm = dlg?.querySelector('input[name="name"]');
      if (nm) nm.value = input.value.trim();
      const amt = amountFor(box)?.value, nfa = dlg?.querySelector('input[name="nf_amount"]');
      if (nfa && amt) nfa.value = amt;
      open(box, false); dlg?.showModal(); (dlg?.querySelector('input[name="nf_amount"]') || dlg?.querySelector('input[name="kcal"]'))?.focus();
      return;
    }
    box.querySelector(".fs-value").value = row.dataset.pk;
    input.value = row.dataset.name;
    box.classList.add("is-picked");
    box.querySelector(".fs-clear").hidden = false;
    open(box, false);
    const amount = amountFor(box);
    const unit = amount?.parentElement.querySelector("small");
    if (unit) unit.textContent = row.dataset.unit || "g"; // grams, or × servings for a per-serving food or recipe
    if (amount && row.dataset.usual) amount.value = row.dataset.usual; // the amount last logged
    const addRow = box.closest("[data-add-row]");
    if (addRow) addRow.dataset.one = row.dataset.one || "";
    amount?.focus(); amount?.select?.();
    box.dispatchEvent(new CustomEvent("fs:picked", { bubbles: true }));
    amount?.dispatchEvent(new Event("input", { bubbles: true })); // the meal ring follows
  };
  window.dagdaPickFood = (box, f) => {
    const li = document.createElement("li");
    li.dataset.pk = f.pk; li.dataset.name = f.name; li.dataset.unit = f.unit || "g"; li.dataset.one = (f.one || []).join(",");
    if (f.usual) li.dataset.usual = f.usual;
    pick(box, li);
  };
  const load = async (box) => {
    const input = box.querySelector(".fs-input");
    const q = input.value.trim();
    const s = state.get(box) || {}; state.set(box, s);
    const seq = (s.seq = (s.seq || 0) + 1);
    const url = new URL(box.dataset.url, location.href);
    url.searchParams.set("q", q);
    if (box.dataset.exclude) url.searchParams.set("exclude", box.dataset.exclude);
    if (box.dataset.recipes) url.searchParams.set("recipes", "1");
    const data = await (await fetch(url)).json();
    if (seq !== s.seq) return;
    const list = box.querySelector(".fs-list");
    let html = data.results.map((f) => `<li class="fs-opt" role="option" data-pk="${f.pk}" data-name="${esc(f.name)}" data-unit="${esc(f.unit || "g")}" data-one="${(f.one || []).join(",")}"${f.usual ? ` data-usual="${f.usual}"` : ""}><span class="fs-name">${mark(f.name, q)}${f.est ? ' <span class="fl-est">~</span>' : ""}${f.recipe ? ' <span class="fl-tag">recipe</span>' : ""}</span><span class="fs-kcal">${f.kcal}<small> kcal / ${esc(f.per)}</small></span></li>`).join("");
    if (data.more) html += `<li class="fs-more" aria-hidden="true">${data.more} more, keep typing</li>`;
    if (box.dataset.newDialog && q) html += `<li class="fs-opt fs-new" role="option" data-new><i class="ph ph-plus" aria-hidden="true"></i> New food “${esc(q)}”${data.results.length ? "" : '<small> nothing saved matches, Enter to add it</small>'}</li>`;
    if (!html) html = '<li class="fs-more">No saved foods yet</li>';
    list.innerHTML = html;
    s.i = 0; open(box, true); highlight(box, 0);
  };
  document.addEventListener("focusin", (e) => { const box = e.target.closest?.("[data-food-search]"); if (box && e.target.matches(".fs-input")) load(box); });
  document.addEventListener("input", (e) => {
    const box = e.target.closest("[data-food-search]");
    if (!box || !e.target.matches(".fs-input")) return;
    box.querySelector(".fs-value").value = ""; box.classList.remove("is-picked");
    box.querySelector(".fs-clear").hidden = !e.target.value;
    load(box);
  });
  document.addEventListener("keydown", (e) => {
    const box = e.target.closest?.("[data-food-search]");
    if (!box || !e.target.matches(".fs-input")) return;
    const s = state.get(box) || {};
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!box.classList.contains("is-open")) return load(box);
      highlight(box, (s.i ?? -1) + (e.key === "ArrowDown" ? 1 : -1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      const row = box.querySelectorAll(".fs-opt")[s.i ?? 0];
      if (box.classList.contains("is-open") && row) pick(box, row);
    } else if (e.key === "Escape" && box.classList.contains("is-open")) { e.preventDefault(); open(box, false); }
  });
  document.addEventListener("mousedown", (e) => {
    const row = e.target.closest(".fs-opt");
    if (row) { e.preventDefault(); pick(row.closest("[data-food-search]"), row); return; }
    document.querySelectorAll("[data-food-search].is-open").forEach((b) => { if (!b.contains(e.target)) open(b, false); });
  });
  document.addEventListener("mouseover", (e) => {
    const row = e.target.closest(".fs-opt"); if (!row) return;
    const box = row.closest("[data-food-search]");
    highlight(box, [...box.querySelectorAll(".fs-opt")].indexOf(row));
  });
  document.addEventListener("click", (e) => {
    const clr = e.target.closest(".fs-clear"); if (!clr) return;
    const box = clr.closest("[data-food-search]"), input = box.querySelector(".fs-input");
    input.value = ""; box.querySelector(".fs-value").value = ""; box.classList.remove("is-picked"); clr.hidden = true; input.focus(); load(box);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
})();
document.addEventListener("click", (e) => { if (e.target.closest("[data-dialog-close]")) e.target.closest("dialog")?.close(); });
document.addEventListener("click", (e) => {
  const key = e.target.closest("[data-dialog-open]"); if (!key) return;
  const dlg = document.getElementById(key.dataset.dialogOpen); dlg?.showModal(); dlg?.querySelector("input:not([type=hidden])")?.focus();
});

// The New food dialog on the meal pages: made with fetch, then dropped into the add row
// it was opened from. "how" comes from the key pressed (submitter).
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("form[data-quick-food]"); if (!form) return;
  e.preventDefault();
  const body = new FormData(form);
  if (e.submitter?.name) body.set(e.submitter.name, e.submitter.value);
  const err = form.querySelector("[data-quick-error]");
  const res = await fetch(form.action, { method: "POST", body, headers: { "X-CSRFToken": body.get("csrfmiddlewaretoken") } });
  const data = await res.json().catch(() => ({ error: "Something went wrong." }));
  if (!res.ok) { err.textContent = data.error; err.hidden = false; return; }
  err.hidden = true;
  const dlg = form.closest("dialog");
  dlg.close(); form.reset();
  if (dlg.forBox) window.dagdaPickFood(dlg.forBox, data);
});

/* Delete keys flip in place into Confirm and Cancel; Cancel, Escape or a click
   elsewhere flips them back. */
(() => {
  const flip = (form, open) => {
    form.querySelector("[data-confirm-ask]").hidden = open;
    form.querySelector(".ck-pair").hidden = !open;
    form.classList.toggle("is-asking", open);
    if (open) form.querySelector(".ck-yes")?.focus();
  };
  document.addEventListener("click", (e) => {
    const ask = e.target.closest("[data-confirm-ask]");
    const cancel = e.target.closest("[data-confirm-cancel]");
    if (ask) flip(ask.closest("[data-confirm]"), true);
    else if (cancel) flip(cancel.closest("[data-confirm]"), false);
    document.querySelectorAll("[data-confirm].is-asking").forEach((f) => { if (!f.contains(e.target)) flip(f, false); });
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll("[data-confirm].is-asking").forEach((f) => flip(f, false)); });
})();

/* Meal edit: each row's kcal and bar, and the ring, follow the amounts. A row takes
   grams or servings, whichever box has a number. */
document.addEventListener("input", (e) => {
  const form = e.target.closest("form[data-meal-form]");
  if (!form) return;
  const tot = { kcal: 0, p: 0, c: 0, f: 0 };
  form.querySelectorAll(".me-row:not([data-new-row])").forEach((row) => {
    const g = parseFloat(row.querySelector("[data-amt=g]").value);
    const s = parseFloat(row.querySelector("[data-amt=s]").value);
    const off = row.querySelector(".re-remove input")?.checked;
    const [k, amt] = !isNaN(g) && row.dataset.pgKcal !== "" ? ["pg", g] : !isNaN(s) && row.dataset.psKcal !== "" ? ["ps", s] : [null, 0];
    const v = (n) => (k && !off ? (parseFloat(row.dataset[`${k}${n}`]) || 0) * amt : 0);
    const kcal = v("Kcal"), p = v("P"), c = v("C"), f = v("F");
    setKcal(row.querySelector(".re-kcal"), kcal);
    const en = { protein: p * 4, carbs: c * 4, fat: f * 9 }, sum = en.protein + en.carbs + en.fat;
    row.querySelectorAll(".mvl-bar i").forEach((i) => { const n = i.className.replace("bar-", ""); i.style.flexGrow = sum ? Math.round(en[n] * 100 / sum) : 0; });
    tot.kcal += kcal; tot.p += p; tot.c += c; tot.f += f;
  });
  const added = newRowTotals(form);
  tot.kcal += added.kcal; tot.p += added.p; tot.c += added.c; tot.f += added.f;
  const ringForm = form; // reuse the food-edit ring drawing by faking its inputs
  const fake = { kcal: tot.kcal, protein_g: tot.p, carbs_g: tot.c, fat_g: tot.f };
  const ORDER = ["protein", "carbs", "fat"], GAP = 1.6;
  const en = { protein: fake.protein_g * 4, carbs: fake.carbs_g * 4, fat: fake.fat_g * 9 }, total = en.protein + en.carbs + en.fat;
  const split = Object.fromEntries(ORDER.map((n) => [n, total ? Math.round(en[n] * 100 / total) : 0]));
  const gap = ORDER.filter((n) => split[n]).length > 1 ? GAP : 0;
  const svg = ringForm.querySelector(".ring");
  if (svg) {
    svg.querySelectorAll(".ring-arc").forEach((c) => c.remove());
    let start = 0;
    for (const n of ORDER) {
      if (split[n]) {
        const dash = Math.max(split[n] - gap, 0);
        const c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
        c.setAttribute("class", `ring-arc ring-${n}`);
        for (const [a, val] of [["cx", 21], ["cy", 21], ["r", 15.9155]]) c.setAttribute(a, val);
        c.setAttribute("stroke-dasharray", `${dash} ${100 - dash}`);
        c.setAttribute("stroke-dashoffset", (((25 - start - gap / 2) % 100) + 100) % 100);
        svg.insertBefore(c, svg.querySelector("text"));
      }
      start += split[n];
    }
    svg.querySelector(".ring-kcal").textContent = Math.round(tot.kcal);
  }
  const key = ringForm.querySelectorAll(".ring-key li");
  if (key.length === 3) { key[0].lastChild.textContent = `P ${Math.round(tot.p)}g`; key[1].lastChild.textContent = `C ${Math.round(tot.c)}g`; key[2].lastChild.textContent = `F ${Math.round(tot.f)}g`; }
});

/* Workout edit: "+ Set" shows the exercise's blank row. */
document.addEventListener("click", (e) => {
  const add = e.target.closest("[data-add-set]");
  if (!add) return;
  const row = add.closest("[data-we]").querySelector(".we-new[hidden]");
  if (row) { row.hidden = false; row.querySelector("input[type=number]")?.focus(); add.hidden = true; }
});

/* Strong import: show the chosen file's name in the drop box. */
document.addEventListener("change", (e) => {
  const drop = e.target.closest("[data-drop]");
  if (drop && e.target.files?.length) drop.querySelector("[data-drop-name]").textContent = e.target.files[0].name;
});

/* The bell and its drawer of alerts (journal/_qpanel.html), and the poll that keeps every page
   current. Questions are answered in the chat; the bell only counts them. */
(() => {
  const panel = () => document.getElementById("qpanel"), count = () => document.querySelector("[data-q-count]");
  const csrf = () => document.cookie.match(/csrftoken=([^;]+)/)?.[1] || document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
  let asked = null; // the questions that wait, by id; null until the page's own list is read
  const ids = () => (asked ??= (count()?.dataset.questions || "").split(",").filter(Boolean).map(Number));
  // The processing screen left of the wordmark: cubes run while brigit is on a job.
  const setProc = (on) => document.querySelectorAll("[data-proc]").forEach((b) => b.classList.toggle("is-busy", on));
  // The bell's number (questions and alerts), and the questions on the Chat key and in the drawer.
  const setCounts = (q) => {
    const c = count(); if (!c) return;
    const all = q + (parseInt(c.dataset.alerts) || 0);
    c.textContent = all; c.hidden = !all;
    document.querySelectorAll(".bell-key").forEach((b) => b.classList.toggle("has-alert", !!all));
    document.querySelectorAll("[data-chat-n]").forEach((n) => { n.textContent = q; n.hidden = !q; });
    document.querySelectorAll("[data-q-words]").forEach((w) => { w.textContent = `${q} question${q === 1 ? " waits" : "s wait"} in the chat`; w.parentElement.hidden = !q; });
  };
  const markRead = (p) => {
    const c = count();
    if (!c || !(parseInt(c.dataset.alerts) || 0)) return;
    fetch(p.dataset.readUrl, { method: "POST", headers: { "X-CSRFToken": csrf() } });
    c.dataset.alerts = 0; document.querySelectorAll(".bell-key.has-error").forEach((b) => b.classList.remove("has-error")); setCounts(ids().length);
    setTimeout(() => p.querySelectorAll(".qa.is-new").forEach((r) => r.classList.remove("is-new")), 1200);
  };
  const shut = (p) => { p.classList.remove("is-in"); p.classList.add("is-out"); setTimeout(() => { p.close(); p.classList.remove("is-out"); }, 180); };
  document.addEventListener("click", (e) => {
    const p = panel(); if (!p) return;
    if (e.target.closest("[data-q-open]")) { p.showModal(); p.classList.add("is-in"); markRead(p); return; }
    if (e.target === p || (p.open && e.target.closest("[data-chat-waiting]"))) shut(p);
  });
  document.addEventListener("keydown", (e) => { const p = panel(); if (e.key === "Escape" && p?.open) { e.preventDefault(); shut(p); } });
  document.addEventListener("questions-changed", (e) => {
    setCounts(e.detail?.count ?? 0);
    // On an entry page, show the answer there too (and the work it restarts).
    const live = document.getElementById("entry-live");
    if (live && window.htmx) htmx.ajax("GET", location.pathname.replace(/\/?$/, "/live/"), { target: "#entry-live", swap: "outerHTML" });
  });
  // An answer that can't be taken says why under its form, until it is changed.
  const refused = (form, text) => { const p = form?.querySelector(".ch-refused"); if (p) { p.textContent = text; p.hidden = !text; } };
  document.addEventListener("answer-refused", (e) => refused(e.target.closest("[data-answer]"), e.detail?.text || ""));
  document.addEventListener("input", (e) => refused(e.target.closest?.("[data-answer]"), ""));
  // An answer half typed on the entry page survives its refreshes.
  let drafts = [];
  document.addEventListener("htmx:beforeSwap", (e) => {
    if (e.target.id === "entry-live") drafts = [...e.target.querySelectorAll("[data-answer] textarea")].filter((t) => t.value).map((t) => [t.form.getAttribute("action"), t.value]);
  });
  document.addEventListener("htmx:afterSettle", () => {
    drafts.forEach(([to, text]) => { const t = document.querySelector(`#entry-live [data-answer][action="${to}"] textarea`); if (t && !t.value) { t.value = text; t.dispatchEvent(new Event("input", { bubbles: true })); } });
    drafts = [];
  });
  const swap = (id, html) => {
    const old = document.getElementById(id); if (!old) return;
    const t = document.createElement("template"); t.innerHTML = html.trim();
    const fresh = t.content.firstElementChild; if (!fresh) return;
    old.replaceWith(fresh); if (window.htmx) htmx.process(fresh);
  };
  const poll = async () => {
    const p = panel(), c = count();
    if (!p || !c || document.hidden || !p.dataset.bellUrl) return;
    const before = ids();
    let s; try { const r = await fetch(p.dataset.bellUrl, { headers: { Accept: "application/json" } }); if (!r.ok) return; s = await r.json(); } catch { return; }
    if (s.questions.some((id) => !before.includes(id))) document.querySelectorAll(".bell-key").forEach((b) => { b.classList.remove("is-ping"); void b.offsetWidth; b.classList.add("is-ping"); });
    asked = s.questions;
    if (s.alerts !== (parseInt(c.dataset.alerts) || 0)) {
      swap("qa-list", s.alerts_html);
      c.dataset.alerts = s.alerts;
      document.querySelectorAll(".bell-key").forEach((b) => b.classList.toggle("has-error", !!s.error));
      if (p.open) markRead(p);
    }
    // The dashboard's cards follow the work, since a finished entry has usually changed one.
    if (s.entries !== p.dataset.sig) {
      p.dataset.sig = s.entries;
      const live = document.getElementById("dashboard-live");
      if (live && window.htmx && !live.querySelector(":focus")) htmx.ajax("GET", live.dataset.liveUrl, { target: "#dashboard-live", swap: "outerHTML" });
    }
    busy = !!s.busy;
    setProc(!!s.running);
    setCounts(asked.length);
    document.dispatchEvent(new CustomEvent("dagda:polled", { detail: `${s.entries}|${s.questions}` }));
  };
  // Every 8 s; every 3 s while brigit has something in hand, so the chat keeps up.
  let busy = "busy" in (panel()?.dataset || {}), last = 0;
  setInterval(() => { const now = Date.now(); if (now - last >= (busy ? 3000 : 8000) - 100) { last = now; poll(); } }, 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  document.addEventListener("dagda:logged", () => { busy = true; setTimeout(poll, 600); });
})();

/* Recipe rating: picking a star lights it and those before it, and the LCD score follows. */
document.addEventListener("change", (e) => {
  const stars = e.target.closest(".rt-pick"); if (!stars) return;
  const n = parseInt(e.target.value) || 0;
  stars.querySelectorAll(".rt-star").forEach((s, i) => s.classList.toggle("is-on", i < n));
  const score = stars.closest("form")?.querySelector("[data-rt-score]"); if (score) score.textContent = n;
});

/* Stat keys (Lift progress): pressing one latches it down, pops the others up and
   switches what every chart in the panel plots. The pick is remembered. */
(() => {
  const STORE = "dagda.liftStat";
  const pick = (panel, stat) => {
    if (!panel.querySelector(`[data-stat-key="${stat}"]`)) return;
    panel.dataset.stat = stat;
    panel.querySelectorAll("[data-stat-key]").forEach((k) => k.setAttribute("aria-checked", String(k.dataset.statKey === stat)));
  };
  document.addEventListener("click", (e) => {
    const key = e.target.closest("[data-stat-key]");
    if (!key) return;
    pick(key.closest("[data-statpanel]"), key.dataset.statKey);
    try { localStorage.setItem(STORE, key.dataset.statKey); } catch (_) {}
  });
  document.addEventListener("keydown", (e) => {
    const key = e.target.closest("[data-stat-key]");
    if (!key || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const keys = [...key.parentElement.querySelectorAll("[data-stat-key]")];
    const next = keys[(keys.indexOf(key) + (e.key === "ArrowRight" ? 1 : keys.length - 1)) % keys.length];
    next.focus(); next.click(); e.preventDefault();
  });
  const restore = () => {
    let saved = null;
    try { saved = localStorage.getItem(STORE); } catch (_) {}
    if (saved) document.querySelectorAll("[data-statpanel]").forEach((p) => pick(p, saved));
  };
  document.addEventListener("DOMContentLoaded", restore);
  document.addEventListener("htmx:afterSwap", restore); // the Gym page swaps in place when the drum turns
})();

/* LCD names too long for their window (Lift progress) slide to show the rest.
   Measured, because whether a name fits depends on the screen, the theme's font and
   whether the side drawer is open, so each name is watched for size changes. */
(() => {
  const measure = (box) => {
    box.classList.remove("is-long");
    const dist = box.scrollWidth - box.clientWidth;
    if (!box.clientWidth || dist <= 1) return;
    box.style.setProperty("--mq-dist", `${dist + 2}px`);
    // Each pass rests 20% at both ends and slides for 60%. Alternating passes join
    // those rests, so a pass of at least 7.5s gives a 3 second pause every cycle;
    // the slide runs at about 25px a second or faster.
    box.style.setProperty("--mq-time", `${Math.max(7.5, dist / 25 / 0.6).toFixed(1)}s`);
    box.classList.add("is-long");
  };
  const seen = new WeakSet();
  const watch = window.ResizeObserver && new ResizeObserver((entries) => entries.forEach((e) => measure(e.target)));
  const all = () => document.querySelectorAll(".mq").forEach((box) => {
    measure(box);
    if (watch && !seen.has(box)) { seen.add(box); watch.observe(box); }
  });
  document.addEventListener("DOMContentLoaded", () => { all(); document.fonts?.ready.then(all); });
  document.addEventListener("htmx:afterSettle", all);
})();

// Copy key beside a new device token (Settings → Devices). The clipboard API needs
// HTTPS, so plain http on the home network falls back to selecting the text.
document.addEventListener("click", (e) => {
  const key = e.target.closest("[data-copy]");
  if (!key) return;
  const code = key.closest("[data-copy-wrap]")?.querySelector("[data-copy-text]");
  if (!code) return;
  const done = () => { const label = key.querySelector("span"); if (label) label.textContent = "Copied"; };
  const select = () => {
    const range = document.createRange(); range.selectNodeContents(code);
    const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
    try { if (document.execCommand("copy")) done(); } catch (_) {}
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(code.textContent.trim()).then(done, select);
  else select();
});

// Ben (7 Dec): every card is laid out as it looks at 1440 and scaled down as a whole (CSS zoom)
// when there's less room, instead of squeezing or reflowing its parts. At 640px and below pages
// stack as usual and nothing is scaled. What gets fitted:
// - every direct child of .split-main (the main two thirds, 928px wide at 1440) and of
//   .split-side (the side third, 464px), so every tracker page card and its LCD panels;
// - anything marked data-fit="<px>": laid out at that width.
// data-fit-wrap: the panel is laid out at its data-fit width, then shrunk to what its children
// use (the dashboard's row of fixed-width cards, centred with room either side at 1440).
// A fitted element's descendants are never fitted again. dagdaZoom(el) gives the scale an element
// is drawn at, for code that turns screen px from getBoundingClientRect into CSS px.
(() => {
  const MAIN = 928, SIDE = 464, STACK = 640;
  const SEL = "[data-fit], .split-main > *, .split-side > *";
  window.dagdaZoom = (el) => {
    let z = 1;
    for (let a = el; a && a.nodeType === 1; a = a.parentElement) z *= parseFloat(getComputedStyle(a).zoom) || 1;
    return z;
  };
  const design = (el) => (el.dataset.fit ? Number(el.dataset.fit) : el.parentElement.classList.contains("split-side") ? SIDE : MAIN);
  const room = (el) => {
    const p = el.parentElement, cs = getComputedStyle(p);
    return p.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  };
  const reset = (el) => { el.style.width = ""; el.style.zoom = ""; };
  // data-fit-wrap rows break where they come out most even (Ben, 11 Dec): the fewest rows
  // the cards fit in, then as even a count per row as fits, earlier rows taking the extra.
  // Five cards are 3 then 2 on desktop, but 2 then 3 on the Fold when a wide Calendar card
  // leaves no room for three on top. Breaks are zero-height .widgets-break elements.
  const compositions = (n, r) => {
    if (r === 1) return [[n]];
    const out = [];
    for (let k = n - r + 1; k >= 1; k--) for (const rest of compositions(n - k, r - 1)) out.push([k, ...rest]);
    return out;
  };
  const breakRows = (el, width) => {
    el.querySelectorAll(":scope > .widgets-break").forEach((b) => b.remove());
    if (!width) return;
    const cards = [...el.children].filter((k) => k.offsetWidth);
    const n = cards.length;
    if (n < 2 || n > 12) return;
    const gap = parseFloat(getComputedStyle(el).columnGap) || 0;
    const ws = cards.map((k) => k.offsetWidth);
    const fits = (counts) => {
      let i = 0;
      return counts.every((c) => {
        const row = ws.slice(i, (i += c));
        return row.reduce((a, b) => a + b, 0) + gap * (row.length - 1) <= width + 0.5;
      });
    };
    for (let r = 1; r <= n; r++) {
      const ok = compositions(n, r).filter(fits);
      if (!ok.length) continue;
      const spread = (c) => Math.max(...c) - Math.min(...c);
      ok.sort((a, b) => spread(a) - spread(b));  // stable: earlier-heavier first among equals
      let i = 0;
      for (const c of ok[0].slice(0, -1)) {
        i += c;
        const b = document.createElement("div");
        b.className = "widgets-break";
        b.setAttribute("aria-hidden", "true");
        el.insertBefore(b, cards[i]);
      }
      return;
    }
  };
  const fit = (el) => {
    let w = design(el);
    const r = room(el);
    const wrap = "fitWrap" in el.dataset;
    if (window.innerWidth <= STACK || r <= 0) {
      if (wrap) breakRows(el, 0);
      return reset(el);
    }
    if (r >= w) {
      reset(el);
      if (wrap) breakRows(el, r);
      return;
    }
    if (wrap) {
      el.style.zoom = "";
      el.style.width = w + "px";
      breakRows(el, w);
      let left = Infinity, right = -Infinity;
      for (const k of el.children) {
        const b = k.getBoundingClientRect();
        if (!b.width || !b.height) continue;  // not a row break
        left = Math.min(left, b.left);
        right = Math.max(right, b.right);
      }
      if (right > left) w = Math.ceil(right - left);
      if (r >= w) return reset(el);
    }
    el.style.width = w + "px";
    el.style.zoom = r / w;
  };
  let ro;
  const scan = () => {
    const all = [...document.querySelectorAll(SEL)].filter((el) => {
      const pos = getComputedStyle(el).position;
      return pos !== "fixed" && pos !== "absolute" && el.tagName !== "SCRIPT" && el.tagName !== "TEMPLATE";
    });
    const els = all.filter((el) => !all.some((o) => o !== el && o.contains(el)));
    if (ro) ro.disconnect();
    if (!els.length) return;
    els.forEach(fit);
    ro = new ResizeObserver(() => els.forEach(fit));
    new Set(els.map((el) => el.parentElement)).forEach((p) => ro.observe(p));
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", scan);
  else scan();
  document.addEventListener("htmx:afterSwap", scan);
})();

/* Calendar: an event's view and edit slide in from the left in a drawer (Ben, 7 Dec).
   [data-cal-open] links load into it; the edit form posts from it and a save reloads the
   week. No close key: a tap outside it or Escape shuts it. Without the drawer (an event's
   own page) the links just go to their pages. */
(() => {
  const drawer = () => document.getElementById("cal-drawer");
  const shut = (d) => { d.classList.remove("is-in"); d.classList.add("is-out"); setTimeout(() => { d.close(); d.classList.remove("is-out"); }, 180); };
  const fill = (d, html) => {
    const body = d.querySelector("[data-cal-body]");
    body.innerHTML = html; body.scrollTop = 0;
    if (window.htmx) htmx.process(body);
    if (!d.open) { d.showModal(); d.classList.add("is-in"); }
  };
  const load = async (d, href) => {
    const url = new URL(href, location.href); url.searchParams.set("drawer", "1");
    const r = await fetch(url, { headers: { "X-Requested-With": "fetch" } });
    if (r.ok) fill(d, await r.text()); else location.href = href;
  };
  document.addEventListener("click", (e) => {
    const d = drawer(); if (!d) return;
    const link = e.target.closest("[data-cal-open]");
    if (link) { e.preventDefault(); load(d, link.href); return; }
    if (e.target === d) shut(d);
  });
  document.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-cal-form]"), d = drawer();
    if (!form || !d) return;
    e.preventDefault();
    const r = await fetch(form.action, { method: "POST", body: new FormData(form) });
    if (r.redirected) location.href = r.url; else fill(d, await r.text());
  });
  document.addEventListener("keydown", (e) => { const d = drawer(); if (e.key === "Escape" && d?.open) { e.preventDefault(); shut(d); } });
  document.addEventListener("DOMContentLoaded", () => { const d = drawer(); if (d?.dataset.openUrl) load(d, d.dataset.openUrl); });
})();

/* Calendar stickers (Ben, 7 Dec): a title shrinks until it fits its sticky note, whole words
   kept. A block too short for its place line drops the place first. Floor 8px. */
(() => {
  const SEL = ".cal-block.cal-sticker, .cal-chip.cal-sticker, .cal-wstick a.cal-sticker:not(.cal-gymst)";
  const over = (el) => el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
  const fit = (el) => {
    el.classList.add("is-fitting");  // a sticker stacked behind must not count as overflow
    try { fit1(el); } finally { el.classList.remove("is-fitting"); }
  };
  // week stickers (Ben, 8 Dec): the title grows into a big empty sticker, a word a line if
  // it needs to, then shrinks back the same way; the time and sharpie rows stay as they are
  const TITLE_MAX = 24;
  // the tilted sharpie pokes a pixel or two past its row; that is not the title overflowing
  const overB = (el) => el.scrollHeight > el.clientHeight + 3 || el.scrollWidth > el.clientWidth + 3;
  const fitBlock = (el) => {
    const over = overB;
    const t = el.querySelector(".cal-btl"), place = el.querySelector(".cal-bl"), mark = el.querySelector(".cal-offmark");
    el.style.fontSize = ""; t.style.fontSize = ""; if (mark) mark.style.fontSize = "";
    if (place) place.hidden = false;
    // a sharpie wider than a narrow sticker shrinks on its own first
    const row = mark?.parentElement;
    if (row) {
      let m = parseFloat(getComputedStyle(mark).fontSize);
      while (row.scrollWidth > row.clientWidth + 3 && m > 12) { m -= 1; mark.style.fontSize = m + "px"; }
    }
    const base = parseFloat(getComputedStyle(t).fontSize);
    let size = TITLE_MAX;
    t.style.fontSize = size + "px";
    while (over(el) && size > base) { size -= 1; t.style.fontSize = size + "px"; }
    if (!over(el)) return;
    if (place) { place.hidden = true; if (!over(el)) return; }
    while (over(el) && size > 8) { size -= 0.5; t.style.fontSize = size + "px"; }
    if (mark && over(el)) {
      let m = parseFloat(getComputedStyle(mark).fontSize);
      while (over(el) && m > 14) { m -= 1; mark.style.fontSize = m + "px"; }
    }
  };
  const fit1 = (el) => {
    if (el.matches(".cal-block") && el.querySelector(".cal-btl")) return fitBlock(el);
    el.style.fontSize = "";
    const place = el.querySelector(".cal-bl");
    if (place) place.hidden = false;
    if (!over(el)) return;
    if (place) { place.hidden = true; if (!over(el)) return; }
    let size = parseFloat(getComputedStyle(el).fontSize);
    while (over(el) && size > 8) { size -= 0.5; el.style.fontSize = size + "px"; }
  };
  const all = () => document.querySelectorAll(SEL).forEach(fit);
  (document.fonts ? document.fonts.ready : Promise.resolve()).then(all);
  document.addEventListener("htmx:afterSettle", all);
  let t; addEventListener("resize", () => { clearTimeout(t); t = setTimeout(all, 120); });
})();

/* Month wall (Ben, 7 Dec): the grid fills the window below its top edge, never taller, and
   each day's stickers overlap just enough to stay inside their box. */
(() => {
  let grid;
  // A gym sticker on a day with notes goes in the free space under them, or beside the
  // date when the notes fill the box (Ben, 7 Dec: anywhere in the box, never forced).
  const gym = () => grid.querySelectorAll(".cal-wcell a.cal-gymst:not(.is-alone)").forEach((g) => {
    const cell = g.closest(".cal-wcell"), notes = [...cell.querySelectorAll(".cal-wstick a.cal-sticker")];
    g.style.left = g.style.top = g.style.right = "";
    if (!notes.length) return;
    // layout offsets, not screen boxes: the notes may still be mid stick-down animation
    const box = cell.querySelector(".cal-wstick");
    const low = box.offsetTop + Math.max(...notes.map((n) => n.offsetTop + n.offsetHeight));
    const room = cell.clientHeight - low, size = g.offsetHeight;
    if (room >= size + 4) g.style.top = low + (room - size) * 0.5 + "px";
    else { g.style.top = "2px"; g.style.left = "auto"; g.style.right = 8 + ((parseFloat(getComputedStyle(g).getPropertyValue("--gx")) || 0) % 30) + "px"; }
  });
  const lap = () => grid.querySelectorAll(".cal-wstick").forEach((box) => {
    const notes = [...box.querySelectorAll("a.cal-sticker")];
    notes.forEach((n) => n.style.removeProperty("--lap"));
    if (notes.length < 2) return;
    const room = box.clientHeight, used = notes.reduce((t, n) => t + n.offsetHeight, 0);
    const gap = used + 3 * (notes.length - 1) > room ? (room - used) / (notes.length - 1) : 3;
    notes.forEach((n) => n.style.setProperty("--lap", gap + "px"));
  });
  // the day card is zoomed to fit on the fold, so screen px are divided by that zoom (Ben, 8 Dec)
  const zoom = (el) => { let z = 1; for (let e = el; e; e = e.parentElement) z *= parseFloat(getComputedStyle(e).zoom) || 1; return z; };
  const size = () => {
    // the week fills the screen to the same bottom edge as the month (Ben, 8 Dec)
    const body = document.querySelector(".cal-grid .cal-gbody");
    if (body && body.offsetParent) {
      const top = body.getBoundingClientRect().top + scrollY;
      body.style.height = Math.max(360, (innerHeight - top - 40) / zoom(body) - 13) + "px";
    }
    grid = document.querySelector(".cal-wgrid");
    if (!grid) return;
    const top = grid.getBoundingClientRect().top + scrollY;
    grid.style.height = Math.max(460, (innerHeight - top - 40) / zoom(grid)) + "px";
    lap(); gym();
  };
  // Size it at once and again in the same frame as an htmx swap, so a turning month never
  // shows a collapsed grid for a frame (Ben, 8 Dec: it flashed between months).
  size();
  (document.fonts ? document.fonts.ready : Promise.resolve()).then(size);
  document.addEventListener("htmx:afterSwap", size);
  document.addEventListener("htmx:afterSettle", size);
  let t; addEventListener("resize", () => { clearTimeout(t); t = setTimeout(size, 120); });
})();

/* Calendar changes (Ben, 7 Dec): turning the month, or switching week and month, peels every
   sticker off first. The month drum then swaps the page and the new month's stickers stick
   down; a switch also has the LCD flicker back on before the stickers come in. The closed
   phone (640px and under) has no month view: it goes to the week. */
(() => {
  const PEEL = 640;
  const page = () => document.querySelector(".cal-page");
  const wall = document.querySelector(".cal-wall[data-week-url]");
  if (wall && matchMedia("(max-width: 640px)").matches) { location.replace(wall.dataset.weekUrl); return; }
  // random order, not left to right (Ben, 8 Dec)
  const number = (root) => root.querySelectorAll("a.cal-sticker").forEach((s) => s.style.setProperty("--n", Math.floor(Math.random() * 24)));
  // each sticker peels from an edge picked at random (Ben, 8 Dec)
  const edges = (root) => root.querySelectorAll("a.cal-sticker").forEach((s) => s.style.setProperty("--pa", `${Math.floor(Math.random() * 360)}deg`));
  // turning the week (Ben, 8 Dec): the new week's stickers go on once the swap lands
  // days whose colour changes (holiday, today, outside the month) redraw it (Ben, 8 Dec)
  let turning = false, arriving = false, rehour = false, strip = null, before = [], names = [];
  const roll = (p, was) => {
    const drum = p.querySelector("nav[data-drum] .drum"), days = drum && drum.querySelector(".days");
    if (!days) return;
    const t = document.createElement("template");
    t.innerHTML = was.html.trim();
    const ghost = t.content.firstElementChild;
    ghost.setAttribute("aria-hidden", "true");
    ghost.querySelectorAll("a").forEach((k) => { k.removeAttribute("href"); k.removeAttribute("hx-get"); });
    Object.assign(ghost.style, { position: "absolute", inset: "0", pointerEvents: "none" });
    drum.appendChild(ghost);
    const d = was.down ? 1 : -1, ease = { duration: 420, easing: "cubic-bezier(.3,.7,.3,1)" };
    days.animate([{ transform: `translateY(${-d * 100}%)` }, { transform: "none" }], ease);
    ghost.animate([{ transform: "none" }, { transform: `translateY(${d * 100}%)` }], { ...ease, fill: "forwards" }).finished.then(() => ghost.remove());
  };
  const KEYS = ["is-holiday", "is-today", "is-out"];
  const cells = (p) => [...p.querySelectorAll(".cal-col, .cal-wcell, .cal-ghead .cal-dh")];
  // a day name only changes colour for a holiday; today just lights the column (Ben, 8 Dec)
  const state = (c) => KEYS.filter((k) => c.classList.contains(k) && (k === "is-holiday" || !c.classList.contains("cal-dh"))).join(" ");
  document.addEventListener("htmx:afterSwap", () => {
    if (rehour) {
      rehour = false;
      const p = page();
      if (p) { number(p); p.classList.add("is-hourdraw"); }
      return;
    }
    if (arriving) {
      arriving = false;
      const p = page();
      if (p) { number(p); p.classList.add("is-arriving"); if (strip) roll(p, strip); }
      strip = null;
      return;
    }
    if (!turning) return;
    turning = false;
    const p = page();
    if (!p) return;
    cells(p).forEach((c, i) => {
      const was = before[i];
      if (was === undefined || was === state(c)) return;
      c.classList.add("is-recolour", ...was.split(" ").filter(Boolean).map((k) => k.replace("is-", "was-")));
    });
    if (!p.querySelector(".cal-wall")) { number(p); p.classList.add("is-turning"); }
    // a day name changing colour fades out in its old colour first (Ben, 8 Dec)
    p.querySelectorAll(".cal-ghead .cal-dh").forEach((h, i) => {
      const old = names[i], b = h.querySelector("b");
      if (!old || !b || !h.classList.contains("is-recolour")) return;
      const g = document.createElement("b");
      g.className = "cal-dh-was"; g.setAttribute("aria-hidden", "true"); g.textContent = old.t;
      g.style.color = old.c; g.style.textShadow = old.s; g.style.left = `${b.offsetLeft}px`; g.style.top = `${b.offsetTop}px`;
      h.appendChild(g);
      const rb = b.getBoundingClientRect(), rg = g.getBoundingClientRect();
      g.style.left = `${b.offsetLeft + rb.left - rg.left}px`; g.style.top = `${b.offsetTop + rb.top - rg.top}px`;
      g.addEventListener("animationend", () => g.remove());
    });

  });
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest(".cal-viewkeys a[href], .cal-page .weekstrip a[href], a.cal-fullkey[href]");
    const view = a && !!a.closest(".cal-viewkeys"), hours = a && a.classList.contains("cal-fullkey");
    if (!a || a.dataset.peeled || (view && a.classList.contains("is-down")) || ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
    const p = page();
    if (!p || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    ev.preventDefault(); ev.stopImmediatePropagation();
    number(p); edges(p); p.classList.add("is-peeling");
    // the 24h key redraws the grid like a switch: stickers off, LCD redrawn, new ones on (Ben, 8 Dec)
    if (view) p.classList.add("is-switching");
    if (hours) p.classList.add("is-rehour");  // only the hours and their lines redraw
    a.closest(".vs")?.classList.add("is-flip");
    if (hours) a.classList.toggle("is-down");
    const swap = view || hours;
    if (swap && a.href.includes("month=")) p.querySelector(".cal-didslot")?.classList.add("is-closing");
    setTimeout(() => {
      // swapped in place, no reload (Ben, 8 Dec); the other view redraws on arrival
      if (swap && window.htmx) {
        if (view) arriving = true;
        else rehour = true;
        // the drum's segments are pushed out by the other view's coming in (Ben, 8 Dec):
        // to the week they come down from above, back to the month up from below
        const old = view && p.querySelector("nav[data-drum] .days");
        strip = old ? { html: old.outerHTML, down: !a.href.includes("month=") } : null;
        htmx.ajax("GET", a.href, { target: "#page", select: "#page", swap: "outerHTML" })
          .then(() => history.pushState({ htmx: true }, "", a.href));
        return;
      }
      if (swap) { location.href = a.href; return; }
      turning = true; before = cells(p).map(state);
      names = [...p.querySelectorAll(".cal-ghead .cal-dh b")].map((b) => { const cs = getComputedStyle(b); return { t: b.textContent, c: cs.color, s: cs.textShadow }; }); a.dataset.peeled = "1"; a.click(); delete a.dataset.peeled;
    }, PEEL);
  }, true);
})();

/* Dashboard Calendar card (Ben, 8 Dec): as many rows of notes as fill the window. They are
   stickers on a screen, so a last one that would run past the bottom is shunted up to
   overlap the one above a little (never more than half of itself), else it isn't shown. */
(() => {
  const fill = () => document.querySelectorAll(".cld-notes").forEach((box) => {
    const rows = [...box.querySelectorAll(".cld-row")];
    rows.forEach((r) => { r.hidden = false; r.style.marginTop = ""; });
    const room = box.clientHeight - parseFloat(getComputedStyle(box).paddingBottom);
    let full = false;
    rows.forEach((r) => {
      if (full) { r.hidden = true; return; }
      const over = r.offsetTop + r.offsetHeight - room;
      if (over <= 0) return;
      full = true;
      if (r === rows[0] || over > r.offsetHeight / 2) { r.hidden = true; return; }
      r.style.marginTop = `-${over}px`;
    });
  });
  (document.fonts ? document.fonts.ready : Promise.resolve()).then(fill);
  // On the swap itself, before the browser paints: the dashboard re-renders every few seconds
  // while brigit works, and waiting for the settle let the hidden rows flash up (Ben, 8 Dec).
  document.addEventListener("htmx:afterSwap", fill);
  document.addEventListener("htmx:afterSettle", fill);
  let t; addEventListener("resize", () => { clearTimeout(t); t = setTimeout(fill, 120); });
})();

/* Event form: the + key beside "new category" makes it now and latches its key, so several
   can be added before Save (Ben, 8 Dec). Enter in the box does the same. */
(() => {
  const csrf = () => document.cookie.match(/csrftoken=([^;]+)/)?.[1] || document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
  const add = async (key) => {
    const box = key.closest(".cal-cats"), input = box.querySelector("[data-cat-new]");
    const name = input.value.trim();
    if (!name) { input.focus(); return; }
    const r = await fetch(key.dataset.catAdd, { method: "POST", headers: { "X-CSRFToken": csrf() }, body: new URLSearchParams({ name }) });
    if (!r.ok) return;
    const t = document.createElement("template"); t.innerHTML = await r.text();
    const set = box.querySelector(".cal-catset");
    t.content.querySelectorAll(".cal-cat").forEach((made) => {
      const v = made.querySelector("input").value.toLowerCase();
      const have = [...set.querySelectorAll("input[name=category]")].find((i) => i.value.toLowerCase() === v);
      if (have) have.checked = true; else set.append(made);
    });
    input.value = "";
  };
  document.addEventListener("click", (e) => { const k = e.target.closest("[data-cat-add]"); if (k) { e.preventDefault(); add(k); } });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches("[data-cat-new]")) return;
    e.preventDefault(); add(e.target.closest(".cal-cats").querySelector("[data-cat-add]"));
  });
})();

// The log bar drawer on every page. Anything marked [data-logdock-toggle] (the bottom tab,
// the phone dock's log key) opens it; tapping outside or Escape closes it; after a send it
// flashes and tucks itself away, unless the chat is up: brigit's reply will show there.
// The Chat key slides the conversation up above it (Ben, 27 Dec). On desktop the log bar is
// always there, so the key opens and shuts everything; on Fold and phone the drawer comes up
// with the chat unless it was last put away. Scrolling up brings in earlier messages, and the
// waiting key steps through the open questions, newest first.
(() => {
  const STORE = "dagda.chat", desktop = matchMedia("(min-width: 1200px)");
  const drawer = () => document.getElementById("chat"), up = () => document.body.classList.contains("chat-open");
  const scroller = () => drawer().firstElementChild;
  let seen = null, now = null, shown = 0, turn = 0, latest, toEnd = false, tuck; // seen: the state the chat on screen was fetched in
  const load = (how) => (latest = fetchIn(how));
  const fetchIn = async ({ n, bottom } = {}) => {
    const d = drawer(); if (!d || !up()) return;
    if (n) shown = Math.max(shown, n);
    if (bottom) toEnd = true;
    const state = now, box = scroller(), mine = ++turn;
    let html; try { const r = await fetch(`${d.dataset.chatUrl}${shown ? `?n=${shown}` : ""}`); if (!r.ok || r.redirected) return; html = await r.text(); } catch { return; }
    if (mine !== turn) return latest; // a later one is on its way
    // Not swapped under the cursor while an answer is being typed: the next poll tries again.
    if (box.contains(document.activeElement) && document.activeElement.value?.trim() && document.activeElement.matches("textarea")) return;
    const t = document.createElement("template"); t.innerHTML = html.trim();
    const fresh = t.content.firstElementChild; if (fresh?.id !== "ch-list") return;
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60, top = box.getBoundingClientRect().top;
    // The line you were reading stays where it is, whatever came in above it.
    const reading = [...box.querySelectorAll("[data-line]")].filter((l) => l.getBoundingClientRect().bottom > top).map((l) => [l.dataset.line, l.getBoundingClientRect().top]);
    // An answer left half typed moves to its question's new line.
    box.querySelectorAll("[data-answer] textarea").forEach((old) => {
      const same = old.value && fresh.querySelector(`[data-answer][action="${old.form.getAttribute("action")}"] textarea`);
      if (same) same.value = old.value;
    });
    const lit = box.querySelector(".is-lit")?.dataset.line;
    box.firstElementChild.replaceWith(fresh);
    if (window.htmx) htmx.process(fresh);
    fresh.querySelectorAll("textarea").forEach(grow);
    const line = (key) => fresh.querySelector(`[data-line="${key}"]`);
    if (lit) line(lit)?.classList.add("is-lit");
    seen = state;
    if (toEnd || atEnd) { box.scrollTop = box.scrollHeight; toEnd = false; return; }
    const kept = reading.find(([key]) => line(key));
    if (kept) box.scrollTop += line(kept[0]).getBoundingClientRect().top - kept[1];
  };
  const earlier = () => {
    const key = drawer()?.querySelector("[data-chat-earlier]"); if (!key || key.disabled) return;
    key.disabled = true; load({ n: +key.dataset.chatEarlier }).then(() => { key.disabled = false; });
  };
  // The next open question up from the last one shown, further back than the chat goes so far
  // if need be. One too old to fetch opens on its own page.
  const next = async (fromStart) => {
    const box = scroller(), key = box.querySelector("[data-chat-waiting]"); if (!key) return;
    const open = () => [...box.querySelectorAll("[data-open]")].reverse();
    let all = open(), i = fromStart ? 0 : all.findIndex((l) => l.classList.contains("is-lit")) + 1;
    if (!all[i] && +key.dataset.reach > +box.firstElementChild.dataset.shown) { await load({ n: +key.dataset.reach }); all = open(); }
    if (!all[i] && key.dataset.far) { location.href = key.dataset.far; return; }
    const line = all[i] || all[0]; if (!line) return;
    all.forEach((l) => l.classList.toggle("is-lit", l === line));
    box.scrollTo({ top: box.scrollTop + line.getBoundingClientRect().top - box.getBoundingClientRect().top - 56 });
  };
  const chat = (open) => {
    const d = drawer(); if (!d) return null;
    document.body.classList.toggle("chat-open", open);
    document.querySelectorAll("[data-chat-toggle]").forEach((k) => k.setAttribute("aria-expanded", String(open)));
    // The two become one screen; on the way down it stays one until the chat is gone.
    const screen = document.querySelector("[data-chat-screen]");
    clearTimeout(tuck);
    if (!open) { tuck = setTimeout(() => screen.classList.remove("lcd"), 320); return null; }
    screen.classList.add("lcd");
    // It opens on the latest again, unless an answer further back is half typed.
    if (![...d.querySelectorAll("[data-answer] textarea")].some((t) => t.value)) shown = 0;
    return load({ bottom: true });
  };
  const remembered = () => { try { return localStorage.getItem(STORE) !== "away"; } catch { return true; } };
  const set = (open, { show, focus = true } = {}) => {
    if (!document.querySelector(".logdock")) return null;
    document.body.classList.toggle("log-open", open);
    const loaded = chat(open && (show || desktop.matches || remembered()));
    document.querySelectorAll(".logdock-tab").forEach((b) => b.setAttribute("aria-expanded", String(open)));
    const box = document.querySelector(".logbar textarea");
    if (open && focus && box) setTimeout(() => box.focus({ preventScroll: true }), 150);
    return loaded;
  };
  document.addEventListener("click", async (e) => {
    if (e.target.closest("[data-logdock-toggle]")) set(!document.body.classList.contains("log-open"));
    if (e.target.closest("[data-chat-earlier]")) earlier();
    if (e.target.closest("[data-chat-show]")) set(!up(), { show: true, focus: false }); // the header's processing screen
    if (e.target.closest("[data-chat-waiting]")) {
      const opened = !up();
      if (opened) await set(true, { show: true, focus: false });
      next(opened);
    }
    if (!e.target.closest("[data-chat-toggle]")) return;
    if (desktop.matches) { set(!up()); return; }
    try { localStorage.setItem(STORE, up() ? "away" : "up"); } catch { /* not remembered */ }
    chat(!up());
  });
  // Scroll events don't bubble, so this listens on the way down.
  document.addEventListener("scroll", (e) => { if (e.target === drawer()?.firstElementChild && e.target.scrollTop < 400 && up()) earlier(); }, { capture: true, passive: true });
  document.addEventListener("dagda:polled", (e) => { now = e.detail; if (up() && now !== seen) load(); });
  document.addEventListener("questions-changed", () => load());
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.body.classList.contains("log-open")) set(false); });
  document.addEventListener("dagda:logged", (e) => {
    if (!e.target.closest?.(".logdock")) return;
    if (up()) load({ bottom: true }); else setTimeout(() => { if (!up()) set(false); }, 650);
  });
})();

// The on-screen keyboard. Marks body.kb-open while it's up over a text box, and where the
// browser only shrinks the visible area (not the page), sets --kb to the keyboard's height
// so drawers can sit above it.
(() => {
  const vv = window.visualViewport;
  if (!vv) return;
  const typing = () => document.activeElement && document.activeElement.matches("input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), textarea, [contenteditable]");
  let tallest = Math.max(window.innerHeight, vv.height);
  const update = () => {
    if (!typing()) tallest = Math.max(window.innerHeight, vv.height);
    const kb = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
    document.documentElement.style.setProperty("--kb", `${kb}px`);
    document.body.classList.toggle("kb-open", Boolean(typing() && tallest - vv.height > 120));
  };
  vv.addEventListener("resize", update);
  vv.addEventListener("scroll", update);
  window.addEventListener("resize", update);
  document.addEventListener("focusin", () => setTimeout(update, 50));
  document.addEventListener("focusout", () => setTimeout(update, 50));
  update();
})();

/* Processing screen (Ben, 8 Dec): pixel cubes in the little square CRT left of the wordmark,
   only while brigit is running a job. Three animations in turn: 1 rain, cubes drop in from
   the top filling the rows from the bottom; 2 spiral, cubes come in square to each arm from
   outside, spiralling out from the centre; 3 columns, cubes come in from the sides building
   columns out from the centre. Each fills the screen, holds, fades, and the next begins.
   Every cube moves at one steady speed and they launch on an even beat. When brigit stops
   (queue empty, or everything waiting on a question), no more launch: the last one lands,
   whatever is on screen fades, and the next start is a random one of the three. */
(() => {
  const N = 5;
  const all = [];
  for (let r = 0; r < N; r++) for (let c = 0; c < N; c++) all.push({ r, c });
  const rain = () => {
    const out = [];
    for (let r = N - 1; r >= 0; r--) for (let c = 0; c < N; c++) out.push({ r, c, from: "top" });
    return out;
  };
  const spiral = () => {
    const out = []; let t = 0, b = N - 1, l = 0, rt = N - 1;
    while (t <= b && l <= rt) {
      // Each cube comes in square to the arm it lands on, from the outside (Ben, 8 Dec).
      for (let c = l; c <= rt; c++) out.push({ r: t, c, from: "top" });
      for (let r = t + 1; r <= b; r++) out.push({ r, c: rt, from: "right" });
      if (t < b) for (let c = rt - 1; c >= l; c--) out.push({ r: b, c, from: "bottom" });
      if (l < rt) for (let r = b - 1; r > t; r--) out.push({ r, c: l, from: "left" });
      t++; b--; l++; rt--;
    }
    return out.reverse(); // Ben: built from the centre outwards
  };
  const columns = () => {
    const mid = (N - 1) / 2, out = [];
    const cols = [...Array(N).keys()].sort((a, b) => Math.abs(a - mid) - Math.abs(b - mid) || a - b);
    // Paired columns either side of the centre build together, a cube from each side in turn.
    for (let i = 0; i < cols.length; ) {
      const pair = cols[i + 1] !== undefined && Math.abs(cols[i + 1] - mid) === Math.abs(cols[i] - mid) ? [cols[i], cols[i + 1]] : [cols[i]];
      for (let r = N - 1; r >= 0; r--) pair.forEach((c, k) => out.push({ r, c, from: c < mid || (c === mid && r % 2) ? "left" : "right" }));
      i += pair.length;
    }
    return out;
  };
  const shows = [rain, spiral, columns];
  const slow = matchMedia("(prefers-reduced-motion: reduce)").matches ? 1.5 : 1;
  const perCell = 140 * slow, beat = 420 * slow, hold = 350 * slow, fade = 500 * slow;
  // One cell = two raster tiles (the CRT mask is 3px), so every cube covers 2x2 dots.
  const cell = 6, cube = 5;
  const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const run = async (btn) => {
    const scr = btn.querySelector(".proc-scr"); if (!scr || scr.dataset.on) return;
    scr.dataset.on = "1";
    const on = () => btn.classList.contains("is-busy") && !document.hidden;
    scr.style.setProperty("--cube", cube + "px");
    const pad = (cell - cube) / 2;
    if (!scr.querySelector(".pc")) all.forEach(({ r, c }) => {
      const i = document.createElement("i"); i.className = "pc"; i.dataset.rc = r + "," + c;
      i.style.left = c * cell + pad + "px"; i.style.top = r * cell + pad + "px";
      scr.append(i);
    });
    const cubes = {}; scr.querySelectorAll(".pc").forEach((i) => { cubes[i.dataset.rc] = i; });
    let n = Math.floor(Math.random() * shows.length);
    while (on()) {
      const anims = [];
      for (const { r, c, from } of shows[n % shows.length]()) {
        if (!on()) break; // stopped: launch nothing more
        const dx = from === "left" ? -(c + 1) * cell : from === "right" ? (N - c) * cell : 0;
        const dy = from === "top" ? -(r + 1) * cell : from === "bottom" ? (N - r) * cell : 0;
        const fly = (Math.max(Math.abs(dx), Math.abs(dy)) / cell) * perCell;
        anims.push(cubes[r + "," + c].animate(
          [{ transform: `translate(${dx}px, ${dy}px)`, opacity: 1 }, { transform: "none", opacity: 1 }],
          { duration: fly, easing: "linear", fill: "forwards" }));
        await wait(beat);
      }
      const stopped = !on();
      await Promise.all(anims.map((a) => a.finished.catch(() => {}))); // the last launched lands
      if (on()) await wait(hold);
      const fades = anims.map((a) => a.effect.target.animate([{ opacity: 1 }, { opacity: 0 }], { duration: fade, easing: "ease-out", fill: "forwards" }));
      await Promise.all(fades.map((f) => f.finished.catch(() => {})));
      anims.forEach((a) => a.cancel()); fades.forEach((f) => f.cancel());
      n = stopped ? Math.floor(Math.random() * shows.length) : n + 1; // a fresh start is random
      await wait(150);
    }
    delete scr.dataset.on;
  };
  const check = () => document.querySelectorAll("[data-proc].is-busy").forEach(run);
  const mo = new MutationObserver(check);
  document.querySelectorAll("[data-proc]").forEach((b) => mo.observe(b, { attributes: true, attributeFilter: ["class"] }));
  document.addEventListener("visibilitychange", check);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", check); else check();
})();

/* CRT screens scrolled out of view rest their roll bar (cassette.css), so a long page full of
   screens isn't repainting dozens nobody can see. Screens that turn up later (htmx swaps, the
   bell's lists) are picked up on the next swap; until then they just keep rolling. */
(() => {
  if (!window.IntersectionObserver) return;
  const S = ".lcd, .sevenseg, .meal-clock, .hm-window";
  const io = new IntersectionObserver((seen) => seen.forEach((e) => e.target.toggleAttribute("data-crt-idle", !e.isIntersecting)), { rootMargin: "100px" });
  const seen = new WeakSet();
  const scan = () => document.querySelectorAll(S).forEach((el) => {
    if (seen.has(el) || el.parentElement?.closest(S)) return;
    seen.add(el); io.observe(el);
  });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", scan); else scan();
  document.addEventListener("htmx:afterSettle", scan);
  setInterval(scan, 5000); // the bell's own swaps aren't htmx
})();

// Settings: sections fold open in place. An address that names one (/settings/alerts/, or an
// older #st-alerts) opens it and scrolls to it. A reload or coming back keeps what was open.
(() => {
  const page = document.querySelector("[data-settings]");
  if (!page) return;
  const KEY = "dagda:settings-open";
  const all = [...page.querySelectorAll(".sx-sec")];
  const kind = performance.getEntriesByType("navigation")[0]?.type;
  let kept = null;
  try { kept = JSON.parse(sessionStorage.getItem(KEY)); } catch { /* storage off */ }
  if (Array.isArray(kept) && (kind === "reload" || kind === "back_forward")) all.forEach((d) => { d.open = kept.includes(d.id); });
  else {
    const hash = location.hash.slice(1);
    const named = all.find((d) => d.id === hash) || all.find((d) => d.id === `st-${page.dataset.settings}`);
    if (named) {
      all.forEach((d) => { d.open = d === named; });
      named.scrollIntoView();
    }
    // System has the side third to itself on a wide screen, so it starts open there.
    if (matchMedia("(min-width: 1200px)").matches) page.querySelector("#st-system").open = true;
  }
  const keep = () => { try { sessionStorage.setItem(KEY, JSON.stringify(all.filter((d) => d.open).map((d) => d.id))); } catch { /* storage off */ } };
  keep();
  all.forEach((d) => d.addEventListener("toggle", keep));
})();

// Settings sections that save as you go ([data-autosave] on the form): every change posts the
// section, one post at a time so the last change wins. Problems show above the rows and
// nothing is saved until they're put right. data-autosave="reload" loads the page again after
// (the theme). A change left in a box is saved when you leave the page.
document.querySelectorAll("form[data-autosave]").forEach((form) => {
  const section = form.closest(".sx-sec");
  const lamp = section.querySelector("[data-save-state]");
  const box = form.querySelector("[data-save-errors]");
  const say = (state, text) => { lamp.className = `sx-saved is-${state}`; lamp.textContent = text; };
  let busy = false, again = false;
  const save = async () => {
    if (busy) { again = true; return; }
    busy = true;
    say("saving", "Saving");
    try {
      const res = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Autosave": "1" }, keepalive: true });
      if (res.redirected || !(res.headers.get("Content-Type") || "").includes("json")) throw new Error("not saved");
      const { errors, state } = await res.json();
      box.replaceChildren(...errors.map((e) => Object.assign(document.createElement("p"), { className: "message error", textContent: e })));
      if (errors.length) say("bad", "Not saved");
      else if (form.dataset.autosave === "reload" && !again) return location.reload();
      else { say("saved", "Saved"); section.querySelector("[data-section-state]").textContent = state; }
    } catch { say("bad", "Not saved"); }
    busy = false;
    if (again) { again = false; save(); }
  };
  form.addEventListener("change", save);
  form.addEventListener("submit", (e) => { e.preventDefault(); save(); });
  addEventListener("pagehide", () => { if (form.contains(document.activeElement)) document.activeElement.blur(); });
});

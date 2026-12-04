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

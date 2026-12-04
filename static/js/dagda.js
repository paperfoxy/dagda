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

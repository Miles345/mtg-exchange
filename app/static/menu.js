// Close the account menu on Escape, or when the person clicks or tabs out of it.
(() => {
  const menu = document.querySelector(".user-menu");
  if (!menu) return;
  const closeIfOutside = (e) => { if (!menu.contains(e.target)) menu.open = false; };
  document.addEventListener("click", closeIfOutside);
  document.addEventListener("focusin", closeIfOutside);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !menu.open) return;
    menu.open = false;
    menu.querySelector("summary").focus();
  });
})();

// Exchange page: keep the totals and the difference in step with the chosen quantities.
document.addEventListener("input", (e) => {
  const section = e.target.closest("[data-trade]");
  if (!section || !e.target.dataset.side) return;
  const sum = { get: 0, give: 0 };
  let cards = 0;
  for (const input of section.querySelectorAll("input[data-side]")) {
    const quantity = Math.max(0, Number(input.value) || 0);
    sum[input.dataset.side] += quantity * Number(input.dataset.price);
    cards += quantity;
  }
  const box = section.querySelector(".balance");
  const money = (v) => box.dataset.symbol + v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  for (const side of ["get", "give"]) box.querySelector(`[data-total=${side}]`).textContent = money(sum[side]);
  const diff = Math.round((sum.get - sum.give) * 100) / 100;
  box.querySelector(".diff").textContent = !diff ? "Even trade"
    : `${diff > 0 ? "You get" : box.dataset.other + " gets"} ${money(Math.abs(diff))} more`;
  const propose = section.querySelector("form[id^=propose-] button");
  if (propose) propose.disabled = !cards;
});

// Trade page: a changed choice of copies has to be saved before the trade can go on without it.
document.addEventListener("input", (e) => {
  const form = e.target.closest(".copies");
  if (!form) return;
  form.querySelector("button").textContent = "Save copies first";
  for (const button of document.querySelectorAll(".trade-bar button")) button.disabled = true;
});

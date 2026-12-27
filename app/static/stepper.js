// The − 2 + controls on your own cards. htmx saves on "change"; this keeps the number valid and
// puts the last saved one back if saving fails.
(() => {
  const sync = (input) => {
    const stepper = input.closest(".stepper");
    stepper.querySelector("[data-step='-1']").disabled = Number(input.value) <= Number(input.min);
    stepper.querySelector("[data-step='1']").disabled = Number(input.value) >= Number(input.max);
  };

  document.addEventListener("click", (e) => {
    const button = e.target.closest(".stepper [data-step]");
    if (!button) return;
    const input = button.closest(".stepper").querySelector("input");
    const next = Number(input.value) + Number(button.dataset.step);
    if (next < Number(input.min) || next > Number(input.max)) return;
    input.value = next;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // Capture phase, so a bad number is gone before htmx sends it.
  document.addEventListener("change", (e) => {
    if (!e.target.matches(".stepper input")) return;
    if (!e.target.value || !e.target.checkValidity()) {
      e.target.value = e.target.defaultValue;
      e.stopPropagation();
    }
    sync(e.target);
  }, true);

  document.addEventListener("htmx:afterRequest", (e) => {
    const input = e.target;
    if (!input.matches?.(".stepper input")) return;
    const stepper = input.closest(".stepper");
    stepper.classList.toggle("failed", !e.detail.successful);
    if (e.detail.successful) input.defaultValue = e.detail.requestConfig.parameters.quantity;
    else input.value = input.defaultValue;
    sync(input);
  });
})();

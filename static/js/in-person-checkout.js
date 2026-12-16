(() => {
  const form = document.querySelector("[data-registration-payment]");
  const payment = form?.querySelector("select[name=payment]");
  if (!payment?.options.length) return;

  const methods = form.querySelector("[data-payment-methods]");
  const choices = methods.querySelector("[data-method-choices]");
  const template = form.querySelector("[data-method-template]");
  const installments = form.querySelector("[data-installments]");
  const installmentSelect = installments.querySelector("select");
  const breakdown = installments.querySelector("p");
  const discountRow = form.querySelector("[data-discount-row]");
  const surchargeRow = form.querySelector("[data-surcharge-row]");
  const total = form.querySelector("[data-payment-total]");
  const submit = form.querySelector("button[type=submit]");
  const optionsByMethod = new Map();
  const radios = new Map();
  const card = "CREDIT_CARD";

  for (const option of payment.options) {
    const method = option.dataset.method;
    if (!optionsByMethod.has(method)) optionsByMethod.set(method, []);
    optionsByMethod.get(method).push(option);
    if (method === card) installmentSelect.add(new Option(option.text, option.value));
  }

  for (const [method, options] of optionsByMethod) {
    const choice = template.content.firstElementChild.cloneNode(true);
    const radio = choice.querySelector("input");
    const { methodLabel, total: methodTotal } = options[0].dataset;
    radio.value = method;
    choice.querySelector(".registration-method__name").textContent = methodLabel;
    choice.querySelector(".registration-method__detail").textContent =
      method === card && options.length > 1 ? `Até ${options.length} parcelas` : methodTotal;
    choices.append(choice);
    radios.set(method, radio);
  }

  function renderSelection() {
    const { method, methodLabel, total: price, discount, surcharge, breakdown: parts } =
      payment.selectedOptions[0].dataset;
    radios.get(method).checked = true;
    installments.hidden = method !== card;
    if (method === card) installmentSelect.value = payment.value;
    breakdown.textContent = parts;
    breakdown.hidden = !parts;
    total.textContent = price;
    discountRow.hidden = !discount;
    discountRow.querySelector("dd").textContent = discount ? `− ${discount}` : "";
    surchargeRow.hidden = !surcharge;
    surchargeRow.querySelector("dd").textContent = surcharge ? `+ ${surcharge}` : "";
    submit.textContent = method === card ? `Pagar ${price} no cartão` : `Pagar ${price} via ${methodLabel}`;
  }

  methods.addEventListener("change", (event) => {
    const method = event.target.value;
    payment.value = method === card ? installmentSelect.value : optionsByMethod.get(method)[0].value;
    renderSelection();
    window.dispatchEvent(new CustomEvent("cetremer:payment-method-selected", { detail: method }));
  });
  installmentSelect.addEventListener("change", () => {
    payment.value = installmentSelect.value;
    renderSelection();
  });
  window.addEventListener("pageshow", renderSelection);

  renderSelection();
  form.querySelector("[data-payment-source]").hidden = true;
  form.querySelector("[data-total-row]").hidden = false;
  methods.hidden = false;
})();

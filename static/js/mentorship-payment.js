(() => {
  const total = document.currentScript.dataset.total;
  const options = document.querySelector('#boleto-options');
  const select = options.querySelector('select');
  const guidance = document.querySelector('#payment-guidance');
  const detail = document.querySelector('#installment-detail');
  const amounts = JSON.parse(document.querySelector('#installment-details').textContent);

  function update() {
    const method = select.form.querySelector('[name="method"]:checked')?.value;
    const boleto = method === 'BOLETO';
    options.disabled = options.hidden = !boleto;
    select.required = boleto;
    if (!boleto) select.value = '1';
    guidance.hidden = boleto;
    guidance.textContent = method === 'PIX' ? 'Pix à vista · ' + total : 'Selecione a forma de pagamento.';
    detail.textContent = boleto ? amounts[select.value] || '' : '';
    detail.hidden = !detail.textContent;
  }

  select.form.addEventListener('change', update);
  window.addEventListener('pageshow', update);
  update();
})();

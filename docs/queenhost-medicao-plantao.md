# Medição da VSL do Plantão Sem GPT

Depois da homologação e da publicação do relatório na Emergensimples, confirme que a plataforma serve o coletor atualizado em `/static/js/sales-funnel.js`, que `SALES_FUNNEL_ENABLED=1` e que a origem HTTPS da LP está em `SALES_FUNNEL_LANDING_ORIGINS`.

Na QueenHost, faça uma cópia do HTML publicado em `https://cetremer.com.br/plantaosemgpt/vsl/`. Insira a tag abaixo uma única vez, imediatamente antes de `</body>`, depois do script que define os destinos dos dois botões.

```html
<script defer
  src="https://emergensimples.gomut.com.br/static/js/sales-funnel.js"
  data-funnel-site="landing"
  data-funnel-program="psgt"
  data-funnel-endpoint="https://emergensimples.gomut.com.br/medicao/inscricoes/"></script>
```

Para validar, abra a VSL em uma janela anônima. Aceite a medição, reproduza com som, aguarde a liberação da oferta e abra o checkout. No painel, selecione a página Plantão Sem GPT e confira os eventos pelo horário em Jornadas recentes. Em outra sessão, recuse a medição e confirme que o botão de compra continua funcionando sem o parâmetro `jornada`. Encerre antes de enviar dados ao Asaas. Registre o resultado e o horário no relatório de publicação.

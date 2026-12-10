# Integração Asaas no CETREMER

A conexão do painel consulta a carteira e a aprovação cadastral antes de salvar a chave criptografada. A compra avulsa por Pix e cartão à vista opera no Sandbox isolado. As configurações públicas mantêm a abertura de checkout e o webhook financeiro desligados. A conexão pode ser publicada separadamente para que o titular cadastre a chave diretamente no painel. [Guia da Danubia](guia-asaas-danubia.md)

## Conexão da conta

Em **Configurações → Pagamentos**, um administrador informa a chave dedicada. A aplicação verifica ambiente, carteira e situação cadastral. O painel mostra a conta vinculada, a aprovação e o último teste. A troca de chave exige a mesma carteira. Uma conexão com webhook provisionado ou histórico financeiro requer revisão operacional para desvinculação.

O cliente usa os hosts oficiais fixos, ignora redirecionamentos da API e aplica timeout de 1 a 30 segundos. A chave do ambiente, o token do webhook e os corpos brutos das respostas ficam fora dos registros operacionais. Os campos históricos de `CreatorProfile` e `SiteSettings` não são fontes de credenciais. [Chaves de API do Asaas](https://docs.asaas.com/docs/chaves-de-api)

## Operação no Sandbox

1. Usar `core.settings_asaas_sandbox` com banco, uploads e login próprios. O proxy fornece HTTPS, repassa o protocolo e restringe o navegador à homologação. A rota de eventos fica acessível ao Asaas e usa seu próprio token.
2. Definir `ASAAS_API_ENABLED=True` e `ASAAS_WEBHOOK_ENABLED=True`, informar `ASAAS_CHECKOUT_ORIGIN` com a origem HTTPS e `ASAAS_WEBHOOK_EMAIL` para alertas do webhook. `ASAAS_SANDBOX_PATH_PREFIX` acompanha o prefixo removido pelo proxy quando a homologação tem um caminho próprio no host.
3. Aplicar as migrations e conectar a conta Sandbox no painel até aparecer **Conta aprovada**. Rodar `python manage.py configure_asaas_webhook`. A aplicação gera um token exclusivo, guarda-o criptografado e registra o ID externo. Se a criação tiver resultado incerto, o comando procura o webhook desta instalação antes de tomar outra ação. Uma configuração ambígua exige revisão.
4. Usar `ASAAS_CHECKOUT_MODE=pilot` com `ASAAS_PILOT_COURSE` e `ASAAS_PILOT_EMAIL` para limitar a compra a uma oferta e a um aluno autenticado de teste. `ASAAS_CHECKOUT_METHODS` recebe `PIX`, `CREDIT_CARD` ou ambos. O modo `public` do Sandbox também exige que o webhook já tenha recebido evento autenticado. O modo `off` bloqueia novas compras e permite concluir as compras anteriores enquanto o webhook estiver ativo.
5. Executar o scheduler dedicado ao Sandbox ou chamar `python manage.py process_asaas_events --limit 20`. O comando aceita até 100 eventos e retenta falhas temporárias com atraso progressivo. Eventos em `review` exigem verificação da referência, do pagamento e do código de erro. [Configuração do webhook no Asaas](https://docs.asaas.com/docs/criar-novo-webhook-pela-api)

A migration `sales.0005_gateway_records_webhook_inbox` contém os registros antigos de conferência, a `0006_asaas_connection` adiciona a conexão e a `0007_connected_checkout` adiciona as sessões de compra, os itens, os dados de webhook e a fila. As migrations existentes permanecem no grafo.

## Recebimento e confirmação financeira

O adaptador recebe `POST /webhooks/asaas/`, valida `asaas-access-token` e HTTPS, limita JSON a 128 KiB, persiste apenas campos necessários e responde antes de consultar o pagamento. Um reenvio equivalente recebe HTTP 200 e reutiliza o evento existente. Um evento com o mesmo ID e metadados divergentes recebe 409. Token ausente ou inválido recebe 401 quando o webhook está configurado, e indisponibilidade da recepção retorna 503. [Eventos de checkout no Asaas](https://docs.asaas.com/docs/eventos-para-checkout)

O comprador é encaminhado ao Asaas com os itens e valores da oferta cadastrada. O retorno ao site só exibe o estado. O worker exige um evento da conta vinculada e confere a compra no Asaas antes de registrar o pedido, atribuir o prazo de acesso ou disparar o primeiro acesso. Um estorno integral confirmado encerra apenas o período da compra. Estorno parcial e contestação vão para revisão. Cancelamento ou expiração sem pagamento não geram pedido ou matrícula.

Se o e-mail de primeiro acesso falhar, o pedido e o período continuam válidos. A falha fica no histórico de e-mails do aluno. Em **Alunos → Acesso**, a equipe pode usar **Enviar primeiro acesso por e-mail** ou **Gerar novo código de acesso**. O reenvio automático do e-mail fica pendente antes do piloto financeiro em produção.

Os comandos `reconcile_asaas_charges` continuam disponíveis para conferir registros antigos de `GatewayCharge`. Sua conferência técnica não aprova pedidos. Seu resultado é independente das sessões do checkout hospedado.

## Homologação de 10/12/2026

- A implantação privada em `/asaas-conexao-v2/` retornou HTTP 200 em `/healthz/`. A homologação anterior também respondeu 200. As duas usam bancos separados.
- A conta Sandbox foi conectada pela aba Pagamentos e retornou **Conta aprovada**. Duas execuções do provisionamento retornaram o mesmo webhook `a5743ab6-de3a-4fa9-bbfc-ed79c145e7b5`.
- O checkout `ad6435f6-e0a2-480d-8ac0-fba48db22967` foi criado por R$ 9,00 com Pix e cartão. O envio repetido reutilizou a mesma sessão. O evento `CHECKOUT_CREATED` foi recebido em HTTPS, autenticado e processado. O pedido continuou pendente.
- O checkout `37b0952c-9b87-4b11-a80e-c088df5d4a02` foi cancelado pela API oficial do Sandbox. O `CHECKOUT_CANCELED` recebido pelo CETREMER encerrou a sessão sem criar pedido.
- Um replay identificado, com dados fictícios e consultas à API real do Sandbox, confirmou o cartão histórico `pay_0_i1bku8jc2u0n7w` e o estorno Pix histórico `pay_0_wmi4488lzc3n00`. O resultado local foi um pedido de cartão pago, um único registro de primeiro acesso e o encerramento apenas do período vinculado ao Pix. Reenvios foram deduplicados. O SMTP desse ambiente estava desativado.
- A nova tentativa no checkout hospedado encontrou a mensagem do Asaas “Tente novamente e verifique o recaptcha”. Nesta rodada ficaram pendentes a renderização do QR e do Pix copia e cola, aprovação e recusa de um cartão novo, e a conclusão de uma nova compra no navegador. Os testes automatizados e o replay não substituem essa etapa. [Cartões e procedimentos de teste do Asaas](https://docs.asaas.com/docs/faq-sandbox)

## Publicação

A versão de conexão pode chegar a produção com o checkout desligado. Depois de o titular conectar e testar a conta de produção, cabe à FIZGO preparar webhook, piloto e liberação financeira em uma entrega própria. A rodada de Sandbox não habilita pagamentos nem altera a conta de produção.

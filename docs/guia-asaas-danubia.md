# CETREMER — Como conectar a conta Asaas do doutor

**Guia para a Danubia.** O doutor já tem conta Asaas. Você pode acompanhá-lo pelo telefone ou por chamada de vídeo. Ele acessa a própria conta, confirma a operação no Asaas e cola a chave diretamente no painel do CETREMER.

**Agora, confira o acesso e a aprovação da conta.** Faça a geração e a conexão na mesma sessão, quando a FIZGO confirmar que a tela **Configurações → Pagamentos** está disponível em produção e liberar o acesso ao administrador do CETREMER.

## 1. O que conferir agora com o doutor

1. Peça que ele entre no Asaas pelo navegador com um usuário **administrador** da conta que vai receber as vendas dos cursos. Confirme com ele o nome da pessoa ou empresa titular. O Asaas gera a chave na versão web. [Asaas](https://www.asaas.com/) · [Requisitos do Asaas](https://central.ajuda.asaas.com/hc/pt-br/articles/58752320789019)
2. Se houver aviso de cadastro pendente, oriente o doutor a abrir **Menu do usuário → Minha conta → Informações → Dados comerciais**. Ele preenche ou corrige os dados que o Asaas solicitar na própria plataforma. Registre se a conta está aprovada ou se há pendência. [Onde conferir os dados comerciais](https://central.ajuda.asaas.com/hc/pt-br/articles/58752320789019)
3. Confira se ele consegue abrir **Menu do usuário → Integrações → Chaves API**. Se o menu estiver ausente, confira se o acesso é de administrador. Se o botão de gerar estiver desabilitado, anote o aviso exibido. [Onde ficam as chaves](https://central.ajuda.asaas.com/hc/pt-br/articles/53344929227803)

## 2. Quando a FIZGO avisar que o painel está pronto

1. Abra com o doutor duas abas no navegador. Uma na conta Asaas de **produção**, que receberá as vendas, e outra no painel do CETREMER, em **Configurações → Pagamentos**. [Painel do CETREMER](https://painel.emergensimples.gomut.com.br/)
2. No Asaas, entre em **Menu do usuário → Integrações → Chaves API → Gerar chave de API**. Dê à chave um nome identificável, como **CETREMER — Produção**. Se aparecer uma opção de saque via API, deixe-a desmarcada. [Como gerar a chave](https://central.ajuda.asaas.com/hc/pt-br/articles/33618186066331)
3. Pause o compartilhamento de tela ou a gravação antes da confirmação. O doutor confirma com o **Token App** ou **SMS** solicitado pelo Asaas. Ele copia a chave quando ela aparecer. O Asaas mostra o valor completo uma única vez. [Confirmação e exibição da chave](https://docs.asaas.com/docs/chaves-de-api)
4. No CETREMER, clique em **Definir chave** e peça que ele cole o valor no campo **Chave da API**. Confira se o ambiente exibido é **Produção**. Clique em **Salvar pagamentos**. O CETREMER testa a chave antes de gravar. Use **Testar conexão** para verificar novamente. Retome o compartilhamento quando o campo já estiver oculto.
5. Registre a mensagem do painel. O esperado é **conexão confirmada em produção** e **conta aprovada**. Se a conexão falhar ou a aprovação estiver pendente, envie à FIZGO apenas o texto da mensagem e em qual etapa apareceu. O teste de conexão consulta a conta sem fazer uma cobrança.

## 3. Depois da conexão

- Informe à FIZGO o nome do titular confirmado com o doutor e o resultado do teste. Senha, código do aplicativo ou SMS, chave de API, dados bancários e documentos ficam fora de mensagens, chamados e capturas.
- A FIZGO cuida do webhook, que avisa o CETREMER quando o estado de um pagamento muda. A equipe valida a jornada de Pix e cartão e informa quando liberar as vendas. [Como funciona o webhook do Asaas](https://docs.asaas.com/docs/eventos-de-webhooks)

## Mensagem para combinar a sessão

> Doutor, o senhor já pode conferir se a sua conta Asaas está aprovada e se consegue abrir **Menu do usuário → Integrações → Chaves API**. Quando a FIZGO liberar a tela no CETREMER, eu acompanho o senhor na conexão. Na hora, o senhor gera uma chave dedicada e cola direto no painel, com o compartilhamento de tela pausado. Para eu acompanhar, basta me informar o status que aparecer.

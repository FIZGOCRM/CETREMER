# Integração dos botões de inscrição da LP CETREMER

## Execute a integração na LP publicada

Edite e publique a LP em `https://cetremer.com.br/cursos/` neste atendimento. Os dois checkouts abaixo estão abertos e validados em produção. O resultado esperado é que os seis botões da página publicada levem ao checkout correto.

Use a cópia de trabalho `outputs/cursos-preview/index.html` do projeto. A publicação usa o Gerenciador de arquivos da QueenHost/cPanel e o arquivo `/home/cetremer/public_html/public/cursos/index.html`, conforme o retorno da manutenção da LP.

| Botão | Quantidade | Destino |
| --- | ---: | --- |
| Quero me inscrever no ACLS | 3 | `https://emergensimples.gomut.com.br/inscricoes/acls/` |
| Quero me inscrever no PALS | 3 | `https://emergensimples.gomut.com.br/inscricoes/pals/` |

1. Troque os destinos dos três botões de ACLS e dos três de PALS nos cards dos cursos, na seção de turmas e na área final. Abra o checkout na mesma aba. Cada URL abre a escolha de turma do respectivo curso.
2. Mantenha o botão geral **Falar no WhatsApp**, os links da política e a navegação interna. Na resposta de **Como faço a inscrição?**, use “Clique no botão do curso, escolha sua turma e conclua o pagamento no checkout. Você recebe a confirmação da inscrição por e-mail após a aprovação do pagamento.” Na FAQ de pagamento, indique que as opções e os valores finais aparecem no checkout.
3. Abra a prévia em desktop e celular. Teste os seis botões como visitante e confirme curso, escolha de turma e valores até a primeira tela de compra. Encerre o teste antes de emitir uma cobrança.
4. Publique a LP e reabra `https://cetremer.com.br/cursos/`. Confira no site publicado que há três botões para ACLS, três para PALS e que o botão geral de atendimento abre o WhatsApp.
5. Informe o resultado verificado na página publicada. Se faltar acesso ao projeto ou ao cPanel, diga qual acesso está impedindo a publicação.

## Valores e turmas para conferência

As quatro turmas estão disponíveis no checkout de produção. A LP informa Três Lagoas, MS, como local. [LP oficial da CETREMER](https://cetremer.com.br/cursos/)

| Curso | Datas | Cartão em 4x na LP | Preço da inscrição | Pix ou boleto |
| --- | --- | --- | --- | --- |
| ACLS | 5 e 6 de março | 4x de R$ 550,00 | R$ 2.200,00 | R$ 2.150,00 |
| ACLS | 11 e 12 de setembro | 4x de R$ 550,00 | R$ 2.200,00 | R$ 2.150,00 |
| PALS | 10 e 11 de abril | 4x de R$ 612,50 | R$ 2.450,00 | R$ 2.400,00 |
| PALS | 14 e 15 de agosto | 4x de R$ 612,50 | R$ 2.450,00 | R$ 2.400,00 |

O checkout presencial aplica o desconto de R$ 50,00 no Pix e no boleto. A CETREMER absorve a tarifa dessas modalidades e do cartão em até 4x. De 5x a 12x, o valor final inclui as tarifas configuradas. Os totais e as formas de pagamento aparecem no checkout.

Os links da tabela foram abertos em produção como visitante. Conferimos as quatro turmas, Pix, boleto e cartão até a primeira tela de compra. A confirmação do pagamento e a entrega à caixa de entrada foram testadas no piloto privado.

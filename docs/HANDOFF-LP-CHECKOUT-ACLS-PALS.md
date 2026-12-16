# Integração dos botões de inscrição da LP CETREMER

## Prompt para o Codex da LP

Trabalhe no projeto que publica a página `https://cetremer.com.br/cursos/`. Atualize os destinos dos botões de inscrição para que cada curso abra o checkout do Emergensimples correspondente. Use somente as URLs definitivas entregues pela equipe do checkout.

| Botão na LP | URL de produção validada |
| --- | --- |
| Quero me inscrever no ACLS | `https://emergensimples.gomut.com.br/inscricoes/acls/` |
| Quero me inscrever no PALS | `https://emergensimples.gomut.com.br/inscricoes/pals/` |

1. Localize os seis botões de inscrição já mapeados no projeto. São três links `Quero me inscrever no ACLS` e três `Quero me inscrever no PALS`. Na página publicada, todos apontam para o WhatsApp com um texto sobre o respectivo curso.
2. Troque o destino de cada botão pelo link da linha correspondente. Se vários botões reutilizam os mesmos dados ou componente, altere a fonte compartilhada. Use navegação normal na mesma aba para o checkout. Cada link geral abre o curso correspondente e permite escolher a turma no checkout. Se a equipe também entregar URLs específicas para botões de turma, use cada uma apenas no botão da data correspondente.
3. Mantenha o botão de atendimento `Falar no WhatsApp` e a navegação interna. Atualize a resposta de `Como faço a inscrição?` para explicar que o aluno escolhe a turma e conclui o pagamento no checkout. Preço final, formas de pagamento e confirmação da inscrição são responsabilidade do checkout. Se houver diferença entre as condições anunciadas na LP e as exibidas no checkout, reporte os trechos antes de publicá-los.
4. Abra a prévia da LP em desktop e celular. Clique em cada variante dos dois botões. Confirme que aparece o curso correto, que a turma fica selecionada nos links específicos e que o checkout abre até a primeira tela de compra. Encerre o teste nessa tela. Revise também se os parâmetros fornecidos nas URLs foram preservados.
5. Depois de conferir a prévia, publique pelo fluxo habitual do projeto. Os dois checkouts da tabela estão ativos em produção.
6. Após publicar, abra a LP oficial, repita a conferência dos destinos e devolva o endereço publicado, os botões atualizados e qualquer pendência encontrada.

## Passo a passo para quem mantém a LP

1. Cole o prompt acima no Codex que tem acesso ao projeto da LP.
2. Na prévia, confirme os dois destinos e confira se as condições de pagamento anunciadas batem com as exibidas no checkout.
3. Publique pelo fluxo habitual e confira os seis botões em `https://cetremer.com.br/cursos/`.

## Entrega da equipe do checkout

A equipe do Emergensimples cadastra as datas, locais e preços em **Divulgação → Turmas presenciais**. O painel mostra o link geral de cada curso e o link da turma selecionada.

### Cadastro das turmas de 2027

As quatro turmas estão disponíveis no checkout de produção. A LP informa Três Lagoas, MS, como local. [LP oficial da CETREMER](https://cetremer.com.br/cursos/)

| Curso | Datas | Cartão em 4x na LP | Preço da inscrição | Pix ou boleto |
| --- | --- | --- | --- | --- |
| ACLS | 5 e 6 de março | 4x de R$ 550,00 | R$ 2.200,00 | R$ 2.150,00 |
| ACLS | 11 e 12 de setembro | 4x de R$ 550,00 | R$ 2.200,00 | R$ 2.150,00 |
| PALS | 10 e 11 de abril | 4x de R$ 612,50 | R$ 2.450,00 | R$ 2.400,00 |
| PALS | 14 e 15 de agosto | 4x de R$ 612,50 | R$ 2.450,00 | R$ 2.400,00 |

O checkout presencial aplica o desconto de R$ 50,00 no Pix e no boleto. A CETREMER absorve a tarifa dessas modalidades e do cartão em até 4x. De 5x a 12x, o valor final inclui as tarifas configuradas. Os totais e as formas de pagamento aparecem no checkout.

Os links da tabela foram abertos em produção como visitante. Conferimos as quatro turmas, Pix, boleto e cartão até a primeira tela de compra. A confirmação do pagamento e a entrega à caixa de entrada foram testadas no piloto privado.

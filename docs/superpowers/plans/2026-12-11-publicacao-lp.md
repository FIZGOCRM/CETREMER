# Roteamento provisório HTTPS da LP

A aplicação reconhece um terceiro host quando o release tem um `landing.env`.
O Tailscale Funnel termina HTTPS. Um proxy dedicado no loopback aceita apenas o host e as rotas públicas da LP antes de encaminhar ao web GoMut.
O editor continua no host do produtor. A LP usa o mesmo Django e SQLite.

- [ ] Validar o Compose antigo e o novo sem imprimir os arquivos privados.
- [ ] Buildar a imagem pelo SHA e ensaiar o grafo e as migrations numa cópia isolada da produção.
- [ ] Verificar HTTPS com conteúdo fictício e validar que o host da LP só responde às rotas públicas.
- [ ] Versionar pela main e preparar a tag e a imagem do SHA final.
- [ ] Anunciar a janela antes de parar os escritores. Com os escritores parados, gerar backup, aplicar somente o plano aprovado e recriar os serviços GoMut.
- [ ] Validar a página e os portais. Preservar imagem e release anterior para rollback.

Vendas públicas ficam fechadas. O piloto do comprador novo terá validação separada.

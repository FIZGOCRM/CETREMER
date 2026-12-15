(() => {
  const text = (key, label, max, options = {}) => ({key, label, max, ...options});
  const long = (key, label, max, options = {}) => text(key, label, max, {type: 'textarea', ...options});
  const check = (key, label, defaultValue = false) => ({key, label, type: 'checkbox', defaultValue});
  const choice = (key, label, choices) => ({key, label, type: 'select', choices});
  const group = (key, label, fields, options = {}) => ({key, label, type: 'group', fields, ...options});
  const list = (key, label, itemLabel, fields, options = {}) => ({key, label, itemLabel, type: 'list', fields, ...options});
  const media = (key, label, type = 'image', options = {}) => ({key, label, type: 'media', kind: type, ...options});
  const link = (label = 'Botão', key = 'cta') => group(key, label, [
    text('label', 'Rótulo', 30),
    text('href', 'Destino', 400, {help: 'Use uma âncora como #turmas ou um endereço HTTPS.'}),
  ]);
  const urlList = (key, label, includeKicker = false) => list(key, label, 'link', [
    ...(includeKicker ? [text('kicker', 'Chamada acima do link', 60)] : []),
    text('label', 'Rótulo', 60),
    choice('kind', 'Tipo de destino', [['', 'Endereço ou âncora'], ['login', 'Área do aluno']]),
    text('href', 'Destino', 400, {help: 'Para a área do aluno, o endereço é preenchido pelo portal.'}),
  ], {limit: 6});
  const heading = [text('eyebrow', 'Rótulo acima do título', 80), text('title', 'Título', 80), long('lead', 'Texto de abertura', 240)];
  const visible = check('visible', 'Visível na página', true);
  const course = {key: 'course_id', label: 'Curso publicado no catálogo', type: 'course'};
  const courseCards = (label, itemLabel, descriptionHelp) => [
    ...heading, long('empty_text', 'Mensagem na prévia sem cursos', 160),
    list('entries', label, itemLabel, [
      course, long('text', 'Descrição do cartão', 200, {help: descriptionHelp}), media('cover', 'Capa'),
      text('anchor', 'Âncora do cartão', 80), text('cta_label', 'Rótulo do botão de compra', 40), visible,
    ]),
  ];
  const material = {key: 'material_id', label: 'Material publicado no curso', type: 'material'};
  const classes = list('turmas', 'Turmas desta família', 'turma', [
    text('code', 'Código da turma', 80, {help: 'Use letras minúsculas, números e hífens. Exemplo: acls-2027-09.'}),
    {key: 'start', label: 'Primeiro dia', type: 'date'},
    {key: 'end', label: 'Último dia', type: 'date'},
    check('date_confirmed', 'Data confirmada'),
    text('where_label', 'Horário e endereço', 200),
    text('city', 'Cidade e estado', 80),
    course,
    choice('manual_status', 'Inscrições', [['auto', 'Automático'], ['soon', 'Em breve'], ['closed', 'Encerradas']]),
    text('cta_label', 'Rótulo do botão de inscrição', 40),
    long('whatsapp_message', 'Mensagem de WhatsApp', 200, {help: 'Use {turma} para inserir o nome da turma.'}),
    list('notes', 'Notas da turma', 'nota', null, {item: long(null, 'Nota', 200), limit: 6}),
    visible,
  ], {id: 'lista-turmas'});

  const sections = {
    hero: [
      text('pill', 'Selo', 60),
      long('title', 'Título com destaque', 80, {help: 'Use *asteriscos* para destacar palavras. As quebras de linha são preservadas.'}),
      long('subtitle', 'Subtítulo', 220),
      media('background', 'Foto de fundo'),
      list('cards', 'Cartões de público', 'cartão', [
        text('name', 'Nome', 12), text('meta', 'Público e carga horária', 30), long('text', 'Descrição', 260), link(), visible,
      ], {limit: 3}),
      long('footnote', 'Nota abaixo dos cartões', 140),
    ],
    chooser: [text('title', 'Título', 80)],
    family: [
      text('eyebrow', 'Rótulo acima do título', 80), text('title', 'Título', 80), text('meta', 'Carga, formato e material', 100),
      long('intro', 'Apresentação do curso', 350), media('photo', 'Foto do curso'),
      choice('tone', 'Fundo', [['white', 'Branco'], ['ground', 'Cinza claro']]),
      text('practice_title', 'Título da prática', 80),
      list('practice', 'O que o aluno vai praticar', 'tópico', null, {item: long(null, 'Tópico', 220), limit: 8}),
      text('other_label', 'Título dos temas complementares', 80), long('other_text', 'Temas complementares', 220),
      text('assessment_title', 'Título da avaliação', 80), long('assessment', 'Como funciona a avaliação', 400),
      group('chooser', 'Cartão de escolha do curso', [text('name', 'Nome', 12), text('hours_label', 'Carga horária', 30), text('title', 'Título', 80), long('text', 'Descrição', 260)]),
      text('family_name', 'Nome da família', 20), text('family_meta', 'Público e carga horária', 60), text('aside_label', 'Título do quadro de turmas', 80),
      long('no_turmas_text', 'Mensagem quando não houver turmas', 160),
      list('perks', 'O que está incluso', 'benefício', null, {item: text(null, 'Benefício', 120), limit: 8}),
      classes,
    ],
    learn: [
      text('title', 'Título', 80), long('subtitle', 'Subtítulo', 220),
      list('photos', 'Fotos das etapas', 'foto', null, {item: media(null, 'Foto'), limit: 6}),
      list('steps', 'Etapas do curso', 'etapa', [text('title', 'Título', 80), long('text', 'Descrição', 360), visible], {limit: 6}),
    ],
    certification: [
      text('eyebrow', 'Rótulo acima do título', 80), text('title', 'Título', 80),
      list('entries', 'Informações da certificação', 'informação', [text('title', 'Título', 90), long('text', 'Descrição', 240), visible], {limit: 8}),
      long('requirement', 'Requisitos para o cartão', 240), text('center_label', 'Rótulo do centro de treinamento', 80, {locked: true}), long('caption', 'Legenda do cartão', 240),
    ],
    instructors: [
      text('title', 'Título', 80), long('lead', 'Apresentação da equipe', 450), long('note', 'Nota sobre os instrutores', 160),
      list('people', 'Equipe', 'instrutor', [text('name', 'Nome', 60), long('role', 'Função e formação', 160), text('registry', 'Registros (CRM e RQE)', 80), media('photo', 'Foto'), visible], {limit: 16}),
    ],
    testimonials: [
      ...heading.slice(0, 2),
      list('entries', 'Depoimentos', 'depoimento', [
        long('quote', 'Frase', 120), text('who', 'Autor e curso', 80),
        media('video', 'Vídeo MP4', 'video'), media('poster', 'Capa do vídeo'), media('captions', 'Legendas em WebVTT', 'captions'), visible,
      ], {limit: 6}),
    ],
    gallery: [
      ...heading,
      group('featured', 'Foto de destaque', [media('image', 'Foto'), text('caption', 'Legenda', 160)]),
      list('entries', 'Fotos da galeria', 'foto', [media('image', 'Foto'), text('caption', 'Legenda', 160), visible], {limit: 12}),
    ],
    principais: courseCards('Cursos principais selecionados', 'curso principal', 'Se estiver em branco, o cartão usa a descrição do catálogo.'),
    extras: courseCards('Cursos extras selecionados', 'curso extra'),
    ebooks: [
      ...heading, long('note', 'Nota', 160), long('empty_text', 'Mensagem na prévia sem e-books', 160),
      list('entries', 'E-books selecionados', 'e-book', [
        course, material, text('title', 'Título', 80), long('text', 'Descrição', 240), media('cover', 'Capa'),
        text('badge', 'Selo', 60), link('Link do cartão', 'link'), visible,
      ]),
    ],
    turmas: [text('title', 'Título', 80), long('lead', 'Texto de abertura', 200), long('pay_note', 'Nota sobre pagamento', 200)],
    faq: [
      text('title', 'Título', 80),
      list('entries', 'Perguntas frequentes', 'pergunta', [text('question', 'Pergunta', 120), long('answer', 'Resposta', 900), check('open', 'Aberta por padrão'), visible], {limit: 15}),
      list('actions', 'Botões após as perguntas', 'botão', [
        text('label', 'Rótulo', 30), choice('kind', 'Tipo de destino', [['', 'Endereço ou âncora'], ['contact', 'WhatsApp confirmado']]), text('href', 'Destino', 400), visible,
      ], {limit: 3}),
    ],
    page: [text('seo_title', 'Título SEO', 60), long('seo_description', 'Descrição SEO', 160), text('share_title', 'Título de compartilhamento', 70), long('share_description', 'Descrição de compartilhamento', 200), media('share_image', 'Imagem de compartilhamento'), media('favicon', 'Favicon em PNG')],
    brand: [media('logo', 'Logo principal'), media('partner_logo_dark', 'Logo grafite do parceiro', 'image', {locked: true}), media('partner_logo_light', 'Logo branco do parceiro', 'image', {locked: true})],
    nav: [urlList('entries', 'Links do menu'), group('login', 'Entrada no portal', [text('label', 'Rótulo do link Entrar', 20)]), link('Botão do cabeçalho')],
    contact: [text('whatsapp_url', 'URL do WhatsApp', 400), check('confirmed', 'Contato confirmado'), long('message', 'Mensagem padrão', 200, {help: 'Use {turma} para inserir o nome da turma.'}), {key: 'email', label: 'E-mail de contato', type: 'email'}],
    footer: [
      text('wordmark', 'Marca em texto', 30), urlList('links', 'Links do rodapé', true),
      list('legal', 'Textos institucionais', 'texto institucional', null, {
        item: long(null, 'Texto', 900), locked: true, limit: 2,
        labels: ['Frase de alinhamento ao centro de treinamento', 'Aviso da American Heart Association'],
      }),
      {...check('provisional', 'Textos institucionais provisórios'), locked: true},
      urlList('policy_links', 'Links de política'),
    ],
  };

  window.landingEditorFields = sections;
})();

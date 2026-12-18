"""Menu do produtor e localização da tela a partir da rota resolvida."""
from django.urls import reverse

GROUPS = (
    ("", (("dashboard", "Início", "home"),)),
    ("Conteúdo", (("courses", "Cursos", "book"), ("live", "Ao vivo", "radio"), ("certificates", "Certificados", "award"))),
    ("Alunos", (("students", "Alunos", "users"), ("expirations", "Vencimentos", "calendar"))),
    ("Divulgação", (("mentorship_report", "Métricas de jornada", "chart"), ("landing", "Landing page", "layers"), ("in_person_classes", "Turmas presenciais", "calendar"))),
    ("Atendimento", (("community", "Comunidade", "message"), ("tickets", "Chamados", "help"))),
    ("Negócio", (("commercial_dashboard", "Financeiro", "chart"), ("reports", "Relatórios", "chart"), ("settings", "Configurações", "settings"))),
)
CHILDREN = {
    "course_new": ("courses", "Criar curso"), "course_edit": ("courses", "Detalhes"),
    "course_overview": ("courses", "Visão geral"), "course_lessons": ("courses", "Conteúdo"),
    "course_sale": ("courses", "Venda avulsa"),
    "lesson_new": ("courses", "Nova aula"), "lesson_edit": ("courses", "Editar aula"),
    "lesson_quiz": ("courses", "Quiz"), "final_quiz": ("courses", "Avaliação final"),
    "material_cover": ("courses", "Capa do e-book"),
    "course_materials": ("courses", "Materiais"), "home_features": ("courses", "Página inicial"),
    "weekly_selection": ("courses", "Top 10 da semana"), "students_import": ("students", "Importar alunos"),
    "plan_manage": ("students", "Plano de acesso"), "support_settings": ("settings", "Central de ajuda"),
    "lesson_metrics": ("reports", "Por aula"),
    "sales_funnel": ("reports", "Funil de vendas"),
    "sales_funnel_orders": ("reports", "Pedidos do funil"),
    "landing_edit": ("landing", "Seções"), "landing_media": ("landing", "Mídias"),
    "landing_preview": ("landing", "Prévia"), "landing_publish": ("landing", "Publicação"),
    "landing_restore": ("landing", "Restaurar versão"),
    "in_person_new": ("in_person_classes", "Nova turma"),
    "in_person_edit": ("in_person_classes", "Editar turma"),
}

LANDING_EDIT_LOCATIONS = {
    "turmas": "Turmas", "principais": "Catálogo", "extras": "Catálogo", "ebooks": "Catálogo",
    "page": "Configurações", "brand": "Configurações", "nav": "Configurações",
    "contact": "Configurações", "footer": "Configurações",
}


def panel_navigation(request, counts):
    name = request.resolver_match.url_name
    section, title = CHILDREN.get(name, (name, "Ver como aluno" if name == "preview_choose" else "Painel"))
    if name == "live" and request.GET.get("curso"):
        section, title = "courses", "Ao vivo"
    if name == "landing_edit":
        key = request.resolver_match.kwargs.get("key")
        title = LANDING_EDIT_LOCATIONS.get(key, title)
        if key and key.startswith("family:") and request.GET.get("grupo") == "turmas":
            title = "Turmas"
    groups = []
    parent = None
    for group, links in GROUPS:
        rows = []
        for route, label, icon in links:
            if route == "in_person_classes" and request.user.role != "ADMIN":
                continue
            row = {"url": reverse("painel:" + route), "label": label, "icon": icon,
                   "active": route == section, "count": counts.get("expiring" if route == "expirations" else route, 0)}
            rows.append(row)
            if route == section:
                if name == section:
                    title = label
                else:
                    parent = row
        groups.append((group, rows))
    return {"panel_nav": groups, "panel_location": title, "panel_parent": parent}

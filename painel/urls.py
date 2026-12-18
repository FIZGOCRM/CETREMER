from django.urls import path
from django.views.generic import RedirectView
from . import views
from .views import plans
from .views import quizzes
from .views import materials
from .views import preview
from .views import reports
from .views.commercial import commercial_dashboard
from .views.sales_reporting import mentorship_report, sales_report
from .views import weekly
from .views import home_features
from .views import certificates
from .views import lessons
from .views.course_management import course_overview_view
from .views import live
from .views import support
from .views import landing, course_sale, in_person

app_name = 'painel'
urlpatterns = [
    path('turmas-presenciais/', in_person.in_person_classes, name='in_person_classes'),
    path('turmas-presenciais/nova/', in_person.in_person_classes, name='in_person_new'),
    path('turmas-presenciais/<int:class_id>/', in_person.in_person_classes, name='in_person_edit'),
    path('landing/', landing.index, name='landing'),
    path('landing/secoes/<str:key>/', landing.edit_section, name='landing_edit'),
    path('landing/previa/', landing.preview, name='landing_preview'),
    path('landing/publicar/', landing.publish, name='landing_publish'),
    path('landing/restaurar/<int:pk>/', landing.restore, name='landing_restore'),
    path('landing/midias/', landing.media, name='landing_media'),
    path('landing/midias/<int:pk>/arquivo/<str:variant>/', landing.draft_file, name='landing_draft_file'),
    path('visualizar/',preview.preview_choose,name='preview_choose'),
    path('visualizar/encerrar/',preview.preview_end,name='preview_end'),
    path('visualizar/<int:student_id>/',preview.preview_start,name='preview_start'),
    path('relatorios/',reports.reports,name='reports'),
    path('vendas/', commercial_dashboard, name='commercial_dashboard'),
    path('relatorios/aulas/', reports.lesson_report, name='lesson_metrics'),
    path('metricas/jornada/', mentorship_report, name='mentorship_report'),
    path('relatorios/plantao-sem-gpt/', RedirectView.as_view(pattern_name='painel:mentorship_report', query_string=True)),
    path('relatorios/funil-de-vendas/', sales_report, name='sales_funnel'),
    path('relatorios/funil-de-vendas/pedidos/', sales_report, {'tab': 'orders'}, name='sales_funnel_orders'),
    path('cursos/<int:course_id>/top-10/', weekly.weekly_selection, name='weekly_selection'),
    path('cursos/<int:course_id>/inicio/', home_features.features, name='home_features'),
    path('relatorios/exportar/',reports.export_reports,name='reports_export'),
    path('certificados/',certificates.certificates,name='certificates'),
    path('aulas/<int:lesson_id>/editar/',lessons.lesson_edit,name='lesson_edit'),
    path('cursos/<int:course_id>/aulas/nova/', lessons.lesson_edit, name='lesson_new'),
    path('cursos/<int:course_id>/visao-geral/',course_overview_view,name='course_overview'),
    path('ao-vivo/',live.live,name='live'),
    path('chamados/',support.tickets,name='tickets'),
    path('ajuda/<slug:kind>/',support.support_settings,name='support_settings'),
    path('cursos/<int:course_id>/materiais/', materials.course_materials, name='course_materials'),
    path('cursos/<int:course_id>/materiais/<slug:kind>/<int:material_id>/capa/', materials.material_cover, name='material_cover'),
    path('cursos/<int:course_id>/avaliacao/', quizzes.final_quiz, name='final_quiz'),
    path('aulas/<int:lesson_id>/quiz/', quizzes.lesson_quiz, name='lesson_quiz'),
    path('planos/<int:enrollment_id>/', plans.plan_manage, name='plan_manage'),
    path('vencimentos/', plans.expirations, name='expirations'),
    path('', views.dashboard, name='dashboard'),
    path('cursos/', views.courses, name='courses'),
    path('cursos/novo/', views.course_edit, name='course_new'),
    path('cursos/<int:course_id>/venda/', course_sale.course_sale, name='course_sale'),
    path('cursos/<int:course_id>/', views.course_edit, name='course_edit'),
    path('cursos/<int:course_id>/aulas/', views.course_lessons, name='course_lessons'),
    path('cursos/<int:course_id>/aulas/ordem/', views.course_reorder, name='course_reorder'),
    path('alunos/', views.students, name='students'),
    path('alunos/exportar/', views.students_export, name='students_export'),
    path('alunos/importar/', views.students_import, name='students_import'),
    path('pedidos/', views.orders, name='orders'),
    path('pedidos/exportar/', views.orders_export, name='orders_export'),
    path('comunidade/', views.community, name='community'),
    path('configuracoes/', views.settings, name='settings'),
]

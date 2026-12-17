from django.core.paginator import Paginator
from django.http import QueryDict
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from core.decorators import painel_required
from painel.commercial import (
    PAID,
    CommercialFilters,
    commercial_order_listing,
    commercial_order_rows,
    enrollment_rows,
    filtered_enrollments,
    filtered_orders,
    product_totals,
    sales_history,
    sales_summary,
)

from .common import page


@never_cache
@painel_required
@require_safe
def commercial_dashboard(request):
    registrations = request.GET.get("aba") == "inscricoes"
    data = request.GET.copy()
    data.setdefault("periodo", "30")
    form = CommercialFilters(data, registrations=registrations)
    tabs = QueryDict(mutable=True)
    context = {"form": form, "registrations": registrations, "tab_query": tabs}
    if form.is_valid():
        filters = form.cleaned_data
        for key in ("periodo", "origem", "curso", "turma", "busca"):
            if data.get(key):
                tabs[key] = data[key]
        query = tabs.copy()
        source = filtered_orders(filters)
        if registrations:
            query["aba"] = "inscricoes"
            participants = source.filter(in_person_class__isnull=False, status=PAID)
            participants = Paginator(commercial_order_listing(participants), 20).get_page(request.GET.get("pagina_turmas"))
            enrollments = Paginator(filtered_enrollments(filters), 20).get_page(request.GET.get("pagina_matriculas"))
            context.update(
                in_person_registrations=participants,
                participant_rows=commercial_order_rows(participants),
                online_enrollments=enrollments,
                enrollment_rows=enrollment_rows(enrollments),
            )
            if "pagina_turmas" in data:
                query["pagina_turmas"] = participants.number
            if "pagina_matriculas" in data:
                query["pagina_matriculas"] = enrollments.number
        else:
            for key in ("situacao", "meio"):
                if filters[key]:
                    query[key] = filters[key]
            orders = Paginator(commercial_order_listing(source), 20).get_page(request.GET.get("pagina"))
            context.update(
                orders=orders, order_rows=commercial_order_rows(orders),
                overview=sales_summary(source, days=filters["periodo"]),
                product_totals=product_totals(source, days=filters["periodo"]),
                history=sales_history(source, days=filters["periodo"]),
                limited_period=bool(filters["periodo"]),
            )
        context["page_query"] = query
    response = page(request, "commercial_dashboard", **context)
    response["Referrer-Policy"] = "same-origin"
    return response

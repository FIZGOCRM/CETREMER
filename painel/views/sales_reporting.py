from django.core.paginator import Paginator
from django.http import QueryDict
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from core.decorators import painel_required
from painel.mentorship_reporting import mentorship_metrics
from painel.sales_reporting import SalesReportFilters, filtered_sales_orders, order_rows, sales_funnel

from .common import page


@never_cache
@painel_required
@require_safe
def sales_report(request, tab="funnel"):
    data = request.GET.copy()
    data.setdefault("periodo", "30")
    show_orders = tab == "orders"
    form = SalesReportFilters(data, show_status=show_orders)
    context = {"form": form, "show_orders": show_orders}
    if form.is_valid():
        filters = form.cleaned_data
        tab_query = QueryDict(mutable=True)
        for key in ("periodo", "curso", "turma", "origem", "campanha"):
            if data.get(key):
                tab_query[key] = data[key]
        context["tab_query"] = tab_query
        if show_orders:
            orders = Paginator(filtered_sales_orders(filters), 25).get_page(request.GET.get("pagina"))
            page_query = tab_query.copy()
            if filters["situacao"]:
                page_query["situacao"] = filters["situacao"]
            context.update(orders=orders, order_rows=order_rows(orders), page_query=page_query)
        else:
            context["funnel"] = sales_funnel(filters)
    return page(request, "sales_funnel", **context)


@never_cache
@painel_required
@require_safe
def mentorship_report(request):
    periods = {"1": "Hoje", "7": "Últimos 7 dias", "30": "Últimos 30 dias", "90": "Últimos 90 dias"}
    period = request.GET.get("periodo", "1")
    if period not in periods:
        period = "1"
    landings = {"plantao": "Plantão Sem GPT", "acls": "ACLS", "pals": "PALS"}
    landing = request.GET.get("lp", "plantao")
    if landing not in landings:
        landing = "plantao"
    return page(request, "mentorship_report", periods=periods, period=period, landings=landings,
                landing=landing, **mentorship_metrics(int(period), landing))

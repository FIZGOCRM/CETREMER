from datetime import datetime, time, timedelta
from decimal import Decimal

from django import forms
from django.conf import settings
from django.db.models import Count, F, Q, Sum, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from sales.hosted_checkout import PAYMENT_LABELS
from sales.models import HostedCheckout, InPersonClass, SalesFunnelEvent, SalesJourney


PROGRAMS = ((InPersonClass.Program.ACLS, "ACLS"), (InPersonClass.Program.PALS, "PALS"))
PROGRAM_CODES = tuple(code for code, _ in PROGRAMS)
PERIODS = ((7, "Últimos 7 dias"), (30, "Últimos 30 dias"), (90, "Últimos 90 dias"))
STAGES = (
    ("lp_view", "Visitas à página dos cursos"),
    ("enroll_click", "Cliques em inscrição"),
    ("checkout_view", "Aberturas do checkout"),
    ("class_selected", "Seleções de turma"),
    ("payment_selected", "Seleções de pagamento"),
    ("order", "Pedidos registrados"),
    ("gateway_open", "Cliques para abrir o Asaas"),
    ("sale", "Compras confirmadas"),
)
STATUS_LEVELS = {
    HostedCheckout.Status.PAID: "ok",
    HostedCheckout.Status.PENDING: "warn",
    HostedCheckout.Status.FAILED: "danger",
    HostedCheckout.Status.REFUNDED: "info",
}
OVERDUE_STATUS = "OVERDUE"
ORDER_STATUS_CHOICES = (*HostedCheckout.Status.choices, (OVERDUE_STATUS, "Vencido"))
CLICK_POSITIONS = (("curso", "Card do curso"), ("turmas", "Seção de turmas"), ("final", "Fim da página"))
CLICK_POSITION_CODES = tuple(code for code, _ in CLICK_POSITIONS)


class SalesReportFilters(forms.Form):
    periodo = forms.TypedChoiceField(
        label="Período", choices=PERIODS, coerce=int, widget=forms.Select(attrs={"class": "gp-select"}),
    )
    curso = forms.ChoiceField(
        label="Curso", choices=(("", "Todos os cursos"), *PROGRAMS),
        required=False, widget=forms.Select(attrs={"class": "gp-select"}),
    )
    turma = forms.ModelChoiceField(
        label="Turma", queryset=InPersonClass.objects.none(), empty_label="Todas as turmas",
        required=False, widget=forms.Select(attrs={"class": "gp-select"}),
    )
    origem = forms.CharField(
        label="Origem", max_length=100, required=False,
        widget=forms.TextInput(attrs={"class": "gp-input", "placeholder": "Ex. Instagram"}),
    )
    campanha = forms.CharField(
        label="Campanha", max_length=100, required=False,
        widget=forms.TextInput(attrs={"class": "gp-input", "placeholder": "Ex. turma-marco"}),
    )
    situacao = forms.ChoiceField(
        label="Situação", choices=(("", "Todas as situações"), *ORDER_STATUS_CHOICES),
        required=False, widget=forms.Select(attrs={"class": "gp-select"}),
    )

    def __init__(self, *args, show_status=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["turma"].queryset = InPersonClass.objects.filter(program__in=PROGRAM_CODES)
        if not show_status:
            del self.fields["situacao"]

    def clean(self):
        data = super().clean()
        course, selected_class = data.get("curso"), data.get("turma")
        if selected_class and course and selected_class.program != course:
            self.add_error("turma", "Escolha uma turma do curso selecionado.")
        return data


def _period_start(days):
    first_day = timezone.localdate() - timedelta(days=days - 1)
    return datetime.combine(first_day, time.min, tzinfo=timezone.get_current_timezone())


def _source(field_prefix=""):
    return Coalesce(NullIf(field_prefix + "source", Value("")), NullIf(field_prefix + "referrer", Value("")), Value(""))


def _orders(filters):
    orders = HostedCheckout.objects.filter(
        environment=settings.ASAAS_ENVIRONMENT, in_person_class__program__in=PROGRAM_CODES,
    )
    if filters["curso"]:
        orders = orders.filter(in_person_class__program=filters["curso"])
    if filters["turma"]:
        orders = orders.filter(in_person_class=filters["turma"])
    return orders


def _filter_marketing(queryset, filters, prefix=""):
    if filters["origem"]:
        queryset = queryset.alias(report_source=_source(prefix)).filter(report_source__iexact=filters["origem"])
    if filters["campanha"]:
        queryset = queryset.filter(**{prefix + "campaign__iexact": filters["campanha"]})
    return queryset


def overdue_orders():
    return Q(status=HostedCheckout.Status.PENDING, payment_due_on__lt=timezone.localdate())


def filter_order_status(orders, status):
    if status == OVERDUE_STATUS:
        return orders.filter(overdue_orders())
    if status == HostedCheckout.Status.PENDING:
        return orders.filter(status=status).exclude(overdue_orders())
    return orders.filter(status=status) if status else orders


def _order_totals(orders):
    return orders.aggregate(
        count=Count("pk"),
        paid=Count("pk", filter=Q(status=HostedCheckout.Status.PAID)),
        pending=Count("pk", filter=Q(status=HostedCheckout.Status.PENDING) & ~overdue_orders()),
        refunded=Count("pk", filter=Q(status=HostedCheckout.Status.REFUNDED)),
        paid_amount=Sum("amount", filter=Q(status=HostedCheckout.Status.PAID), default=Decimal("0.00")),
        refunded_amount=Sum("amount", filter=Q(status=HostedCheckout.Status.REFUNDED), default=Decimal("0.00")),
    )


def _payment_rows(orders):
    return [
        {
            "method": ", ".join(PAYMENT_LABELS.get(method, method) for method in row["billing_types"]),
            "count": row["count"],
            "paid": row["paid"],
            "pending": row["pending"],
        }
        for row in orders.values("billing_types").annotate(
            count=Count("pk"),
            paid=Count("pk", filter=Q(status=HostedCheckout.Status.PAID)),
            pending=Count("pk", filter=Q(status=HostedCheckout.Status.PENDING) & ~overdue_orders()),
        ).order_by("-count", "billing_types")
    ]


def filtered_sales_orders(filters):
    orders = _orders(filters).filter(created_at__gte=_period_start(filters["periodo"]))
    orders = _filter_marketing(orders, filters, "funnel_journey__")
    orders = filter_order_status(orders, filters.get("situacao"))
    return orders.select_related("in_person_class", "funnel_journey").order_by("-created_at", "-id")


def order_rows(orders):
    return [
        {
            "order": order,
            "method": ", ".join(PAYMENT_LABELS.get(method, method) for method in order.billing_types),
            "status_level": "warn" if order.payment_overdue else STATUS_LEVELS.get(order.status, "neutral"),
            "status": "Vencido" if order.payment_overdue else order.get_status_display(),
        }
        for order in orders
    ]


def _campaign_rows(events, orders):
    dimensions = ("source", "medium", "campaign")
    rows = {}
    event_counts = (
        events.annotate(
            source=_source("journey__"), medium=F("journey__medium"), campaign=F("journey__campaign"),
        )
        .values(*dimensions)
        .annotate(
            visits=Count("journey", distinct=True, filter=Q(stage="lp_view")),
            checkouts=Count("journey", distinct=True, filter=Q(stage="checkout_view")),
        )
        .order_by()
    )
    paid_counts = (
        orders.filter(status=HostedCheckout.Status.PAID)
        .annotate(
            source=_source("funnel_journey__"), medium=F("funnel_journey__medium"),
            campaign=F("funnel_journey__campaign"),
        )
        .values(*dimensions)
        .annotate(sales=Count("pk"), amount=Sum("amount"))
        .order_by()
    )
    for metrics in (*event_counts, *paid_counts):
        key = tuple(metrics[k] for k in dimensions)
        row = rows.setdefault(key, {"visits": 0, "checkouts": 0, "sales": 0, "amount": Decimal("0.00")})
        row.update(metrics)
    ordered = sorted(rows.values(), key=lambda row: (-row["sales"], -row["checkouts"], -row["visits"], row["source"], row["medium"], row["campaign"]))
    return ordered[:25]


def _click_positions(events):
    counts = {
        (row["program"], row["detail"]): row["count"]
        for row in events.filter(stage="enroll_click", program__in=PROGRAM_CODES, detail__in=CLICK_POSITION_CODES)
        .values("program", "detail")
        .annotate(count=Count("journey", distinct=True))
        .order_by()
    }
    return [
        {"program": program_label, "position": position_label, "count": counts[(program, position)]}
        for program, program_label in PROGRAMS
        for position, position_label in CLICK_POSITIONS
        if (program, position) in counts
    ]


def sales_funnel(filters):
    """Count consented journeys by start date, and historical orders by registration date."""
    orders = _orders(filters)
    started = _period_start(filters["periodo"])
    journeys = _filter_marketing(SalesJourney.objects.filter(started_at__gte=started), filters)
    journeys = journeys.exclude(events__program="psgt")
    by_course = SalesFunnelEvent.objects.all()
    program = filters["curso"] or (filters["turma"].program if filters["turma"] else "")
    if program:
        by_course = by_course.filter(program=program)
        if filters["turma"]:
            by_course = by_course.filter(class_number=filters["turma"].pk)
        journeys = journeys.filter(
            Q(pk__in=by_course.values("journey_id")) | Q(pk__in=orders.values("funnel_journey_id"))
        )
    events = SalesFunnelEvent.objects.filter(journey__in=journeys)
    if program:
        events = events.filter(program__in=("", program))
    if filters["turma"]:
        events = events.filter(class_number__in=(0, filters["turma"].pk))

    tracked_orders = orders.filter(funnel_journey__in=journeys)
    tracked_purchases = tracked_orders.filter(status=HostedCheckout.Status.PAID)
    stages = dict(events.values("stage").annotate(count=Count("journey", distinct=True)).values_list("stage", "count"))
    stages["order"] = tracked_orders.values("funnel_journey_id").distinct().count()
    stages["sale"] = tracked_purchases.values("funnel_journey_id").distinct().count()
    checkouts = stages.get("checkout_view", 0)
    converted = tracked_purchases.filter(
        funnel_journey_id__in=events.filter(stage="checkout_view").values("journey_id")
    ).values("funnel_journey_id").distinct().count()
    historical_orders = _filter_marketing(orders.filter(created_at__gte=started), filters, "funnel_journey__")
    max_count = max(stages.values(), default=0) or 1
    return {
        "stages": stages,
        "steps": [
            {"label": label, "count": stages.get(stage, 0), "width": round(stages.get(stage, 0) / max_count * 100)}
            for stage, label in STAGES
        ],
        "measured": journeys.count(),
        "tracked_sales": tracked_purchases.count(),
        "checkouts_without_sale": checkouts - converted,
        "conversion": round(converted / checkouts * 100, 1) if checkouts else None,
        "orders": _order_totals(historical_orders),
        "payment_methods": _payment_rows(historical_orders),
        "click_positions": _click_positions(events),
        "campaigns": _campaign_rows(events, tracked_orders),
    }

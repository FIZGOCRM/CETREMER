"""Commercial data from verified orders and existing course enrollments."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from django import forms
from django.conf import settings
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.utils import timezone

from courses.access import access_decision
from courses.models import AccessPeriod, Course, Enrollment
from sales.hosted_checkout import PAYMENT_LABELS
from sales.models import HostedCheckout, InPersonClass

from .sales_reporting import (
    ORDER_STATUS_CHOICES, PERIODS, PROGRAMS, PROGRAM_CODES, filter_order_status, order_rows, overdue_orders,
)


PAID = HostedCheckout.Status.PAID
PENDING = HostedCheckout.Status.PENDING
REFUNDED = HostedCheckout.Status.REFUNDED
ACCESS_STATES = {
    "unrestricted": ("Sem prazo", "ok"),
    "active": ("Ativo", "ok"),
    "grace": ("Em carência", "warn"),
    "expired": ("Encerrado", "neutral"),
    "pending": ("Aguardando liberação", "warn"),
}


class CommercialFilters(forms.Form):
    periodo = forms.TypedChoiceField(
        label="Período", coerce=int, choices=(*PERIODS, (0, "Todo o histórico")),
        widget=forms.Select(attrs={"class": "gp-select"}),
    )
    origem = forms.ChoiceField(
        label="Tipo de curso", required=False,
        choices=(("", "Todos"), *PROGRAMS, ("online", "Online · Emergensimples")),
        widget=forms.Select(attrs={"class": "gp-select"}),
    )
    curso = forms.ModelChoiceField(
        label="Curso online", required=False, empty_label="Todos os cursos",
        queryset=Course.objects.none(), widget=forms.Select(attrs={"class": "gp-select"}),
    )
    turma = forms.ModelChoiceField(
        label="Turma presencial", required=False, empty_label="Todas as turmas",
        queryset=InPersonClass.objects.none(), widget=forms.Select(attrs={"class": "gp-select"}),
    )
    situacao = forms.ChoiceField(
        label="Situação", required=False, choices=(("", "Todas"), *ORDER_STATUS_CHOICES),
        widget=forms.Select(attrs={"class": "gp-select"}),
    )
    meio = forms.ChoiceField(
        label="Meio de pagamento", required=False, choices=(("", "Todos"), *PAYMENT_LABELS.items()),
        widget=forms.Select(attrs={"class": "gp-select"}),
    )
    busca = forms.CharField(
        label="Buscar por nome ou e-mail", required=False, max_length=150,
        widget=forms.TextInput(attrs={"class": "gp-input", "type": "search"}),
    )

    def __init__(self, *args, registrations=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["curso"].queryset = Course.objects.order_by("title", "pk")
        self.fields["turma"].queryset = InPersonClass.objects.filter(program__in=PROGRAM_CODES)
        if registrations:
            del self.fields["situacao"]
            del self.fields["meio"]

    def clean(self):
        data = super().clean()
        source, course, turma = (data.get(key) for key in ("origem", "curso", "turma"))
        if turma and (source == "online" or (source and turma.program != source)):
            self.add_error("turma", "Escolha uma turma compatível com o tipo de curso.")
        if course and (turma or source in PROGRAM_CODES):
            self.add_error("curso", "Limpe o filtro de curso online para consultar uma turma presencial.")
        return data


def _since(days):
    day = timezone.localdate() - timedelta(days=days - 1)
    return datetime.combine(day, time.min, tzinfo=timezone.get_current_timezone())


def _commercial_orders():
    return HostedCheckout.objects.filter(
        Q(in_person_class__program__in=PROGRAM_CODES) | Q(course__isnull=False),
        environment=settings.ASAAS_ENVIRONMENT, is_catalog=True,
    )


def _date_range(orders, days):
    if not days:
        return orders
    start = _since(days)
    return orders.filter(Q(confirmed_at__gte=start) | Q(confirmed_at__isnull=True, created_at__gte=start))


def _summary(orders, days):
    confirmed = Q(status=PAID)
    if days:
        confirmed &= Q(confirmed_at__isnull=False)
    return orders.aggregate(
        confirmed_count=Count("pk", filter=confirmed),
        confirmed_amount=Sum("amount", filter=confirmed, default=Decimal("0.00")),
        pending_count=Count("pk", filter=Q(status=PENDING) & ~overdue_orders()),
        overdue_count=Count("pk", filter=overdue_orders()),
        refunded_count=Count("pk", filter=Q(status=REFUNDED)),
        refunded_amount=Sum("amount", filter=Q(status=REFUNDED), default=Decimal("0.00")),
        unknown_confirmation_count=Count("pk", filter=Q(status=PAID, confirmed_at__isnull=True)),
    )


def recent_sales(limit):
    orders = _commercial_orders().filter(status=PAID, confirmed_at__isnull=False)
    return list(orders.select_related("course", "in_person_class").order_by("-confirmed_at", "-pk")[:limit])


def filtered_orders(filters):
    orders = _date_range(_commercial_orders(), filters["periodo"])
    source = filters["origem"]
    if source == "online":
        orders = orders.filter(course__isnull=False)
    elif source:
        orders = orders.filter(in_person_class__program=source)
    if filters["turma"]:
        orders = orders.filter(in_person_class=filters["turma"])
    if filters["curso"]:
        orders = orders.filter(course=filters["curso"])
    orders = filter_order_status(orders, filters.get("situacao"))
    if filters.get("meio"):
        orders = orders.filter(billing_types__0=filters["meio"])
    if filters["busca"]:
        search = filters["busca"]
        orders = orders.filter(Q(name__icontains=search) | Q(email__icontains=search))
    return orders


def sales_summary(orders, days):
    return _summary(orders, days)


def commercial_order_listing(orders):
    return orders.select_related("course", "in_person_class").prefetch_related("items", "mentorship_installments").order_by(
        Coalesce("confirmed_at", "created_at").desc(), "-pk",
    )


def commercial_order_rows(orders):
    rows = order_rows(orders)
    for row in rows:
        order = row["order"]
        row["extra_titles"] = [item.name for item in order.items.all() if item.course_id != order.course_id]
        if order.mentorship_term_months:
            paid = [item.amount for item in order.mentorship_installments.all() if item.confirmed_at]
            row["mentorship_received"] = sum(paid, Decimal("0.00"))
            row["mentorship_paid_count"] = len(paid)
    return rows


def product_totals(orders, days):
    paid = Q(status=PAID)
    if days:
        paid &= Q(confirmed_at__isnull=False)
    groups = orders.values("course_id", "course__title", "in_person_class_id").annotate(
        paid=Count("pk", filter=paid),
        pending=Count("pk", filter=Q(status=PENDING) & ~overdue_orders()),
        total=Sum("amount", filter=paid, default=Decimal("0.00")),
    ).order_by("-total", "-paid", "course__title", "in_person_class_id")
    groups = list(groups)
    classes = InPersonClass.objects.in_bulk(row["in_person_class_id"] for row in groups if row["in_person_class_id"])
    rows = []
    for row in groups:
        turma = classes.get(row["in_person_class_id"])
        rows.append({
            "title": turma.get_program_display() if turma else row["course__title"],
            "detail": turma.registration_label if turma else "",
            "paid": row["paid"],
            "pending": row["pending"],
            "total": row["total"],
        })
    return rows


def sales_history(orders, days):
    today = timezone.localdate()
    daily = bool(days and days <= 30)
    if daily:
        start = _since(days).date()
        periods = [start + timedelta(days=i) for i in range(days)]
        period_expression = TruncDate("confirmed_at")
    else:
        last = today.year * 12 + today.month - 1
        if days:
            start = _since(days).date()
            first = start.year * 12 + start.month - 1
        else:
            first = last - 11
        periods = [date(year, month + 1, 1) for year, month in (divmod(i, 12) for i in range(first, last + 1))]
        period_expression = TruncMonth("confirmed_at")
    since = datetime.combine(periods[0], time.min, tzinfo=timezone.get_current_timezone())
    results = orders.filter(status=PAID, confirmed_at__gte=since).annotate(period=period_expression).values(
        "period",
    ).annotate(amount=Sum("amount"), sales=Count("pk")).order_by()
    buckets = {row["period"] if daily else row["period"].date(): row for row in results}
    rows = [{"period": period, **{key: buckets.get(period, {}).get(key, 0) for key in ("amount", "sales")}}
            for period in periods]
    maximum = max(row["amount"] for row in rows)
    for i, row in enumerate(rows):
        row["height"] = max(2, round(100 * row["amount"] / maximum)) if row["amount"] else 0
        row["show_tick"] = not daily or i == len(rows) - 1 or (i % 7 == 0 and i < len(rows) - 3)
    return {"rows": rows, "daily": daily, "has_sales": bool(buckets), "all_time": not days}


def filtered_enrollments(filters):
    enrollments = Enrollment.objects.select_related("student__user", "course").prefetch_related("access_periods")
    if filters["origem"] in PROGRAM_CODES or filters["turma"]:
        return enrollments.none()
    if filters["periodo"]:
        enrollments = enrollments.filter(enrolled_at__gte=_since(filters["periodo"]))
    if filters["curso"]:
        enrollments = enrollments.filter(course=filters["curso"])
    if filters["busca"]:
        search = filters["busca"]
        enrollments = enrollments.filter(
            Q(student__full_name__icontains=search) | Q(student__user__email__icontains=search)
            | Q(student__user__username__icontains=search),
        )
    return enrollments.order_by("-enrolled_at", "-pk")


def enrollment_rows(enrollments):
    rows = []
    references = []
    for enrollment in enrollments:
        periods = enrollment.access_periods.all()
        order_ids = []
        for period in periods:
            if period.source == AccessPeriod.Source.PAYMENT:
                try:
                    order_ids.append(UUID(period.reference))
                except ValueError:
                    continue
        references.extend(order_ids)
        decision = access_decision(enrollment)
        if not enrollment.student.user.is_active:
            status, tone = "Conta inativa", "neutral"
        elif not enrollment.course.is_published:
            status, tone = "Curso indisponível", "neutral"
        else:
            status, tone = ACCESS_STATES[decision.state]
        rows.append({
            "enrollment": enrollment,
            "status": status,
            "tone": tone,
            "access_until": decision.grace_through or decision.paid_through,
            "order_ids": order_ids,
        })
    paid_dates = dict(_commercial_orders().filter(
        pk__in=references, status=PAID, confirmed_at__isnull=False,
    ).values_list("pk", "confirmed_at")) if references else {}
    for row in rows:
        row["confirmed_at"] = max((paid_dates[pk] for pk in row["order_ids"] if pk in paid_dates), default=None)
    return rows

from django.conf import settings
from django.db.models import Count, Prefetch, Q
from django.utils import timezone

from sales.funnel import PLANTAO
from sales.mentorship import COURSE_SLUG
from sales.models import HostedCheckout, SalesFunnelEvent, SalesJourney
from .sales_reporting import _period_start

STEPS = (
    ("lp_view", "Entraram na página"),
    ("video_play", "Iniciaram o vídeo com som"),
    ("offer_view", "Tiveram a oferta liberada"),
    ("enroll_click", "Clicaram para comprar"),
    ("checkout_view", "Abriram o checkout"),
    ("payment_selected", "Escolheram a forma de pagamento"),
    ("gateway_open", "Foram encaminhados ao Asaas"),
)
METHODS = {"PIX": "Pix", "BOLETO": "Boleto", "CREDIT_CARD": "Cartão de crédito"}
BUTTONS = {"vsl": "Botão abaixo do vídeo", "fixo-celular": "Botão fixo no celular"}
PAID = Q(confirmed_at__isnull=False) & ~Q(status="REFUNDED")
PENDING = Q(confirmed_at__isnull=True, status="PENDING")


def event_label(event):
    if event.stage == "enroll_click":
        return BUTTONS.get(event.detail, "Clique para comprar")
    if event.stage == "payment_selected":
        return "Selecionou " + METHODS.get(event.detail, event.detail)
    if event.stage == "video_progress":
        return f"Vídeo chegou a {event.detail}%"
    if event.stage == "gateway_open":
        return "Encaminhado ao Asaas" if event.program == PLANTAO else "Clicou para abrir o Asaas"
    return event.get_stage_display()


def recent_paths(journeys, events, orders):
    result = []
    journeys = journeys.order_by("-started_at", "-pk").prefetch_related(
        Prefetch("events", queryset=events.order_by("created_at"), to_attr="activity"),
        Prefetch("orders", queryset=orders.order_by("created_at"), to_attr="purchases"),
    )[:20]
    for journey in journeys:
        timeline = [(event.created_at, event_label(event)) for event in journey.activity]
        statuses = []
        for order in journey.purchases:
            method = ", ".join(METHODS.get(code, code) for code in order.billing_types)
            timeline.append((order.created_at, f"Pedido iniciado · {method}"))
            if order.confirmed_at:
                timeline.append((order.confirmed_at, "Primeiro pagamento confirmado"))
            status = order.get_status_display()
            if order.confirmed_at and order.status == "PENDING":
                status = "Primeiro pagamento confirmado"
            statuses.append(status)
        result.append({"start": journey.started_at,
                       "timeline": sorted(timeline, key=lambda entry: entry[0]),
                       "status": " · ".join(statuses) or "Sem pedido vinculado"})
    return result


def mentorship_metrics(days, landing="plantao"):
    start, end = _period_start(days), timezone.now()
    plantao = landing == "plantao"
    orders = HostedCheckout.objects.filter(environment=settings.ASAAS_ENVIRONMENT)
    events = SalesFunnelEvent.objects.filter(journey__started_at__range=(start, end))
    if plantao:
        orders = orders.filter(course__slug=COURSE_SLUG, mentorship_term_months__gt=0)
        events = events.filter(program=PLANTAO)
    else:
        orders = orders.filter(in_person_class__program=landing)
        events = events.filter(program=landing)
    journeys = SalesJourney.objects.filter(pk__in=events.values("journey"))
    counts = dict(events.values("stage").annotate(n=Count("journey", distinct=True)).values_list("stage", "n"))
    details = {(s, d): n for s, d, n in events.values("stage", "detail").annotate(
        n=Count("journey", distinct=True)).values_list("stage", "detail", "n")}
    checkouts = events.filter(stage="checkout_view")
    linked = orders.filter(funnel_journey_id__in=checkouts.values("journey"))
    converted = linked.filter(PAID).values("funnel_journey_id").distinct().count()
    stages = STEPS if plantao else (
        ("enroll_click", "Clicaram para se inscrever"),
        ("checkout_view", "Abriram o checkout"), ("class_selected", "Escolheram a turma"),
        ("payment_selected", "Escolheram a forma de pagamento"), ("gateway_open", "Clicaram para abrir o Asaas"),
    )
    steps = [(label, counts.get(stage, 0)) for stage, label in stages] + [("Tiveram pagamento confirmado", converted)]
    peak = max((value for _, value in steps), default=0) or 1
    new_orders = orders.filter(created_at__range=(start, end))
    methods = []
    for code, label in METHODS.items():
        if plantao and code == "CREDIT_CARD":
            continue
        by_method = new_orders.filter(billing_types=[code])
        methods.append((label, details.get(("payment_selected", code), 0), by_method.count(),
                        by_method.filter(PAID).count(), by_method.filter(PENDING).count()))
    return {
        "steps": [(label, count, round(100*count/peak)) for label, count in steps],
        "plantao": plantao,
        "buttons": ([(label, details.get(("enroll_click", code), 0)) for code, label in BUTTONS.items()] if plantao else
                    [(label, details.get(("enroll_click", position), 0)) for position, label in
                     (("curso", "Card do curso"), ("turmas", "Turmas"), ("final", "Final da página"))]),
        "video": [(mark, details.get(("video_progress", str(mark)), 0)) for mark in (25, 50, 75, 100)],
        "exits": counts.get("checkout_exit", 0),
        "without_order": checkouts.exclude(journey__in=linked.values("funnel_journey_id")).values("journey").distinct().count(),
        "conversion": round(100*converted/counts["checkout_view"], 1) if counts.get("checkout_view") else None,
        "methods": methods,
        "paths": recent_paths(journeys, events, orders),
        "outcomes": [("Pagos", new_orders.filter(PAID).count()), ("Aguardando primeiro pagamento", new_orders.filter(PENDING).count()),
                     *((label, new_orders.filter(status=code).count()) for code,label in (
                         ("CANCELED","Cancelados"), ("EXPIRED","Expirados"), ("FAILED","Falharam"), ("REFUNDED","Estornados")))],
    }

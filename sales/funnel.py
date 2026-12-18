"""Collect consented navigation separately from authoritative payment state."""

import json
import logging
import re
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .models import HostedCheckout, InPersonClass, SalesFunnelEvent, SalesJourney


logger = logging.getLogger(__name__)
TOKEN_SALT = "cetremer.sales-funnel.v1"
TOKEN_MAX_AGE = 2 * 60 * 60
RETENTION_DAYS = 90
PLANTAO = "psgt"
PROGRAMS = (PLANTAO, InPersonClass.Program.ACLS, InPersonClass.Program.PALS)
STAGE = SalesFunnelEvent.Stage
ORIGIN = SalesJourney.Origin
MAX_BODY = 2048
STARTS_PER_MINUTE = 120
CAMPAIGN_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+~-]{0,79}")
IDENTIFICATION_NUMBER = re.compile(r"(?:[0-9][.\-]?){10,}[0-9]")
REFERRER_HOST = re.compile(r"(?=.{1,100}$)(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}")
CTA_POSITIONS = ("curso", "turmas", "final")
METHODS = ("PIX", "BOLETO", "CREDIT_CARD")


def _campaign_value(value):
    if not isinstance(value, str):
        return ""
    value = "_".join(value.strip().split())
    if not CAMPAIGN_VALUE.fullmatch(value) or IDENTIFICATION_NUMBER.search(value):
        return ""
    return value


def _referrer(value):
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value if "://" in value else f"https://{value}")
        host = url.hostname or ""
    except ValueError:
        return ""
    return host if url.scheme in ("https", "http") and REFERRER_HOST.fullmatch(host) else ""


def _journey_id(token, *, max_age=TOKEN_MAX_AGE):
    if not isinstance(token, str) or len(token) > 200:
        return None
    try:
        return UUID(signing.loads(token, salt=TOKEN_SALT, max_age=max_age))
    except (signing.BadSignature, TypeError, ValueError, AttributeError):
        return None


def _record(journey_id, stage, program="", class_number=0, detail=""):
    SalesFunnelEvent.objects.get_or_create(
        journey_id=journey_id, stage=stage, program=program, class_number=class_number, detail=detail,
    )


def _start(payload, site):
    program = payload.get("program", "")
    if site == ORIGIN.CHECKOUT and program not in PROGRAMS:
        return HttpResponse(status=400)
    minute = int(timezone.now().timestamp()) // 60
    key = f"sales-funnel-start:{minute}"
    cache.add(key, 0, timeout=90)
    if cache.incr(key) > STARTS_PER_MINUTE:
        return HttpResponse(status=429)
    with transaction.atomic():
        journey = SalesJourney.objects.create(
            origin=site,
            source=_campaign_value(payload.get("source")),
            medium=_campaign_value(payload.get("medium")),
            campaign=_campaign_value(payload.get("campaign")),
            content=_campaign_value(payload.get("content")),
            referrer=_referrer(payload.get("referrer")),
        )
        if site == ORIGIN.LANDING:
            _record(journey.pk, STAGE.LP_VIEW, PLANTAO if program == PLANTAO else "")
        else:
            _record(journey.pk, STAGE.CHECKOUT_VIEW, program)
    return JsonResponse({"token": signing.dumps(str(journey.pk), salt=TOKEN_SALT)}, status=201)


def _event(payload, site):
    stage = payload.get("stage")
    program = payload.get("program")
    class_number = payload.get("class_number", 0)
    detail = payload.get("detail", "")
    if program not in PROGRAMS or type(class_number) is not int or not 0 <= class_number < 2**31:
        return HttpResponse(status=400)
    if program == PLANTAO:
        allowed = {
            STAGE.VIDEO_PROGRESS: ("25", "50", "75", "100"), STAGE.VIDEO_PLAY: ("",), STAGE.OFFER_VIEW: ("",), STAGE.ENROLL_CLICK: ("vsl", "fixo-celular"),
        } if site == ORIGIN.LANDING else {STAGE.CHECKOUT_VIEW: ("",), STAGE.CHECKOUT_EXIT: ("",), STAGE.PAYMENT_SELECTED: ("PIX", "BOLETO")}
        if class_number or not isinstance(stage, str) or detail not in allowed.get(stage, ()):
            return HttpResponse(status=400)
    elif site == ORIGIN.LANDING:
        if stage != STAGE.ENROLL_CLICK or class_number or detail not in CTA_POSITIONS:
            return HttpResponse(status=400)
    else:
        if stage not in (STAGE.CHECKOUT_VIEW, STAGE.CLASS_SELECTED, STAGE.PAYMENT_SELECTED, STAGE.GATEWAY_OPEN, STAGE.CHECKOUT_EXIT):
            return HttpResponse(status=400)
        if stage not in (STAGE.CHECKOUT_VIEW, STAGE.CHECKOUT_EXIT) and not class_number:
            return HttpResponse(status=400)
        if (stage == STAGE.PAYMENT_SELECTED and detail not in METHODS) or (stage != STAGE.PAYMENT_SELECTED and detail != ""):
            return HttpResponse(status=400)
    journey = _journey_id(payload.get("token"))
    if not journey or not SalesJourney.objects.filter(pk=journey).exists():
        return HttpResponse(status=404)
    mentorship_journey = SalesFunnelEvent.objects.filter(journey_id=journey, program=PLANTAO).exists()
    if mentorship_journey != (program == PLANTAO):
        return HttpResponse(status=400)
    if class_number and not InPersonClass.objects.filter(pk=class_number, program=program).exists():
        return HttpResponse(status=400)
    if stage == STAGE.GATEWAY_OPEN and not HostedCheckout.objects.filter(
        funnel_journey_id=journey, in_person_class_id=class_number,
    ).exists():
        return HttpResponse(status=400)
    _record(journey, stage, program, class_number, detail)
    return HttpResponse(status=204)


def _collect(request, site):
    if request.content_type != "application/json":
        return HttpResponse(status=415)
    body = request.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        return HttpResponse(status=413)
    try:
        payload = json.loads(body)
    except (UnicodeError, ValueError, RecursionError):
        return HttpResponse(status=400)
    if not isinstance(payload, dict):
        return HttpResponse(status=400)
    action = payload.get("action")
    if action == "start":
        return _start(payload, site)
    if action == "event":
        return _event(payload, site)
    if action == "revoke":
        journey = _journey_id(payload.get("token"), max_age=RETENTION_DAYS * 86400)
        if journey:
            SalesJourney.objects.filter(pk=journey).delete()
        return HttpResponse(status=204)
    return HttpResponse(status=400)


@csrf_exempt
@never_cache
@require_http_methods(["POST", "OPTIONS"])
def sales_funnel_event(request):
    # This endpoint receives a signed, short-lived opt-in token, never auth cookies.
    if not settings.SALES_FUNNEL_ENABLED:
        return HttpResponse(status=404)
    origin = request.headers.get("Origin")
    if origin == f"{request.scheme}://{request.get_host()}":
        site = ORIGIN.CHECKOUT
    elif origin in settings.SALES_FUNNEL_LANDING_ORIGINS:
        site = ORIGIN.LANDING
    else:
        return HttpResponse(status=403)
    if request.method == "OPTIONS":
        response = HttpResponse(status=204)
        response["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Content-Type"
        response["Access-Control-Max-Age"] = "300"
    else:
        try:
            response = _collect(request, site)
        except DatabaseError:
            logger.warning("Sales funnel collection temporarily unavailable")
            response = HttpResponse(status=503)
    response["Access-Control-Allow-Origin"] = origin
    patch_vary_headers(response, ("Origin",))
    return response


def attribute_order(purchase_id, program, token):
    if not (settings.SALES_FUNNEL_ENABLED and program in PROGRAMS and token):
        return
    try:
        journey = _journey_id(token)
        if journey and SalesFunnelEvent.objects.filter(
            journey_id=journey, stage=STAGE.CHECKOUT_VIEW, program=program,
        ).exists():
            product = {"course__slug": "plantao-sem-gpt", "mentorship_term_months__gt": 0} if program == PLANTAO else {"in_person_class__program": program}
            HostedCheckout.objects.filter(
                pk=purchase_id, funnel_journey__isnull=True, **product,
            ).update(funnel_journey_id=journey)
    except DatabaseError:
        logger.warning("Sales funnel order attribution temporarily unavailable")


def record_mentorship_redirect(purchase, token):
    if not settings.SALES_FUNNEL_ENABLED:
        return
    journey = _journey_id(token)
    if not journey:
        return
    try:
        if HostedCheckout.objects.filter(pk=purchase.pk, funnel_journey_id=journey).exists():
            _record(journey, STAGE.GATEWAY_OPEN, PLANTAO)
    except DatabaseError:
        logger.warning("Sales funnel redirect tracking temporarily unavailable")

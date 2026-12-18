"""Manage a course's single one-off sale offer in the producer panel."""

from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.decorators import painel_required
from courses.models import Course
from painel.forms import CourseSaleForm
from sales.models import AsaasSalesFees, Offer
from sales.mentorship import OFFER_CODE as MENTORSHIP_OFFER_CODE
from sales.sale_pricing import sale_estimates
from users.models import User


@painel_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def course_sale(request, course_id):
    if request.user.role != User.Role.ADMIN:
        raise PermissionDenied
    saving = request.method == "POST"
    courses = Course.objects.select_for_update() if saving else Course.objects.all()
    course = get_object_or_404(courses, pk=course_id)
    offers = course.offers.filter(kind=Offer.Kind.ONE_OFF).exclude(code=MENTORSHIP_OFFER_CODE).order_by("-pk")
    active = list(offers.filter(is_active=True)[:2])
    if active:
        offer = active[0]
    else:
        offer = offers.first() or Offer(
            course=course, kind=Offer.Kind.ONE_OFF, name="Venda avulsa",
            amount=course.price if course.price > 0 else None,
        )

    blocked = ""
    if settings.ASAAS_CHECKOUT_MODE == "pilot" and settings.ASAAS_PILOT_COURSE == course.slug:
        blocked = "Curso reservado para o piloto de pagamento."
    elif len(active) > 1:
        blocked = "Há mais de uma oferta avulsa ativa para este curso. A FIZGO precisa revisar as ofertas."

    saved_amount = offer.amount if offer.pk else None
    status = 409 if saving and blocked else 200
    form = CourseSaleForm(request.POST if saving and not blocked else None, instance=offer, label_suffix="")
    if saving and not blocked:
        if form.is_valid():
            saved = form.save(commit=False)
            if saved.pk:
                saved.save(update_fields=CourseSaleForm.Meta.fields)
            else:
                saved.code = f"avulsa-{uuid4().hex}"
                saved.save()
            if course.price != saved.amount:
                course.price = saved.amount
                course.save(update_fields=["price"])
            messages.success(request, "Venda avulsa salva.")
            return redirect("painel:course_sale", course_id=course.pk)
        status = 400

    estimates = []
    if saved_amount is not None and not blocked:
        fees = AsaasSalesFees.objects.filter(environment=settings.ASAAS_ENVIRONMENT).first() or AsaasSalesFees()
        estimates = sale_estimates(saved_amount, fees)
    return render(request, "painel/course_sale.html", {
        "course": course, "form": form, "blocked": blocked,
        "sale_active": bool(active), "estimates": estimates,
    }, status=status)

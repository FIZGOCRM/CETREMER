"""HTTP adapters for checkout. Payment processing requires a real gateway."""

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from core.http import json_error
from courses.access import has_course_access
from courses.models import Course, Lesson
from users.models import User

from .hosted_checkout import (
    BROWSER_SESSION, checkout_connection, checkout_context, checkout_offer, checkout_route,
    matches_pilot_snapshot, open_hosted_checkout, prepare_checkout, session_key,
)
from .integrations.asaas.errors import AsaasError
from .models import HostedCheckout


class BuyerForm(forms.Form):
    name = forms.CharField(label="Nome completo", max_length=255)
    email = forms.EmailField(label="Seu e-mail")


@require_GET
def checkout(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, is_published=True)
    if request.user.is_authenticated and request.user.role == User.Role.STUDENT:
        if has_course_access(request.user.student_profile, course):
            first_lesson = (
                Lesson.objects.filter(module__course=course)
                .order_by(
                    "module__order",
                    "order",
                    "id",
                )
                .first()
            )
            if first_lesson:
                return redirect(
                    "lesson_detail", course_slug=course.slug, lesson_id=first_lesson.id
                )
            return redirect("course_preview", course_slug=course.slug)
    context = checkout_context(request, course)
    if context["offer"]:
        context["form"] = BuyerForm(initial={
            "name": request.user.get_full_name() if request.user.is_authenticated else "",
            "email": request.user.email if request.user.is_authenticated else "",
        })
    return render(request, "sales/checkout.html", context)


@require_POST
def process_checkout(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, is_published=True)
    if request.user.is_authenticated and request.user.role != User.Role.STUDENT:
        return json_error("Acesso exclusivo para alunos.", status=403, code="student_required")
    connection = checkout_connection(request, course)
    offer = checkout_offer(course, connection=connection) if connection else None
    if not offer:
        return json_error(
            "Compras online temporariamente indisponíveis. Entre em contato com a equipe.",
            status=503, code="checkout_unavailable",
        )
    if request.user.is_authenticated and has_course_access(request.user.student_profile, course):
        return redirect("course_preview", course_slug=course.slug)

    reference = request.session.get(session_key(course.pk))
    if not reference or BROWSER_SESSION not in request.session:
        return redirect("checkout", course_slug=course.slug)
    buyer_data = request.POST.copy()
    if request.user.is_authenticated:
        buyer_data["email"] = request.user.email
    form = BuyerForm(buyer_data)
    if form.is_valid():
        try:
            purchase, created = prepare_checkout(
                reference, course, offer, connection=connection, browser_id=request.session[BROWSER_SESSION],
                buyer=request.user if request.user.is_authenticated else None,
                email=form.cleaned_data["email"].lower(),
                name=form.cleaned_data["name"], selection=set(request.POST.getlist("bumps")),
            )
        except (IntegrityError, OperationalError):
            return json_error(
                "A compra está sendo processada. Aguarde e tente novamente.",
                status=503, code="checkout_busy",
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            if created:
                try:
                    open_hosted_checkout(purchase)
                except AsaasError:
                    return redirect(checkout_route(purchase))
            purchase.refresh_from_db()
            if purchase.status == HostedCheckout.Status.PENDING and purchase.hosted_url:
                return redirect(purchase.hosted_url)
            return redirect(checkout_route(purchase))

    return render(request, "sales/checkout.html", {
        **checkout_context(request, course), "form": form,
    }, status=400)


@never_cache
@require_GET
def hosted_checkout_status(request, checkout_id):
    purchase = get_object_or_404(
        HostedCheckout, pk=checkout_id, environment=settings.ASAAS_ENVIRONMENT,
    )
    if request.session.get(BROWSER_SESSION) != str(purchase.browser_id):
        raise Http404
    show_provider_link = purchase.environment == "sandbox"
    if request.user.is_authenticated and request.user.pk == purchase.buyer_id:
        connection = checkout_connection(request, purchase.course)
        if connection and purchase.connection_id == connection.pk:
            offer = checkout_offer(purchase.course, connection=connection)
            show_provider_link = show_provider_link or matches_pilot_snapshot(purchase, offer)
    return render(request, "sales/hosted_checkout_status.html", {
        "purchase": purchase, "show_provider_link": show_provider_link,
    })

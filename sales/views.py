"""HTTP adapters for checkout. Payment processing requires a real gateway."""

from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from core.http import json_error
from courses.access import has_course_access
from courses.models import Course, Lesson
from users.models import User
from users.validators import validate_cpf

from .catalog_checkout import catalog_choices, open_catalog_checkout, prepare_catalog_checkout, recover_catalog_invoice
from .hosted_checkout import (
    BROWSER_SESSION, catalog_checkout_enabled, checkout_connection, checkout_context, checkout_offer, checkout_route,
    matches_pilot_snapshot, open_hosted_checkout, prepare_checkout, session_key,
)
from .integrations.asaas.errors import AsaasError
from .models import HostedCheckout
from .mentorship_views import can_open_mentorship_order
from .registration_resume import RESUMED_REGISTRATIONS


class BuyerForm(forms.Form):
    name = forms.CharField(label="Nome completo", max_length=255)
    email = forms.EmailField(label="Seu e-mail")


class CatalogBuyerForm(BuyerForm):
    cpf = forms.CharField(
        label="CPF de quem vai pagar", max_length=20, validators=[validate_cpf],
        help_text="Usado pelo Asaas para emitir a cobrança.",
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
    )
    payment = forms.ChoiceField(label="Forma de pagamento")

    def __init__(self, *args, course_offer, **kwargs):
        super().__init__(*args, **kwargs)
        from landing.selectors import course_class_options

        self.has_classes, self.classes = course_class_options(course_offer.course)
        self.options = catalog_choices(course_offer) if self.classes or not self.has_classes else {}
        self.fields["payment"].choices = [(key, label) for key, (label, _) in self.options.items()]
        if self.has_classes:
            self.fields["class_code"] = forms.ChoiceField(
                label="Turma", choices=[("", "Escolha a data")] + list(self.classes.items()),
            )
            self.order_fields(("name", "email", "class_code", "cpf", "payment"))

    def clean_cpf(self):
        return validate_cpf(self.cleaned_data["cpf"])


@never_cache
@require_GET
def checkout(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, is_published=True)
    if request.user.is_authenticated and request.user.role == User.Role.STUDENT:
        if has_course_access(request.user.student_profile, course):
            if catalog_checkout_enabled():
                return redirect("course_home", course_slug=course.slug)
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
        initial = {
            "name": request.user.get_full_name() if request.user.is_authenticated else "",
            "email": request.user.email if request.user.is_authenticated else "",
        }
        if catalog_checkout_enabled():
            existing = HostedCheckout.objects.filter(
                pk=request.session.get(session_key(course.pk)),
                browser_id=request.session.get(BROWSER_SESSION), course=course,
                is_catalog=True, status=HostedCheckout.Status.PENDING,
            ).first()
            if existing:
                return redirect(checkout_route(existing))
            initial["class_code"] = request.GET.get("turma", "")
            form = CatalogBuyerForm(initial=initial, course_offer=context["offer"])
            if form.options:
                context.update(form=form, catalog_checkout=True, bumps=[])
            else:
                context["offer"] = None
        else:
            context["form"] = BuyerForm(initial=initial)
    return render(request, "sales/checkout.html", context)


@never_cache
@sensitive_post_parameters("cpf")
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
    if catalog_checkout_enabled():
        return _process_catalog_purchase(request, course, offer, connection, reference, buyer_data)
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


@sensitive_variables("buyer_data")
def _process_catalog_purchase(request, course, offer, connection, reference, buyer_data):
    form = CatalogBuyerForm(buyer_data, course_offer=offer)
    if form.is_valid():
        _, quote = form.options[form.cleaned_data["payment"]]
        class_code = form.cleaned_data.get("class_code", "")
        try:
            purchase, created = prepare_catalog_checkout(
                reference, course, offer, connection=connection,
                browser_id=request.session[BROWSER_SESSION],
                buyer=request.user if request.user.is_authenticated else None,
                email=form.cleaned_data["email"].lower(), name=form.cleaned_data["name"], quote=quote,
                class_code=class_code, class_label=form.classes.get(class_code, ""),
            )
        except (IntegrityError, OperationalError):
            return json_error("A compra está sendo processada. Aguarde e tente novamente.", status=503, code="checkout_busy")
        except ValidationError as error:
            form.add_error(None, error)
        else:
            if created:
                try:
                    open_catalog_checkout(purchase, document=form.cleaned_data["cpf"])
                except AsaasError:
                    return redirect(checkout_route(purchase))
            return redirect(checkout_route(purchase))

    return render(request, "sales/checkout.html", {
        "course": course, "offer": offer, "form": form, "catalog_checkout": True,
    }, status=400)


@never_cache
def hosted_checkout_status(request, checkout_id):
    purchase = get_object_or_404(
        HostedCheckout, pk=checkout_id, environment=settings.ASAAS_ENVIRONMENT,
    )
    if (
        request.session.get(BROWSER_SESSION) != str(purchase.browser_id)
        and str(purchase.pk) not in request.session.get(RESUMED_REGISTRATIONS, [])
        and not (purchase.mentorship_term_months and can_open_mentorship_order(request, purchase))
    ):
        if purchase.mentorship_term_months and purchase.buyer_id and not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        raise Http404
    mentorship_return = purchase.mentorship_term_months and request.GET.get("retorno") == "asaas"
    if request.method != "GET" and not (request.method == "POST" and mentorship_return
            and purchase.confirmed_at and purchase.status in {HostedCheckout.Status.PAID, HostedCheckout.Status.PENDING}):
        return HttpResponseNotAllowed(["GET"])
    if purchase.is_catalog and purchase.status == HostedCheckout.Status.PENDING and not purchase.hosted_url:
        now = int(timezone.now().timestamp())
        last = request.session.get("catalog_invoice_lookup", 0)
        if now - max(last, int(purchase.created_at.timestamp())) >= 15:
            request.session["catalog_invoice_lookup"] = now
            try:
                recover_catalog_invoice(purchase)
                purchase.refresh_from_db()
            except AsaasError:
                pass
    if mentorship_return and purchase.status in {HostedCheckout.Status.PENDING, HostedCheckout.Status.PAID}:
        from users.models import EmailLog
        from users.notifications import PURCHASE_CONFIRMATION_KIND
        from .purchase_email import _deliver_purchase_confirmation

        receipts = EmailLog.objects.filter(reference=str(purchase.pk), kind=PURCHASE_CONFIRMATION_KIND)
        if request.method == "POST":
            from django.db.models.functions import Coalesce
            cutoff = timezone.now() - timedelta(minutes=2)
            ready = receipts.filter(status="sent").annotate(last_delivery=Coalesce("delivery_claimed_at", "created_at"))
            if ready.filter(last_delivery__lte=cutoff).update(status="not_sent"):
                delivered = _deliver_purchase_confirmation(receipts.values_list("pk", flat=True).get())
                notice = "E-mail reenviado." if delivered else "Seu e-mail está na fila de envio."
            else:
                notice = "Aguarde dois minutos entre os envios."
            request.session[f"resend_notice_{purchase.pk}"] = notice
            return redirect(request.get_full_path())
        response = render(request, "sales/mentorship_return_confirmed.html", {
            "resend_notice": request.session.pop(f"resend_notice_{purchase.pk}", ""),
            "purchase": purchase, "email_sent": receipts.filter(status="sent").exists(),
        })
        if not purchase.confirmed_at:
            response["Refresh"] = "10"
        return response
    show_provider_link = purchase.is_catalog or purchase.environment == "sandbox"
    if purchase.course_id and request.user.is_authenticated and request.user.pk == purchase.buyer_id:
        connection = checkout_connection(request, purchase.course)
        if connection and purchase.connection_id == connection.pk:
            offer = checkout_offer(purchase.course, connection=connection)
            show_provider_link = show_provider_link or matches_pilot_snapshot(purchase, offer)
    tracking_result = None
    marker = f"partner_checkout:{purchase.pk}"
    stage = request.session.get(marker)
    if stage and settings.SALES_FUNNEL_ENABLED and purchase.in_person_class_id and purchase.in_person_class.program in ("acls", "pals"):
        invoice_created = bool(purchase.payment_id and purchase.hosted_url)
        if stage == "created" or invoice_created:
            tracking_result = {
                "order_id": str(purchase.pk), "value": float(purchase.amount),
                "payment_type": purchase.billing_types[0], "details_saved": stage == "created",
                "payment_created": invoice_created,
            }
            if invoice_created:
                del request.session[marker]
            else:
                request.session[marker] = "awaiting_invoice"
    return render(request, "sales/hosted_checkout_status.html", {
        "tracking_result": tracking_result,
        "purchase": purchase, "show_provider_link": show_provider_link,
        "sales_funnel_enabled": settings.SALES_FUNNEL_ENABLED and purchase.funnel_journey_id is not None,
    })

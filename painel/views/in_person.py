from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.decorators import painel_required
from sales.asaas_connections import checkout_origin
from sales.integrations.asaas.errors import AsaasError
from sales.models import HostedCheckout, InPersonClass
from users.models import User

from .common import page


class InPersonClassForm(forms.ModelForm):
    class Meta:
        model = InPersonClass
        fields = ("program", "starts_on", "ends_on", "location", "amount", "is_active")
        labels = {
            "program": "Curso presencial", "starts_on": "Data inicial", "ends_on": "Data final",
            "location": "Local informado ao inscrito", "amount": "Preço cheio (R$)",
        }
        widgets = {
            "starts_on": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "ends_on": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }

    def __init__(self, *args, locked=False, **kwargs):
        super().__init__(*args, **kwargs)
        if locked:
            for name in ("program", "starts_on", "ends_on", "location"):
                self.fields[name].disabled = True


@painel_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def in_person_classes(request, class_id=None):
    if request.user.role != User.Role.ADMIN:
        raise PermissionDenied
    registers = HostedCheckout.objects.filter(environment=settings.ASAAS_ENVIRONMENT)
    creating = request.resolver_match.url_name == "in_person_new"
    selected = None
    form = None
    locked = False
    status = 200
    if creating or class_id:
        with transaction.atomic():
            if class_id:
                selected = get_object_or_404(InPersonClass.objects.select_for_update(), pk=class_id)
                locked = selected.registrations.exists()
            form = InPersonClassForm(
                request.POST if request.method == "POST" else None, instance=selected, locked=locked,
            )
            if request.method == "POST":
                if form.is_valid():
                    saved = form.save()
                    messages.success(request, "Turma presencial salva.")
                    return redirect("painel:in_person_edit", class_id=saved.pk)
                status = 400
    links = []
    try:
        origin = checkout_origin()
    except AsaasError:
        origin = ""
    if origin:
        links = [
            (item.label, origin + reverse("in_person_checkout", args=[item]))
            for item in InPersonClass.Program if item != InPersonClass.Program.PILOT
        ]
    response = page(
        request, "in_person_classes", classes=InPersonClass.objects.all(), selected=selected, form=form,
        locked=locked, checkout_links=links, enabled=settings.ASAAS_IN_PERSON_CHECKOUT_ENABLED,
        registrations=registers.filter(in_person_class=selected).order_by("-created_at") if selected else None,
        class_checkout_url=(
            origin + reverse("in_person_checkout", args=[selected.program]) + f"?turma={selected.pk}"
            if selected and origin and selected.program != InPersonClass.Program.PILOT else ""
        ),
    )
    response.status_code = status
    return response

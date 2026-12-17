from django.contrib import messages
from django.conf import settings as django_settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from sales.asaas_connections import (
    asaas_connection_version, connect_asaas, current_asaas_connection, disconnect_asaas, verify_asaas_connection,
)
from sales.gateway_models import GatewayEnvironment
from sales.integrations.asaas.errors import AsaasError
from sales.models import AsaasSalesFees
from django.shortcuts import redirect, render
from django.urls import reverse
from core.decorators import painel_required
from users.models import SiteSettings, EmailLog, User
from users.services import save_site_configuration,send_configuration_test
from painel.settings_forms import AsaasConnectionForm, AsaasSalesFeesForm, SECTIONS, SiteConfigurationForm
from .common import page

@sensitive_post_parameters("asaas_api_key")
@painel_required
def settings(request):
    tab=request.GET.get('aba','membros')
    if tab == 'pagamentos':
        return _payments_settings(request)
    if tab not in (*SECTIONS,'ajuda','avisos'):tab='membros'
    site=SiteSettings.load()
    section=tab if request.method!='POST' or request.POST.get('section') else None
    form=SiteConfigurationForm(request.POST or None,request.FILES or None,instance=site,section=section)
    if request.method=='POST' and form.is_valid():
        try:save_site_configuration(form.save(commit=False),actor=request.user,email_password=form.cleaned_data.get('email_password',''))
        except ValidationError as exc:form.add_error(None,' '.join(exc.messages))
        else:
            if request.POST.get('action')=='test_email':
                if send_configuration_test(request.user):messages.success(request,'E-mail de teste aceito pelo servidor. Confira o recebimento na sua caixa de entrada.')
                else:messages.error(request,'E-mail de teste não foi enviado. Confira SMTP, remetente e registro de envio.')
            else:messages.success(request,'Configurações salvas.')
            return redirect(reverse('painel:settings')+'?aba='+tab)
    email_logs = EmailLog.objects.exclude(status="not_sent").select_related("user").order_by("-created_at")[:30] if tab == "avisos" else ()
    return page(request, "settings", form=form, tab=tab, email_password_set=bool(site.email_password_encrypted),
                email_logs=email_logs)


_ASAAS_ERRORS = {
    "authentication_failed": "O Asaas recusou a chave. Confira se ela está ativa e pertence a este ambiente.",
    "environment_mismatch": "A chave do Asaas pertence a outro ambiente.",
    "account_mismatch": "A chave pertence a outra conta do Asaas. A conexão atual foi mantida.",
    "connection_changed": "A conexão foi alterada em outra sessão. Recarregue e tente novamente.",
    "financial_history": "Esta conta tem histórico de pagamentos. Solicite a desvinculação à FIZGO.",
    "integration_disabled": "A configuração do Asaas está pausada neste servidor.",
    "invalid_configuration": "Confira a chave ou solicite à FIZGO uma revisão da configuração.",
    "not_connected": "Salve uma chave do Asaas antes de testar a conexão.",
}


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_variables("api_key")
def _payments_settings(request):
    if request.user.role != User.Role.ADMIN or not request.user.is_active:
        raise PermissionDenied
    connection = current_asaas_connection()
    action = request.POST.get("action")
    form = AsaasConnectionForm(request.POST if action == "connect" else None)
    environment = django_settings.ASAAS_ENVIRONMENT
    sales_fees = AsaasSalesFees.objects.filter(environment=environment).first()
    fees_form = AsaasSalesFeesForm(
        request.POST if action == "save_sales_fees" else None,
        instance=sales_fees or AsaasSalesFees(environment=environment),
        label_suffix="",
    )
    status = 200

    if request.method == "POST":
        back = reverse("painel:settings") + "?aba=pagamentos"
        expected_version = request.POST.get("connection_version", "")
        try:
            if action == "connect":
                if not form.is_valid():
                    status = 400
                else:
                    api_key = form.cleaned_data["asaas_api_key"]
                    if api_key:
                        connect_asaas(api_key, actor=request.user, expected_version=expected_version)
                        messages.success(request, "Conexão com o Asaas confirmada.")
                        return redirect(back)
                    if connection is not None:
                        return redirect(back)
                    form.add_error("asaas_api_key", "Informe a chave da API do Asaas.")
                    status = 400
            elif action == "test_connection":
                verify_asaas_connection(actor=request.user)
                messages.success(request, "Conexão com o Asaas confirmada.")
                return redirect(back)
            elif action == "disconnect":
                disconnect_asaas(actor=request.user, expected_version=expected_version)
                messages.success(request, "Conexão com o Asaas removida do CETREMER.")
                return redirect(back)
            elif action == "save_sales_fees":
                if fees_form.is_valid() and environment in GatewayEnvironment.values:
                    AsaasSalesFees.objects.update_or_create(
                        environment=environment, defaults=fees_form.cleaned_data,
                    )
                    messages.success(request, "Tarifas de venda salvas.")
                    return redirect(back)
                if environment not in GatewayEnvironment.values:
                    fees_form.add_error(None, "O ambiente do Asaas precisa estar configurado.")
                status = 400
            else:
                status = 400
        except AsaasError as exc:
            if exc.code in {"connection_changed", "financial_history"}:
                status = 409
            elif exc.retryable or exc.code == "integration_disabled":
                status = 503
            else:
                status = 400
            messages.error(request, _ASAAS_ERRORS.get(
                exc.code, "Não foi possível verificar a conta no Asaas. Tente novamente em instantes.",
            ))

    form.label_suffix = ""
    return render(request, "painel/settings.html", {
        "form": form,
        "fees_form": fees_form,
        "sales_fees_saved": sales_fees is not None,
        "tab": "pagamentos",
        "asaas_connection": connection,
        "connection_version": asaas_connection_version(connection),
        "asaas_environment": dict(GatewayEnvironment.choices).get(
            django_settings.ASAAS_ENVIRONMENT, "Configuração pendente",
        ),
        "asaas_api_enabled": django_settings.ASAAS_API_ENABLED,
    }, status=status)

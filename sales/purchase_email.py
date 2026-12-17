"""Purchase receipts are queued with enrollment and delivered after commit."""

from functools import partial

from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives, send_mail
from django.db import transaction
from django.db.models import F
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.decorators.debug import sensitive_variables

from courses.templatetags.cetremer import brl
from users.models import EmailLog, SiteSettings, User
from users.notifications import MENTORSHIP_APPROVAL_KIND, PURCHASE_CONFIRMATION_KIND, available_email_deliveries, claim_email_delivery

from .asaas_connections import checkout_origin
from .transaction_email import send_transaction_email
from .mentorship_activation import activation_token
from .models import HostedCheckout, InPersonClass


IN_PERSON_LANDING = "https://cetremer.com.br/cursos/"
IN_PERSON_SUPPORT = "https://wa.me/556799885581"
IN_PERSON_PROGRAMS = {
    InPersonClass.Program.ACLS: {
        "name": "Suporte Avançado de Vida Cardiovascular",
        "hours": "16 horas",
        "audience": "Para profissionais que atendem emergências em adultos e estudantes do último ano de Medicina ou Enfermagem.",
        "topics": (
            "Ritmos cardíacos, taquicardia e bradicardia.",
            "Reanimação, desfibrilação, manejo das vias aéreas e ventilação.",
            "Cuidados pós-parada, comunicação e coordenação da equipe.",
            "Síndromes coronarianas agudas e AVC.",
        ),
        "assessment": "Três avaliações práticas com cenários de suporte básico de vida, parada respiratória e atendimento integrado.",
    },
    InPersonClass.Program.PALS: {
        "name": "Suporte Avançado de Vida em Pediatria",
        "hours": "20 horas",
        "audience": "Para profissionais que atendem emergências em bebês e crianças e estudantes do último ano de Medicina ou Enfermagem.",
        "topics": (
            "Reconhecimento de emergências respiratórias e cardiovasculares em crianças.",
            "Vias aéreas, ventilação e acesso vascular pediátrico.",
            "Identificação de arritmias e prevenção da parada cardiorrespiratória.",
            "Reanimação de bebês e crianças e trabalho em equipe.",
        ),
        "assessment": "Três avaliações práticas com reanimação e desfibrilação, reanimação em bebês e simulação pediátrica integrada.",
    },
}


def _payment_method(billing_type, installments):
    method = {"PIX": "Pix", "BOLETO": "Boleto", "CREDIT_CARD": "Cartão de crédito"}[billing_type]
    if billing_type == "CREDIT_CARD" and installments and installments > 1:
        method += f" ({installments} parcelas)"
    return method


def _in_person_context(checkout):
    turma = checkout.in_person_class
    program = IN_PERSON_PROGRAMS.get(turma.program)
    return {
        "turma": turma,
        "attendee": checkout.name,
        "title": checkout.product_title,
        "program": program,
        "course_url": f"{IN_PERSON_LANDING}#{turma.program}" if program else "",
        "policy_url": f"{IN_PERSON_LANDING}politica-cancelamento.html",
        "support_url": IN_PERSON_SUPPORT,
        "total": brl(checkout.amount),
        "method": _payment_method(checkout.billing_types[0], checkout.installment_count),
        "reference": checkout.pk,
        "refunded": checkout.status == HostedCheckout.Status.REFUNDED,
    }


@transaction.atomic
def record_purchase_confirmation(user, checkout, *, billing_type, installments):
    """Persist the receipt in the same transaction that confirms the purchase."""
    mentorship = bool(checkout.mentorship_term_months and checkout.confirmed_at)
    if checkout.status != HostedCheckout.Status.PAID and not mentorship:
        raise ValueError("O e-mail de compra exige um pagamento confirmado.")
    subject = "Pagamento confirmado na CETREMER"
    if checkout.in_person_class_id:
        details = render_to_string("sales/in_person_confirmation.txt", _in_person_context(checkout)).strip()
        subject = "Inscrição confirmada na CETREMER"
    elif mentorship and installments > 1:
        first = checkout.mentorship_installments.get(number=1)
        details = (
            f"A primeira parcela da {checkout.product_title} foi confirmada. Seu acesso está liberado.\n\n"
            f"Primeira parcela paga: {brl(first.amount)}\n"
            f"Valor total contratado: {brl(checkout.amount)} em {installments} parcelas\n\n"
            "Para consultar as próximas parcelas, entre na sua conta e abra Parcelas da mentoria."
        )
    else:
        details = render_to_string("sales/purchase_receipt.txt", {
            "titles": checkout.items.order_by("pk").values_list("name", flat=True),
            "total": brl(checkout.amount),
            "method": _payment_method(billing_type, installments),
            "reference": checkout.pk,
            "class_label": checkout.class_label,
        }).strip()
    if mentorship:
        approval_details = details
        details = "Sua matrícula no Plantão Sem GPT está ativa. Abra o link abaixo para acessar a plataforma."
        subject = "Seu acesso ao Plantão Sem GPT"
    receipt, created = EmailLog.objects.get_or_create(
        kind=PURCHASE_CONFIRMATION_KIND, reference=str(checkout.pk),
        defaults={
            "user": user, "body": details,
            "subject": subject,
        },
    )
    if receipt.user_id != getattr(user, "pk", None):
        raise ValueError("O registro da compra pertence a outro aluno.")
    if created:
        if mentorship:
            approval = EmailLog.objects.create(
                kind=MENTORSHIP_APPROVAL_KIND, reference=str(checkout.pk), user=user,
                subject="Compra autorizada · Plantão Sem GPT", body=approval_details,
            )
            transaction.on_commit(partial(_deliver_purchase_confirmation, approval.pk), robust=True)
        transaction.on_commit(partial(_deliver_purchase_confirmation, receipt.pk), robust=True)


@sensitive_variables("body", "token", "activation_url", "code")
def _send_receipt(receipt, checkout):
    if receipt.kind == MENTORSHIP_APPROVAL_KIND:
        if checkout.status == HostedCheckout.Status.REFUNDED:
            return send_transaction_email("Pagamento estornado · Plantão Sem GPT", checkout.email,
                category="Sua compra", headline="Pagamento estornado", paragraphs=["Seu pagamento foi estornado."],
                facts=[("Curso", checkout.product_title)])
        count = checkout.installment_count
        facts = [("Curso", checkout.product_title), ("Forma de pagamento", _payment_method(checkout.billing_types[0], count))]
        if count > 1:
            first = checkout.mentorship_installments.get(number=1)
            facts.extend([("Primeira parcela paga", brl(first.amount)), ("Parcelamento", f"{count} parcelas"),
                          ("Total contratado", brl(checkout.amount))])
        else:
            facts.append(("Total pago", brl(checkout.amount)))
        return send_transaction_email(receipt.subject, checkout.email, category="Sua compra",
            headline="Pagamento confirmado", name=checkout.name,
            paragraphs=["O Asaas confirmou o pagamento da primeira parcela." if count > 1 else "O Asaas confirmou seu pagamento."],
            facts=facts, action="Ver fatura no Asaas", url=checkout.hosted_url,
            note="Você receberá as instruções para entrar na mentoria em um e-mail separado.")
    if checkout.in_person_class_id:
        context = _in_person_context(checkout)
        subject = "Pagamento estornado na CETREMER" if context["refunded"] else receipt.subject
        context.update(category="Sua inscrição presencial", headline=subject, preview=checkout.product_title)
        body = render_to_string("sales/in_person_confirmation.txt", context).strip()
        message = EmailMultiAlternatives(subject=subject, body=body, to=[checkout.email])
        message.attach_alternative(render_to_string("sales/in_person_confirmation.html", context), "text/html")
        return message.send(fail_silently=False)

    user = receipt.user
    if checkout.mentorship_term_months and checkout.status != HostedCheckout.Status.REFUNDED:
        if not (user and user.is_active and user.role == User.Role.STUDENT and user.email.casefold() == checkout.email.casefold()):
            return False
        origin = checkout_origin()
        existing = user.has_usable_password()
        if existing:
            url = origin + reverse("member_course", args=[checkout.course.slug])
        else:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = activation_token(checkout.pk).make_token(user)
            url = origin + reverse("mentorship_activation", args=[checkout.pk, uid, token])
        return send_transaction_email("Seu acesso ao Plantão Sem GPT", checkout.email,
            category="Área do aluno", headline="Sua mentoria está disponível", name=checkout.name,
            paragraphs=["Entre com sua senha para acessar suas aulas." if existing else
                        "Crie sua senha para entrar na Emergensimples e começar o Plantão Sem GPT."],
            facts=[("Mentoria", checkout.product_title), ("E-mail de acesso", user.email)],
            action="Acessar minha mentoria" if existing else "Criar minha senha",
            url=url,
            note="" if existing else "O link é pessoal e pode ser usado uma vez para criar sua senha.")
    body = receipt.body
    if checkout.status == HostedCheckout.Status.REFUNDED:
        body += "\n\nEste pagamento foi estornado."
    elif user and user.is_active and user.role == User.Role.STUDENT and user.email.casefold() == checkout.email.casefold():
        origin = checkout_origin()
        course_url = origin + reverse("member_course", args=[checkout.course.slug])
        if user.has_usable_password():
            body += f"\n\nAcesse o curso com sua conta CETREMER:\n{course_url}"
        else:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            activation_url = origin + reverse("password_reset_confirm", args=[uid, token])
            body += (
                f"\n\nCrie sua senha para o primeiro acesso:\n{activation_url}"
                f"\n\nDepois de criar sua senha, entre com o e-mail da compra e acesse o curso:\n{course_url}"
            )
    return send_mail(receipt.subject, body, None, [checkout.email], fail_silently=False)


def _deliver_purchase_confirmation(log_id, *, smtp_configured=False):
    if not smtp_configured and not SiteSettings.load().email_host:
        return False
    token = claim_email_delivery(log_id)
    if not token:
        return False
    status = "failed"
    try:
        receipt = EmailLog.objects.select_related("user").get(pk=log_id)
        checkout = HostedCheckout.objects.select_related("course", "in_person_class").get(pk=receipt.reference)
        if _send_receipt(receipt, checkout):
            status = "sent"
    except Exception:
        # SMTP exceptions may include transport details. The receipt remains retryable.
        pass
    finally:
        EmailLog.objects.filter(pk=log_id, delivery_token=token).update(
            status=status, delivery_token="", delivery_claimed_at=timezone.now(),
        )
    if status == "sent" and receipt.kind == PURCHASE_CONFIRMATION_KIND and checkout.mentorship_term_months and checkout.status != HostedCheckout.Status.REFUNDED:
        from .operations_email import access_notice
        access_notice(checkout, "email")
    return status == "sent"


def retry_purchase_confirmations(*, limit=20):
    """Retry a bounded batch and return the number delivered by this worker."""
    if not SiteSettings.load().email_host:
        return 0
    pending = EmailLog.objects.filter(kind__in=[MENTORSHIP_APPROVAL_KIND, PURCHASE_CONFIRMATION_KIND]).exclude(status="sent")
    log_ids = list(pending.filter(available_email_deliveries(timezone.now())).order_by(
        F("delivery_claimed_at").asc(nulls_first=True), "pk",
    ).values_list("pk", flat=True)[:limit])
    return sum(_deliver_purchase_confirmation(pk, smtp_configured=True) for pk in log_ids)

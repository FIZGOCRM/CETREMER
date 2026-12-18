from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from courses.models import Course
from users.models import StudentProfile

from .gateway_models import AsaasConnection as AsaasConnection
from .gateway_models import AsaasSalesFees as AsaasSalesFees
from .gateway_models import GatewayAttempt as GatewayAttempt
from .gateway_models import GatewayCharge as GatewayCharge
from .gateway_models import WebhookEvent as WebhookEvent


class Order(models.Model):
    class PaymentMethod(models.TextChoices):
        CREDIT_CARD = "CREDIT_CARD", "Credit Card"
        PIX = "PIX", "Pix"
        BOLETO = "BOLETO", "Boleto"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"
        REFUNDED = "REFUNDED", "Reembolsado"

    student = models.ForeignKey(
        StudentProfile, on_delete=models.CASCADE, related_name="orders"
    )
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="orders")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(
        max_length=15, choices=PaymentMethod.choices, default=PaymentMethod.CREDIT_CARD
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    transaction_id = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Order #{self.id} - {self.student.user.username} - {self.course.title} ({self.status})"


class OrderBump(models.Model):
    parent_course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="order_bumps"
    )
    bump_course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="as_order_bump"
    )
    discount_price = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"Bump: Buy {self.parent_course.title} and get {self.bump_course.title} for ${self.discount_price}"


class Offer(models.Model):
    class Kind(models.TextChoices):
        MONTHLY = "monthly", "Mensalidade"
        ONE_OFF = "one_off", "Compra avulsa"

    class TermType(models.TextChoices):
        UNKNOWN = "unknown", "A confirmar"
        CONTINUOUS = "continuous", "Contínua"
        FIXED = "fixed", "Quantidade fixa de mensalidades"

    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="offers")
    code = models.SlugField(max_length=60)
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    amount = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    term_type = models.CharField(
        max_length=12, choices=TermType.choices, default=TermType.UNKNOWN
    )
    payment_count = models.PositiveIntegerField(null=True, blank=True)
    access_days = models.PositiveIntegerField(null=True, blank=True)
    grace_days = models.PositiveSmallIntegerField(default=3)
    is_active = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["course", "code"], name="offer_course_code_unique"
            ),
            models.CheckConstraint(
                check=models.Q(amount__gt=0), name="offer_amount_positive"
            ),
        ]

    def clean(self):
        super().clean()
        if self.kind == self.Kind.MONTHLY:
            if self.term_type == self.TermType.FIXED and not self.payment_count:
                raise ValidationError("Informe a quantidade de mensalidades.")
            if self.term_type != self.TermType.FIXED and self.payment_count is not None:
                raise ValidationError(
                    "Quantidade de mensalidades só se aplica ao prazo fixo."
                )
            if self.is_active and self.term_type == self.TermType.UNKNOWN:
                raise ValidationError(
                    "Confirme o tipo de recorrência antes de ativar a oferta."
                )
        if self.kind == self.Kind.ONE_OFF and self.is_active and not self.access_days:
            raise ValidationError("Defina o prazo de acesso da compra avulsa.")

    def __str__(self):
        return f"{self.course.title} · {self.name}"


class Subscription(models.Model):
    class Status(models.TextChoices):
        MIGRATING = "migrating", "Em migração, sem cobrança configurada"
        DRAFT = "draft", "Rascunho"
        ACTIVE = "active", "Ativa"
        CANCELED = "canceled", "Cancelada"

    enrollment = models.OneToOneField(
        "courses.Enrollment", on_delete=models.PROTECT, related_name="subscription"
    )
    offer = models.ForeignKey(
        Offer, on_delete=models.PROTECT, related_name="subscriptions"
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.DRAFT
    )
    amount = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    next_due_on = models.DateField()
    gateway_id = models.CharField(max_length=100, null=True, blank=True, unique=True)
    legacy_provider = models.CharField(max_length=30, blank=True)
    legacy_subscription_id = models.CharField(max_length=100, blank=True)
    legacy_renewal_status = models.CharField(
        max_length=12,
        choices=[
            ("pendente", "A conferir"),
            ("ativa", "Ainda ativa"),
            ("encerrada", "Encerramento informado"),
        ],
        default="pendente",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                check=models.Q(amount__gt=0), name="subscription_amount_positive"
            )
        ]

    def clean(self):
        super().clean()
        if self.offer_id and self.enrollment_id:
            if self.offer.course_id != self.enrollment.course_id:
                raise ValidationError(
                    "A oferta precisa pertencer ao curso da matrícula."
                )
            if self.offer.kind != Offer.Kind.MONTHLY:
                raise ValidationError("Assinatura exige uma oferta mensal.")
        if self.status == self.Status.ACTIVE and (
            not self.gateway_id or self.offer.term_type == Offer.TermType.UNKNOWN
        ):
            raise ValidationError(
                "Uma assinatura ativa exige gateway configurado e recorrência definida."
            )

    def __str__(self):
        return f"{self.enrollment} · {self.get_status_display()}"


class InPersonClass(models.Model):
    class Program(models.TextChoices):
        ACLS = "acls", "ACLS"
        PALS = "pals", "PALS"
        PILOT = "demo", "Piloto presencial CETREMER"

    program = models.CharField(max_length=4, choices=Program.choices)
    starts_on = models.DateField()
    ends_on = models.DateField()
    location = models.CharField(max_length=100)
    amount = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))],
    )
    is_active = models.BooleanField(default=False, verbose_name="Aceitar inscrições")

    class Meta:
        ordering = ["starts_on", "pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_on__gte=models.F("starts_on")), name="class_dates_in_order"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="class_amount_positive"),
        ]

    @property
    def registration_label(self):
        dates = self.starts_on.strftime("%d/%m/%Y")
        if self.ends_on != self.starts_on:
            dates += f" a {self.ends_on:%d/%m/%Y}"
        return f"{dates} · {self.location}"

    def __str__(self):
        return f"{self.get_program_display()} · {self.registration_label}"


class SalesJourney(models.Model):
    class Origin(models.TextChoices):
        LANDING = "landing", "Landing page"
        CHECKOUT = "checkout", "Checkout"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    origin = models.CharField(max_length=12, choices=Origin.choices)
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    source = models.CharField(max_length=80, blank=True)
    medium = models.CharField(max_length=80, blank=True)
    campaign = models.CharField(max_length=80, blank=True)
    content = models.CharField(max_length=80, blank=True)
    referrer = models.CharField(max_length=100, blank=True)


class SalesFunnelEvent(models.Model):
    class Stage(models.TextChoices):
        LP_VIEW = "lp_view", "Visita à landing page"
        VIDEO_PLAY = "video_play", "Reprodução com som"
        VIDEO_PROGRESS = "video_progress", "Progresso do vídeo"
        CHECKOUT_EXIT = "checkout_exit", "Saída do formulário sem envio"
        OFFER_VIEW = "offer_view", "Oferta liberada"
        ENROLL_CLICK = "enroll_click", "Clique em inscrição"
        CHECKOUT_VIEW = "checkout_view", "Entrada no checkout"
        CLASS_SELECTED = "class_selected", "Turma escolhida"
        PAYMENT_SELECTED = "payment_selected", "Forma de pagamento escolhida"
        GATEWAY_OPEN = "gateway_open", "Abertura do Asaas"

    journey = models.ForeignKey(SalesJourney, on_delete=models.CASCADE, related_name="events")
    stage = models.CharField(max_length=20, choices=Stage.choices)
    program = models.CharField(max_length=4, blank=True)
    class_number = models.PositiveIntegerField(default=0)
    detail = models.CharField(max_length=12, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["journey", "stage", "program", "class_number", "detail"],
                name="sales_journey_event_unique",
            ),
        ]


class HostedCheckout(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Aguardando pagamento"
        PAID = "PAID", "Pagamento confirmado"
        FAILED = "FAILED", "Checkout recusado"
        CANCELED = "CANCELED", "Cancelado"
        EXPIRED = "EXPIRED", "Expirado"
        REFUNDED = "REFUNDED", "Estornado"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    environment = models.CharField(max_length=12)
    connection = models.ForeignKey("sales.AsaasConnection", on_delete=models.PROTECT, related_name="checkouts")
    billing_types = models.JSONField()
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    browser_id = models.UUIDField()
    course = models.ForeignKey(Course, on_delete=models.PROTECT, null=True, blank=True)
    in_person_class = models.ForeignKey(
        InPersonClass, on_delete=models.PROTECT, null=True, blank=True, related_name="registrations",
    )
    funnel_journey = models.ForeignKey(
        SalesJourney, on_delete=models.SET_NULL, null=True, blank=True, related_name="orders",
    )
    email = models.EmailField()
    name = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    provider_id = models.CharField(max_length=100, blank=True)
    hosted_url = models.URLField(max_length=500, blank=True)
    payment_id = models.CharField(max_length=100, blank=True)
    is_catalog = models.BooleanField(default=False)
    class_code = models.SlugField(max_length=60, blank=True)
    class_label = models.CharField(max_length=160, blank=True)
    installment_count = models.PositiveSmallIntegerField(default=1)
    gateway_customer_id = models.CharField(max_length=100, blank=True)
    gateway_installment_id = models.CharField(max_length=100, blank=True)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    surcharge = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    payment_due_on = models.DateField(null=True, blank=True)
    resume_requested_at = models.DateTimeField(null=True, blank=True)
    mentorship_term_months = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "course", "buyer"],
                condition=models.Q(environment="production", status="PENDING", buyer__isnull=False),
                name="one_pending_production_pilot",
            ),
            models.UniqueConstraint(
                fields=["connection", "course", "email"],
                condition=models.Q(is_catalog=True, status="PENDING"),
                name="one_pending_catalog_purchase",
            ),
            models.UniqueConstraint(fields=["environment", "provider_id"],
                condition=~models.Q(provider_id=""), name="hosted_checkout_provider_unique"),
            models.UniqueConstraint(fields=["environment", "payment_id"],
                condition=~models.Q(payment_id=""), name="hosted_checkout_payment_unique"),
            models.CheckConstraint(
                condition=(
                    models.Q(course__isnull=False, in_person_class__isnull=True)
                    | models.Q(course__isnull=True, in_person_class__isnull=False, is_catalog=True)
                ), name="checkout_has_one_product",
            ),
            models.UniqueConstraint(
                fields=["in_person_class", "environment", "email"],
                condition=models.Q(status__in=["PENDING", "PAID"], in_person_class__isnull=False),
                name="one_active_registration_per_email",
            ),
        ]

    @property
    def product_title(self):
        return self.in_person_class.get_program_display() if self.in_person_class_id else self.course.title

    @property
    def payment_overdue(self):
        return (
            self.status == self.Status.PENDING
            and self.payment_due_on is not None
            and self.payment_due_on < timezone.localdate()
        )


class MentorshipInstallment(models.Model):
    checkout = models.ForeignKey(HostedCheckout, on_delete=models.PROTECT, related_name="mentorship_installments")
    number = models.PositiveSmallIntegerField()
    gateway_id = models.CharField(max_length=100, unique=True)
    due_on = models.DateField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=60)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("number",)
        constraints = [
            models.UniqueConstraint(fields=("checkout", "number"), name="one_mentorship_installment_per_number"),
        ]


class HostedCheckoutItem(models.Model):
    checkout = models.ForeignKey(HostedCheckout, on_delete=models.CASCADE, related_name="items")
    course = models.ForeignKey(Course, on_delete=models.PROTECT)
    name = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    access_days = models.PositiveIntegerField()
    order = models.OneToOneField(Order, on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["checkout", "course"], name="hosted_checkout_course_unique"),
            models.CheckConstraint(condition=models.Q(amount__gt=0, access_days__gt=0),
                                   name="hosted_checkout_item_positive"),
        ]


class OperationsEmail(models.Model):
    event = models.CharField(max_length=160)
    recipient = models.EmailField()
    headline = models.CharField(max_length=120)
    facts = models.JSONField(default=list)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["event", "recipient"], name="operations_email_event_recipient")]

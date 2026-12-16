"""Estimate the buyer's total with the configured Asaas fees."""

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN, ROUND_UP


@dataclass(frozen=True)
class SaleEstimate:
    label: str
    method: str
    installments: int
    discount: Decimal
    surcharge: Decimal | None
    total: Decimal | None


def installment_amounts(total, count):
    installment = (total / count).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return installment, total - installment * (count - 1)


def sale_estimates(amount, fees):
    def estimate(label, method, *, fixed, installments=1, rate=Decimal("0"), discount=Decimal("0")):
        net = amount - discount
        if net <= 0:
            return SaleEstimate(label, method, installments, discount, None, None)
        total = ((net + fixed) / (1 - rate / 100)).quantize(Decimal("0.01"), rounding=ROUND_UP)
        return SaleEstimate(label, method, installments, discount, total - net, total)

    estimates = [
        estimate("Pix", "PIX", fixed=fees.pix_fee, discount=fees.pix_discount),
        estimate("Boleto", "BOLETO", fixed=fees.boleto_fee, discount=fees.boleto_discount),
        estimate("Cartão à vista", "CREDIT_CARD", fixed=fees.card_fixed_fee, rate=fees.card_rate_single),
    ]
    estimates.extend(
        estimate(f"Cartão {count}x", "CREDIT_CARD", installments=count, fixed=fees.card_fixed_fee, rate=rate)
        for counts, rate in (
            (range(2, 7), fees.card_rate_two_to_six),
            (range(7, 13), fees.card_rate_seven_to_twelve),
        )
        for count in counts
    )
    return estimates


def in_person_sale_estimates(amount, fees):
    """Keep the commercial total in up to four installments and the cash discount."""
    estimates = []
    for quote in sale_estimates(amount, fees):
        if quote.total is not None and quote.installments <= 4:
            quote = replace(quote, total=amount - quote.discount, surcharge=Decimal("0.00"))
        estimates.append(quote)
    return estimates

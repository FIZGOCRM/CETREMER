"""Estimate the buyer's total with the configured Asaas fees."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_UP


@dataclass(frozen=True)
class SaleEstimate:
    label: str
    discount: Decimal
    surcharge: Decimal | None
    total: Decimal | None


def sale_estimates(amount, fees):
    def estimate(label, *, fixed, rate=Decimal("0"), discount=Decimal("0")):
        net = amount - discount
        if net <= 0:
            return SaleEstimate(label, discount, None, None)
        total = ((net + fixed) / (1 - rate / 100)).quantize(Decimal("0.01"), rounding=ROUND_UP)
        return SaleEstimate(label, discount, total - net, total)

    estimates = [
        estimate("Pix", fixed=fees.pix_fee, discount=fees.pix_discount),
        estimate("Boleto", fixed=fees.boleto_fee, discount=fees.boleto_discount),
        estimate("Cartão à vista", fixed=fees.card_fixed_fee, rate=fees.card_rate_single),
    ]
    estimates.extend(
        estimate(f"Cartão {count}x", fixed=fees.card_fixed_fee, rate=rate)
        for counts, rate in (
            (range(2, 7), fees.card_rate_two_to_six),
            (range(7, 13), fees.card_rate_seven_to_twelve),
        )
        for count in counts
    )
    return estimates

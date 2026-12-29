"""Server-side authoritative gold pricing engine (Decimal, purity/weight/making/tax/currency/timestamp)."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

# Non-IRT display rates are local fixtures, same as the existing frontend fixture.
FX_FIXTURES = {
    "IRT": {"code": "IRT", "rateFromIRT": Decimal("1"), "fixture": False, "label": "تومان"},
    "IRR": {"code": "IRR", "rateFromIRT": Decimal("10"), "fixture": False, "label": "ریال"},
    "USD": {"code": "USD", "rateFromIRT": Decimal("1") / Decimal("985000"), "fixture": True, "label": "USD"},
    "EUR": {"code": "EUR", "rateFromIRT": Decimal("1") / Decimal("1080000"), "fixture": True, "label": "EUR"},
    "AED": {"code": "AED", "rateFromIRT": Decimal("1") / Decimal("268000"), "fixture": True, "label": "AED"},
}


class PricingError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _d(value, field: str) -> Decimal:
    try:
        d = Decimal(str(value))
    except Exception as exc:  # noqa: BLE001
        raise PricingError("INVALID_NUMBER", f"{field} must be a number") from exc
    if not d.is_finite():
        raise PricingError("INVALID_NUMBER", f"{field} must be finite")
    return d


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_quote(
    *,
    weight_g,
    purity=750,
    making_charge_pct=None,
    tax_pct=None,
    rate_per_gram_irt=None,
    rate_timestamp=None,
    currency="IRT",
    fx_rates: dict | None = None,
    purity_base=750,
) -> dict:
    w = _d(weight_g, "weight_g")
    if w <= 0:
        raise PricingError("INVALID_WEIGHT", "weight_g must be greater than zero")
    purity_d = _d(purity, "purity")
    if purity_d <= 0 or purity_d > 1000:
        raise PricingError("INVALID_PURITY", "purity must be between 1 and 1000 (e.g. 750 for 18k)")
    fixture = DEFAULT_FIXTURE if rate_per_gram_irt is None else None
    rate = _d(rate_per_gram_irt if rate_per_gram_irt is not None else fixture["ratePerGramIRT"], "rate")
    if rate <= 0:
        raise PricingError("INVALID_RATE", "rate must be greater than zero")
    making = _d(making_charge_pct if making_charge_pct is not None else (fixture or DEFAULT_FIXTURE)["makingChargePct"], "making_charge_pct")
    tax = _d(tax_pct if tax_pct is not None else (fixture or DEFAULT_FIXTURE)["taxPct"], "tax_pct")
    if making < 0 or tax < 0 or making > 500 or tax > 100:
        raise PricingError("INVALID_PERCENT", "making/tax percentages are out of range")
    currency = (currency or "IRT").upper()
    rates = fx_rates or FX_FIXTURES
    if currency not in rates:
        raise PricingError("UNSUPPORTED_CURRENCY", f"currency {currency} is not supported")

    gold_value = _round(rate * w * (purity_d / Decimal(str(purity_base))))
    making_value = _round(Decimal(gold_value) * making / Decimal("100"))
    tax_base = gold_value + making_value
    tax_value = _round(Decimal(tax_base) * tax / Decimal("100"))
    total_irt = tax_base + tax_value
    fx = rates[currency]["rateFromIRT"]
    total_currency = (Decimal(total_irt) * Decimal(str(fx))).quantize(Decimal("0.01") if currency not in ("IRT", "IRR") else Decimal("1"), rounding=ROUND_HALF_UP)

    return {
        "weightG": float(w),
        "purity": int(purity_d) if purity_d == purity_d.to_integral_value() else float(purity_d),
        "purityBase": purity_base,
        "ratePerGramIRT": float(rate),
        "rateTimestamp": rate_timestamp or DEFAULT_FIXTURE["rateTimestamp"],
        "makingChargePct": float(making),
        "taxPct": float(tax),
        "goldValueIRT": gold_value,
        "makingChargeIRT": making_value,
        "taxIRT": tax_value,
        "totalIRT": total_irt,
        "currency": currency,
        "totalCurrency": float(total_currency) if currency not in ("IRT", "IRR") else int(total_currency),
        "fxRateFromIRT": float(fx),
        "fxFixture": bool(rates[currency].get("fixture", False)),
        "rateSource": (fixture or DEFAULT_FIXTURE)["source"],
        "formula": "gold = rate * weight * purity/750; making = gold * making%; tax = (gold + making) * tax%; total = gold + making + tax",
    }


DEFAULT_FIXTURE = {
    "ratePerGramIRT": 9_850_000,
    "rateTimestamp": "2026-12-25T08:30:00+03:30",
    "makingChargePct": 12,
    "taxPct": 9,
    "source": "local-fixture",
}

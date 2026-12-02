"""Transparent, framework-neutral ROI estimates for CodeImpact AI.

The model preserves the teammate prototype's arithmetic, but validates every input
and labels all benefits as assumptions. Monetary inputs are expressed in USD. A
caller may request INR output using an explicitly supplied USD-to-INR rate; no live
or historical exchange rate is claimed.
"""

from __future__ import annotations

import math
from types import MappingProxyType
from typing import Any, Mapping


ROI_DEFAULTS: Mapping[str, float] = MappingProxyType({
    "engineers": 20,
    "prs_per_engineer_month": 12,
    "loaded_hourly_cost": 40.0,
    "investigation_share": 0.30,
    "investigation_minutes": 25,
    "review_minutes": 20,
    "incident_rate_per_pr": 0.03,
    "incident_people": 3,
    "incident_hours_each": 6,
    "incident_business_cost": 300.0,
    "investigation_reduction": 0.35,
    "review_reduction": 0.10,
    "incident_reduction": 0.10,
    "infra_monthly": 0.0,
    "llm_cost_per_pr": 0.0,
    "setup_hours": 16,
    "maintenance_hours_month": 4,
    "productive_hours_per_fte_month": 140,
})

ROI_SCENARIOS = MappingProxyType(
    {"conservative": 0.5, "expected": 1.0, "optimistic": 1.5}
)
REDUCTION_KEYS = (
    "investigation_reduction",
    "review_reduction",
    "incident_reduction",
)

# Bounds are deliberately generous enough for enterprise what-if modelling while
# preventing invalid percentages, infinities, and accidental unbounded arithmetic.
_BOUNDS = {
    "engineers": (1.0, 100_000.0),
    "prs_per_engineer_month": (0.0, 1_000.0),
    "loaded_hourly_cost": (0.0, 1_000_000.0),
    "investigation_share": (0.0, 1.0),
    "investigation_minutes": (0.0, 1_440.0),
    "review_minutes": (0.0, 1_440.0),
    "incident_rate_per_pr": (0.0, 1.0),
    "incident_people": (0.0, 10_000.0),
    "incident_hours_each": (0.0, 8_760.0),
    "incident_business_cost": (0.0, 1_000_000_000.0),
    "investigation_reduction": (0.0, 1.0),
    "review_reduction": (0.0, 1.0),
    "incident_reduction": (0.0, 1.0),
    "infra_monthly": (0.0, 1_000_000_000.0),
    "llm_cost_per_pr": (0.0, 100_000.0),
    "setup_hours": (0.0, 1_000_000.0),
    "maintenance_hours_month": (0.0, 100_000.0),
    "productive_hours_per_fte_month": (1.0, 1_000.0),
}


def _validated_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number.")
    minimum, maximum = _BOUNDS[field]
    if not minimum <= number <= maximum:
        raise ValueError(f"{field} must be between {minimum:g} and {maximum:g}.")
    return number


def _parameters(values: Mapping[str, object] | None) -> dict[str, float]:
    if values is None:
        values = {}
    if not isinstance(values, Mapping):
        raise ValueError("ROI parameters must be a mapping.")
    unknown = sorted(set(values) - set(ROI_DEFAULTS))
    if unknown:
        raise ValueError(f"Unknown ROI parameters: {', '.join(unknown)}.")
    result = dict(ROI_DEFAULTS)
    for key, value in values.items():
        result[key] = _validated_number(value, key)
    return result


def _currency(currency: str, usd_to_inr: object) -> tuple[str, float]:
    if not isinstance(currency, str) or currency.upper() not in {"USD", "INR"}:
        raise ValueError("currency must be USD or INR.")
    code = currency.upper()
    if isinstance(usd_to_inr, bool) or not isinstance(usd_to_inr, (int, float)):
        raise ValueError("usd_to_inr must be a finite positive number.")
    rate = float(usd_to_inr)
    if not math.isfinite(rate) or not 0.01 <= rate <= 10_000.0:
        raise ValueError("usd_to_inr must be between 0.01 and 10000.")
    return code, rate


def calculate_roi(
    parameters: Mapping[str, object] | None = None,
    scenario: str = "expected",
    *,
    currency: str = "USD",
    usd_to_inr: float = 88.0,
) -> dict[str, Any]:
    """Calculate an illustrative monthly and first-year benefit estimate.

    Missing parameters use :data:`ROI_DEFAULTS`. ``ValueError`` is raised for
    unknown, non-finite, negative, or out-of-range values. Monetary inputs are USD;
    choosing INR converts monetary outputs at the caller-provided rate before
    presentation rounding.
    """

    if scenario not in ROI_SCENARIOS:
        raise ValueError("scenario must be conservative, expected, or optimistic.")
    output_currency, exchange_rate = _currency(currency, usd_to_inr)
    values = _parameters(parameters)
    scenario_scale = ROI_SCENARIOS[scenario]
    effective = dict(values)
    for key in REDUCTION_KEYS:
        effective[key] = max(0.0, min(0.9, values[key] * scenario_scale))

    prs = effective["engineers"] * effective["prs_per_engineer_month"]
    investigation_hours = (
        prs * effective["investigation_share"] * effective["investigation_minutes"] / 60.0
    )
    review_hours = prs * effective["review_minutes"] / 60.0
    incidents = prs * effective["incident_rate_per_pr"]
    incident_cost = (
        effective["incident_people"]
        * effective["incident_hours_each"]
        * effective["loaded_hourly_cost"]
        + effective["incident_business_cost"]
    )

    saved_investigation = investigation_hours * effective["investigation_reduction"]
    saved_review = review_hours * effective["review_reduction"]
    incidents_avoided = incidents * effective["incident_reduction"]
    hours_saved = (
        saved_investigation
        + saved_review
        + incidents_avoided * effective["incident_people"] * effective["incident_hours_each"]
    )

    money_time = (saved_investigation + saved_review) * effective["loaded_hourly_cost"]
    money_incidents = incidents_avoided * incident_cost
    benefit = money_time + money_incidents
    running_cost = (
        effective["infra_monthly"]
        + prs * effective["llm_cost_per_pr"]
        + effective["maintenance_hours_month"] * effective["loaded_hourly_cost"]
    )
    net = benefit - running_cost
    setup = effective["setup_hours"] * effective["loaded_hourly_cost"]
    payback = setup / net if net > 0 else None
    investment = running_cost * 12 + setup
    roi_year = (net * 12 - setup) / investment * 100 if investment > 0 else None

    raw_usd_money = {
        "benefit_month": benefit,
        "from_time": money_time,
        "from_incidents": money_incidents,
        "running_cost_month": running_cost,
        "net_month": net,
        "net_year": net * 12,
        "setup_cost": setup,
    }
    conversion = exchange_rate if output_currency == "INR" else 1.0
    money = {key: round(value * conversion) for key, value in raw_usd_money.items()}
    money.update(
        {
            "currency": output_currency,
            "base_currency": "USD",
            "usd_to_inr": exchange_rate,
            "payback_months": None if payback is None else round(payback, 1),
            "roi_year_pct": None if roi_year is None else round(roi_year),
        }
    )

    return {
        "classification": "illustrative_roi_estimate",
        "scenario": scenario,
        "parameters": values,
        "assumed_effects": {key: round(effective[key], 3) for key in REDUCTION_KEYS},
        "workforce": {
            "prs_per_month": round(prs),
            "hours_saved_month": round(hours_saved, 1),
            "fte_equivalent": round(hours_saved / effective["productive_hours_per_fte_month"], 2),
            "investigation_hours_saved": round(saved_investigation, 1),
            "review_hours_saved": round(saved_review, 1),
            "incidents_avoided_month": round(incidents_avoided, 2),
        },
        "money": money,
        "breakdown": [
            f"PRs/month = engineers {effective['engineers']:.0f} x {effective['prs_per_engineer_month']:.1f} = {prs:.0f}",
            f"Investigation hours = PRs x {effective['investigation_share']:.0%} x {effective['investigation_minutes']:.0f} min = {investigation_hours:.1f} h; assumed reduction {effective['investigation_reduction']:.0%}",
            f"Review hours = PRs x {effective['review_minutes']:.0f} min = {review_hours:.1f} h; assumed reduction {effective['review_reduction']:.0%}",
            f"Incidents = PRs x {effective['incident_rate_per_pr']:.3f} = {incidents:.1f}/month; assumed reduction {effective['incident_reduction']:.0%}",
            f"Running cost (USD) = infrastructure {effective['infra_monthly']:,.0f} + LLM {prs * effective['llm_cost_per_pr']:,.0f} + maintenance {effective['maintenance_hours_month']:.0f} h",
        ],
        "caveats": [
            "Effect sizes are assumptions, not measured CodeImpact outcomes; replace them with pilot data.",
            "Saved hours represent capacity, not headcount reduction.",
            "Incident and business-cost estimates depend on the organisation's own definitions.",
            "INR values are display conversions using the supplied USD-to-INR rate, not a live quote.",
        ],
    }


def calculate_roi_scenarios(
    parameters: Mapping[str, object] | None = None,
    *,
    currency: str = "USD",
    usd_to_inr: float = 88.0,
) -> dict[str, dict[str, Any]]:
    """Return conservative, expected, and optimistic estimates for one input set."""

    return {
        scenario: calculate_roi(
            parameters,
            scenario,
            currency=currency,
            usd_to_inr=usd_to_inr,
        )
        for scenario in ROI_SCENARIOS
    }

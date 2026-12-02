"""Tests for framework-neutral ROI estimates."""

import pytest

from codeimpact.roi import calculate_roi, calculate_roi_scenarios


def test_default_roi_regresses_to_prototype_arithmetic_and_is_labelled():
    result = calculate_roi()

    assert result["classification"] == "illustrative_roi_estimate"
    assert result["workforce"] == {
        "prs_per_month": 240,
        "hours_saved_month": 31.5,
        "fte_equivalent": 0.22,
        "investigation_hours_saved": 10.5,
        "review_hours_saved": 8.0,
        "incidents_avoided_month": 0.72,
    }
    assert result["money"]["net_year"] == 15_773
    assert result["money"]["roi_year_pct"] == 591
    assert all("assum" in text.lower() or "capacity" in text.lower() or "incident" in text.lower() or "INR" in text for text in result["caveats"])


def test_roi_scenarios_are_monotonic_and_apply_visible_effects():
    scenarios = calculate_roi_scenarios()

    assert scenarios["conservative"]["money"]["net_year"] < scenarios["expected"]["money"]["net_year"]
    assert scenarios["expected"]["money"]["net_year"] < scenarios["optimistic"]["money"]["net_year"]
    assert scenarios["conservative"]["assumed_effects"]["investigation_reduction"] == 0.175
    assert scenarios["optimistic"]["assumed_effects"]["investigation_reduction"] == 0.525


def test_zero_effects_produce_no_savings_and_zero_costs_are_well_defined():
    result = calculate_roi(
        {
            "investigation_reduction": 0,
            "review_reduction": 0,
            "incident_reduction": 0,
            "infra_monthly": 0,
            "llm_cost_per_pr": 0,
            "maintenance_hours_month": 0,
            "setup_hours": 0,
        }
    )

    assert result["workforce"]["hours_saved_month"] == 0
    assert result["money"]["net_month"] == 0
    assert result["money"]["payback_months"] is None
    assert result["money"]["roi_year_pct"] is None


def test_engineer_override_and_missing_optional_inputs_use_defaults():
    result = calculate_roi({"engineers": 40})

    assert result["workforce"]["prs_per_month"] == 480
    assert result["parameters"]["review_minutes"] == 20


def test_inr_output_uses_explicit_display_exchange_rate_without_changing_roi_ratio():
    usd = calculate_roi(currency="USD", usd_to_inr=80)
    inr = calculate_roi(currency="INR", usd_to_inr=80)

    assert inr["money"]["currency"] == "INR"
    assert inr["money"]["net_year"] == 1_261_824
    assert abs(inr["money"]["net_year"] / 80 - usd["money"]["net_year"]) < 0.5
    assert inr["money"]["roi_year_pct"] == usd["money"]["roi_year_pct"]
    assert inr["workforce"] == usd["workforce"]


def test_currency_conversion_uses_unrounded_usd_amounts():
    parameters = {
        "engineers": 1,
        "prs_per_engineer_month": 1,
        "loaded_hourly_cost": 1,
        "investigation_share": 1,
        "investigation_minutes": 1,
        "review_minutes": 0,
        "incident_rate_per_pr": 0,
        "investigation_reduction": 1,
        "review_reduction": 0,
        "incident_reduction": 0,
        "infra_monthly": 0,
        "llm_cost_per_pr": 0,
        "setup_hours": 0,
        "maintenance_hours_month": 0,
    }

    result = calculate_roi(parameters, currency="INR", usd_to_inr=80)

    assert result["money"]["benefit_month"] == 1
    assert result["money"]["net_year"] == 14


def test_zero_benefit_with_investment_has_negative_roi_and_no_payback():
    result = calculate_roi(
        {
            "investigation_reduction": 0,
            "review_reduction": 0,
            "incident_reduction": 0,
            "infra_monthly": 100,
            "maintenance_hours_month": 0,
            "setup_hours": 10,
        }
    )

    assert result["money"]["net_month"] == -100
    assert result["money"]["payback_months"] is None
    assert result["money"]["roi_year_pct"] == -100


def test_positive_benefit_with_zero_investment_has_no_finite_roi_ratio():
    result = calculate_roi(
        {
            "loaded_hourly_cost": 0,
            "incident_business_cost": 100,
            "infra_monthly": 0,
            "llm_cost_per_pr": 0,
            "maintenance_hours_month": 0,
            "setup_hours": 0,
        }
    )

    assert result["money"]["benefit_month"] > 0
    assert result["money"]["roi_year_pct"] is None


@pytest.mark.parametrize(
    "parameters, kwargs, message",
    [
        ({"unknown": 1}, {}, "Unknown ROI parameters"),
        ({"engineers": 0}, {}, "engineers"),
        ({"engineers": -1}, {}, "engineers"),
        ({"loaded_hourly_cost": -1}, {}, "loaded_hourly_cost"),
        ({"investigation_share": 1.01}, {}, "investigation_share"),
        ({"incident_rate_per_pr": float("inf")}, {}, "incident_rate_per_pr"),
        ({"review_minutes": float("nan")}, {}, "review_minutes"),
        ({"engineers": True}, {}, "engineers"),
        ({}, {"scenario": "bogus"}, "scenario"),
        ({}, {"currency": "EUR"}, "currency"),
        ({}, {"currency": "INR", "usd_to_inr": 0}, "usd_to_inr"),
    ],
)
def test_roi_rejects_invalid_negative_nonfinite_and_boundary_inputs(parameters, kwargs, message):
    with pytest.raises(ValueError, match=message):
        calculate_roi(parameters, **kwargs)

"""Tests for framework-neutral company-fit modelling."""

import pytest

from codeimpact.companies import COMPANY_PROFILES, calculate_company_fit, calculate_profile_fit


def ideal_attributes(**overrides):
    values = {
        "python_pct": 100,
        "jsts_pct": 0,
        "repo_files": 100,
        "host": "github",
        "compliance": "low",
        "layout": "single repo",
    }
    values.update(overrides)
    return values


def test_company_fit_preserves_prototype_scoring_and_exposes_assumptions():
    result = calculate_company_fit(ideal_attributes())

    assert result["overall"] == 100
    assert result["classification"] == "illustrative_fit_estimate"
    assert sum(item["weight"] for item in result["dimensions"]) == pytest.approx(1.0)
    assert result["assumptions"]["scale_reference_status"].startswith("prototype assumption")


def test_generic_profiles_produce_different_scores_without_named_company_claims():
    startup = calculate_profile_fit("startup")
    scaleup = calculate_profile_fit("scaleup")
    enterprise = calculate_profile_fit("enterprise")

    assert startup["fit"]["overall"] > enterprise["fit"]["overall"]
    assert {
        "startup": startup["fit"]["overall"],
        "scaleup": scaleup["fit"]["overall"],
        "enterprise": enterprise["fit"]["overall"],
    } == {"startup": 93, "scaleup": 77, "enterprise": 46}
    assert set(COMPANY_PROFILES) == {"startup", "scaleup", "enterprise"}


def test_company_formula_components_are_exact_before_display_rounding():
    result = calculate_company_fit(
        ideal_attributes(
            python_pct=40,
            jsts_pct=30,
            repo_files=2_148,
            host="gitlab",
            compliance="medium",
            layout="several repos",
        )
    )

    assert {item["name"]: item["score"] for item in result["dimensions"]} == {
        "Language coverage": 55,
        "Repository scale": 88,
        "CI / PR integration": 55,
        "Privacy (local model)": 90,
        "Repository layout": 75,
    }
    assert result["overall"] == 70


def test_public_company_profiles_cannot_be_mutated():
    with pytest.raises(TypeError):
        COMPANY_PROFILES["startup"]["attributes"]["python_pct"] = 0


@pytest.mark.parametrize(
    "attributes, message",
    [
        ({}, "Missing company-fit fields"),
        (ideal_attributes(repo_files=0), "repo_files"),
        (ideal_attributes(repo_files=-1), "repo_files"),
        (ideal_attributes(repo_files=1.5), "repo_files"),
        (ideal_attributes(python_pct=-1), "python_pct"),
        (ideal_attributes(python_pct=float("nan")), "python_pct"),
        (ideal_attributes(python_pct=80, jsts_pct=30), "cannot total"),
        (ideal_attributes(host="unknown"), "host"),
        (ideal_attributes(compliance="unknown"), "compliance"),
        (ideal_attributes(layout="unknown"), "layout"),
    ],
)
def test_company_fit_rejects_missing_invalid_and_boundary_inputs(attributes, message):
    with pytest.raises(ValueError, match=message):
        calculate_company_fit(attributes)


def test_company_fit_accepts_zero_language_percentages_and_maximum_boundaries():
    result = calculate_company_fit(
        ideal_attributes(python_pct=0, jsts_pct=0, repo_files=10_000_000, host="other")
    )

    assert result["inputs"]["python_pct"] == 0
    assert next(item for item in result["dimensions"] if item["name"] == "Language coverage")["score"] == 0
    assert 0 <= result["overall"] <= 100


def test_unknown_profile_is_rejected():
    with pytest.raises(ValueError, match="Unknown company profile"):
        calculate_profile_fit("google")

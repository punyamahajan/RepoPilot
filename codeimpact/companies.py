"""Framework-neutral company-fit modelling for CodeImpact AI.

The score is an illustrative suitability estimate, not an observed customer outcome.
Its inputs, weights, and assumptions are returned with every result so a future HTTP
adapter can present them without implying that CodeImpact measured an organisation.
"""

from __future__ import annotations

import math
from types import MappingProxyType
from typing import Any, Mapping


# The prototype used 537 files as its scale reference. The supplied project does not
# contain the experiment needed to reproduce that number, so it is deliberately
# classified as an assumption rather than a measured product limit.
SCALE_REFERENCE_FILES = 537

FIT_WEIGHTS = (
    ("Language coverage", "language", 0.30),
    ("Repository scale", "scale", 0.20),
    ("CI / PR integration", "host", 0.20),
    ("Privacy (local model)", "privacy", 0.15),
    ("Repository layout", "layout", 0.15),
)

_COMPANY_PROFILES: dict[str, dict[str, Any]] = {
    "startup": {
        "label": "Startup",
        "size": "10-50 engineers",
        "attributes": {
            "python_pct": 60,
            "jsts_pct": 35,
            "repo_files": 600,
            "host": "github",
            "compliance": "low",
            "layout": "single repo",
        },
    },
    "scaleup": {
        "label": "Mid-size / scale-up",
        "size": "100-500 engineers",
        "attributes": {
            "python_pct": 40,
            "jsts_pct": 35,
            "repo_files": 8000,
            "host": "github",
            "compliance": "medium",
            "layout": "several repos",
        },
    },
    "enterprise": {
        "label": "Enterprise",
        "size": "2,000+ engineers",
        "attributes": {
            "python_pct": 20,
            "jsts_pct": 20,
            "repo_files": 200000,
            "host": "gitlab",
            "compliance": "high",
            "layout": "monorepo",
        },
    },
}

# Configuration is process-wide and therefore immutable.  A caller cannot alter
# later calculations by mutating a profile returned from an API request or test.
COMPANY_PROFILES: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        key: MappingProxyType(
            {
                **definition,
                "attributes": MappingProxyType(dict(definition["attributes"])),
            }
        )
        for key, definition in _COMPANY_PROFILES.items()
    }
)

_REQUIRED_FIELDS = {
    "python_pct",
    "jsts_pct",
    "repo_files",
    "host",
    "compliance",
    "layout",
}
_HOST_SCORES = {"github": 100.0, "gitlab": 55.0, "bitbucket": 50.0, "other": 40.0}
_PRIVACY_SCORES = {"low": 100.0, "medium": 90.0, "high": 85.0}
_LAYOUT_SCORES = {"single repo": 100.0, "several repos": 75.0, "monorepo": 70.0}


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number.")
    return number


def _percentage(value: object, field: str) -> float:
    number = _finite_number(value, field)
    if not 0.0 <= number <= 100.0:
        raise ValueError(f"{field} must be between 0 and 100.")
    return number


def _choice(value: object, field: str, allowed: Mapping[str, float]) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be one of: {', '.join(allowed)}.")
    normalized = value.strip().lower()
    if normalized not in allowed:
        raise ValueError(f"{field} must be one of: {', '.join(allowed)}.")
    return normalized


def calculate_company_fit(attributes: Mapping[str, object]) -> dict[str, Any]:
    """Return a transparent 0-100 suitability estimate.

    ``ValueError`` is raised for missing fields, unknown categories, non-finite
    values, negative repository sizes, or language percentages above 100% in
    total. JavaScript/TypeScript receives half weight because the current graph
    support is pattern-based and has not been evaluated like Python AST support.
    """

    if not isinstance(attributes, Mapping):
        raise ValueError("Company-fit attributes must be a mapping.")
    missing = sorted(_REQUIRED_FIELDS - set(attributes))
    if missing:
        raise ValueError(f"Missing company-fit fields: {', '.join(missing)}.")

    python_pct = _percentage(attributes["python_pct"], "python_pct")
    jsts_pct = _percentage(attributes["jsts_pct"], "jsts_pct")
    if python_pct + jsts_pct > 100.0:
        raise ValueError("python_pct and jsts_pct cannot total more than 100.")

    repo_files_raw = attributes["repo_files"]
    if isinstance(repo_files_raw, bool) or not isinstance(repo_files_raw, int):
        raise ValueError("repo_files must be an integer.")
    if not 1 <= repo_files_raw <= 10_000_000:
        raise ValueError("repo_files must be between 1 and 10000000.")

    host = _choice(attributes["host"], "host", _HOST_SCORES)
    compliance = _choice(attributes["compliance"], "compliance", _PRIVACY_SCORES)
    layout = _choice(attributes["layout"], "layout", _LAYOUT_SCORES)

    language_score = min(100.0, python_pct + 0.5 * jsts_pct)
    if repo_files_raw <= SCALE_REFERENCE_FILES * 2:
        scale_score = 100.0
    else:
        scale_score = max(
            15.0,
            100.0 - 25.0 * math.sqrt(repo_files_raw / SCALE_REFERENCE_FILES) / 4.0,
        )
    scores = {
        "language": language_score,
        "scale": scale_score,
        "host": _HOST_SCORES[host],
        "privacy": _PRIVACY_SCORES[compliance],
        "layout": _LAYOUT_SCORES[layout],
    }
    dimensions = [
        {"name": name, "score": round(scores[key]), "weight": weight}
        for name, key, weight in FIT_WEIGHTS
    ]
    overall = round(sum(scores[key] * weight for _, key, weight in FIT_WEIGHTS))

    return {
        "classification": "illustrative_fit_estimate",
        "overall": overall,
        "dimensions": dimensions,
        "inputs": {
            "python_pct": python_pct,
            "jsts_pct": jsts_pct,
            "repo_files": repo_files_raw,
            "host": host,
            "compliance": compliance,
            "layout": layout,
        },
        "assumptions": {
            "jsts_weight": 0.5,
            "scale_reference_files": SCALE_REFERENCE_FILES,
            "scale_reference_status": "prototype assumption; not reproduced by supplied artifacts",
            "weights": {name: weight for name, _, weight in FIT_WEIGHTS},
        },
    }


def calculate_profile_fit(profile: str) -> dict[str, Any]:
    """Calculate fit for one generic profile from :data:`COMPANY_PROFILES`."""

    if not isinstance(profile, str) or profile not in COMPANY_PROFILES:
        raise ValueError(f"Unknown company profile: {profile!r}.")
    definition = COMPANY_PROFILES[profile]
    return {
        "profile": profile,
        "label": definition["label"],
        "size": definition["size"],
        "fit": calculate_company_fit(definition["attributes"]),
    }

"""Real service inventory and allowlisted-control tests."""

import os

import pytest

from codeimpact.operations import OperationalStore
from codeimpact.services import ServiceManager


@pytest.fixture
def services(tmp_path):
    store = OperationalStore(tmp_path / "state" / "operations.sqlite3")
    return ServiceManager(store, tmp_path / "state", flask_pid=os.getpid()), store


def test_inventory_reports_actual_in_process_and_persistent_components(services):
    manager, _ = services

    inventory = {item["id"]: item for item in manager.inventory()}

    assert inventory["flask"]["state"] == "running"
    assert inventory["flask"]["process_id"] == os.getpid()
    assert inventory["operational_database"]["health"] == "healthy"
    assert inventory["watchdog_worker"]["state"] == "stopped"
    assert inventory["backup"]["state"] == "on_demand"
    assert "fastapi" not in inventory


def test_health_check_is_real_and_audited(services):
    manager, store = services

    result = manager.operate("operational_database", "health_check", requested_by=None)

    assert result["status"] == "succeeded"
    assert result["result"]["health"] == "healthy"
    assert store.list_service_operations()[0]["operation"] == "health_check"


def test_unknown_or_unconfirmed_service_controls_are_rejected(services):
    manager, _ = services

    with pytest.raises(ValueError, match="Unknown service"):
        manager.operate("shell", "restart", requested_by=None, confirmed=True)
    with pytest.raises(ValueError, match="confirmation"):
        manager.operate("watchdog_worker", "restart", requested_by=None, confirmed=False)


def test_unconfigured_control_reports_limitation_not_fake_success(services):
    manager, store = services

    result = manager.operate(
        "watchdog_worker", "restart", requested_by=None, confirmed=True
    )

    assert result["status"] == "unavailable"
    assert result["supported"] is False
    assert "not configured" in result["detail"]
    assert store.list_service_operations()[0]["status"] == "unavailable"

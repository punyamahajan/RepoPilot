"""Browser-level verification of the unified dashboard and command centre.

Runs the real Flask application in a subprocess against a temporary state directory
(never the developer's live database) in the strictest configuration
(CODEIMPACT_AUTH_MODE=required), and drives it with Playwright Chromium.

Skipped automatically when Playwright or its Chromium build is not installed. To run:

    python -m pip install playwright
    python -m playwright install chromium
    python -m pytest -q tests/test_browser_responsive.py -s
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[1]
USERNAME = "browseradmin"
PASSWORD = "browser test password 123"
VIEWPORTS = {
    "phone-390": {"width": 390, "height": 844},
    "phone-430": {"width": 430, "height": 932},
    "tablet-768": {"width": 768, "height": 1024},
    "desktop-1280": {"width": 1280, "height": 800},
}
TABS = ["overview", "insights", "reports", "watchdog", "services", "alerts", "backup", "settings"]
SECTIONS = ["#qa", "#impact", "#eval", "#guardrails", "#commandCentre"]
OVERFLOW_JS = """() => {
  const doc = document.documentElement;
  const offenders = [];
  if (doc.scrollWidth > window.innerWidth + 1) {
    for (const node of document.querySelectorAll('body *')) {
      const box = node.getBoundingClientRect();
      if (box.width && box.right > window.innerWidth + 1 && getComputedStyle(node).position !== 'fixed') {
        let parent = node.parentElement, clipped = false;
        while (parent) {
          const style = getComputedStyle(parent);
          if (['auto', 'scroll', 'hidden', 'clip'].includes(style.overflowX)) { clipped = true; break; }
          parent = parent.parentElement;
        }
        if (!clipped) offenders.push(`${node.tagName.toLowerCase()}${node.id ? '#' + node.id : ''}.${[...node.classList].join('.')} right=${Math.round(box.right)}`);
      }
      if (offenders.length >= 8) break;
    }
  }
  return { scrollWidth: doc.scrollWidth, innerWidth: window.innerWidth, offenders };
}"""
CACHED_URLS_JS = """async () => {
  const urls = [];
  for (const key of await caches.keys()) for (const req of await (await caches.open(key)).keys()) urls.push(req.url);
  return urls;
}"""
REPORT = {
    "id": "browser-seeded-report", "created_at": "2026-12-01T10:00:00+00:00",
    "summary": "Seeded report for browser verification", "risk": "Medium", "repository": "demo",
    "changed_files": ["service.py"], "affected": [], "recommended_tests": [],
    "duration_seconds": 1.2, "coverage": {"files": 4}, "ai": {"status": "disabled", "findings": []},
}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    """Real application process; can be restarted as a new release on the same port/state."""

    def __init__(self, state: Path):
        self.state = state
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.process = None

    def start(self, release: str = "release-a") -> None:
        environment = {
            **os.environ,
            "CODEIMPACT_STATE_DIR": str(self.state),
            "CODEIMPACT_ADMIN_USERNAME": USERNAME,
            "CODEIMPACT_ADMIN_PASSWORD": PASSWORD,
            "CODEIMPACT_AUTH_MODE": "required",
            "CODEIMPACT_RELEASE": release,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        code = f"from dashboard.app import app; app.run(host='127.0.0.1', port={self.port}, threaded=True)"
        self.process = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=environment,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                urllib.request.urlopen(f"{self.base}/ready", timeout=1)
                return
            except Exception:
                if self.process.poll() is not None:
                    pytest.fail("Flask application exited during startup")
                time.sleep(0.5)
        pytest.fail("Flask application did not become ready")

    def stop(self) -> None:
        if self.process:
            self.process.terminate()
            self.process.wait(timeout=15)
            self.process = None

    def store(self):
        from codeimpact.operations import OperationalStore
        return OperationalStore(self.state / "operations.sqlite3")


@pytest.fixture(scope="module")
def app_server(tmp_path_factory):
    state = tmp_path_factory.mktemp("browser-state")
    (state / "reports").mkdir(parents=True)
    (state / "reports" / f"{REPORT['id']}.json").write_text(json.dumps(REPORT), encoding="utf-8")
    server = Server(state)
    server.start()
    yield server
    server.stop()


@pytest.fixture(scope="module")
def server(app_server):
    return app_server.base


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch()
        except Exception as exc:  # Chromium not installed / blocked
            pytest.skip(f"Chromium unavailable: {str(exc).splitlines()[0]}")
        yield instance
        instance.close()


def _sign_in(page, base):
    page.goto(f"{base}/#commandCentre", wait_until="networkidle")
    page.locator("#ccAuthDialog").wait_for(state="visible", timeout=15000)
    page.fill("#ccAuthForm input[name=username]", USERNAME)
    page.fill("#ccAuthForm input[name=password]", PASSWORD)
    page.click("#ccAuthForm button[type=submit]")
    # A restricted shell reloads after sign-in to render private content.
    page.wait_for_function("document.body.dataset.restricted === 'false'", timeout=20000)
    page.wait_for_function("document.querySelector('#ccIdentity').textContent.includes('browseradmin')", timeout=15000)
    page.wait_for_selector("[data-cc-pane=overview] .cc-card", timeout=15000)


def _assert_no_overflow(page, label):
    measured = page.evaluate(OVERFLOW_JS)
    assert measured["scrollWidth"] <= measured["innerWidth"] + 1, (label, measured)
    return measured


@pytest.mark.parametrize("name", list(VIEWPORTS))
def test_no_horizontal_overflow_on_any_command_centre_tab(server, browser, name):
    context = browser.new_context(viewport=VIEWPORTS[name])
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    _sign_in(page, server)

    results = {"initial": _assert_no_overflow(page, f"{name}:initial")}
    for section in SECTIONS:  # the entire existing dashboard, not only the command centre
        if page.locator(section).count():
            page.locator(section).scroll_into_view_if_needed()
            page.wait_for_timeout(100)
            results[section] = _assert_no_overflow(page, f"{name}:{section}")
    for tab in TABS:
        page.click(f"[data-cc-tab={tab}]")
        pane = page.locator(f"[data-cc-pane={tab}]")
        assert pane.is_visible(), tab
        page.wait_for_timeout(150)
        results[tab] = _assert_no_overflow(page, f"{name}:{tab}")
        assert "Loading" not in pane.inner_text()[:40] or tab == "insights", f"{tab} never left loading state"
    print(f"\n[{name}] " + json.dumps({k: (v["scrollWidth"], v["innerWidth"]) for k, v in results.items()}))
    assert not errors, errors
    context.close()


def test_navigation_links_reach_their_sections(server, browser):
    context = browser.new_context(viewport=VIEWPORTS["desktop-1280"])
    page = context.new_page()
    _sign_in(page, server)
    for link in page.locator("nav a[href^='#']").all():
        target = link.get_attribute("href")
        if not target or target == "#" or not page.locator(target).count():
            continue
        if not link.is_visible():
            continue
        link.click()
        page.wait_for_timeout(300)
        top = page.locator(target).bounding_box()["y"]
        assert -5 <= top < 800, (target, top)
    context.close()


def test_tabs_render_real_api_data(server, browser):
    context = browser.new_context(viewport=VIEWPORTS["phone-390"])
    page = context.new_page()
    _sign_in(page, server)
    page.click("[data-cc-tab=services]")
    assert page.locator("[data-cc-pane=services] .cc-row").count() >= 5
    assert "not configured on this host" in page.inner_text("[data-cc-pane=services]")
    page.click("[data-cc-tab=backup]")
    page.click("#ccCreateBackup")
    page.wait_for_selector("#ccBackups .cc-row", timeout=20000)
    assert "completed" in page.inner_text("#ccBackups").lower()
    page.locator("#ccBackups .cc-row button", has_text="Verify").first.click()
    page.wait_for_selector("#ccToast.visible", timeout=10000)
    assert "checksums" in page.inner_text("#ccToast")
    page.locator("#ccBackups .cc-row button", has_text="Test recovery").first.click()
    page.wait_for_function("document.querySelector('#ccToast').textContent.includes('restore test passed')", timeout=15000)
    page.click("[data-cc-tab=settings]")
    page.wait_for_selector("#ccUsers .cc-row", timeout=10000)
    assert USERNAME in page.inner_text("#ccUsers")
    page.click("[data-cc-tab=reports]")
    page.wait_for_selector("[data-cc-pane=reports] .cc-row", timeout=10000)
    assert REPORT["summary"] in page.inner_text("[data-cc-pane=reports]")
    with page.expect_popup() as popup:
        page.locator("[data-cc-pane=reports] a", has_text="Open report").first.click()
    assert REPORT["id"] in popup.value.content()
    context.close()


def test_watchdog_controls_and_alerts_work(app_server, server, browser):
    store = app_server.store()
    store.create_alert(severity="high", category="browser", title="Browser test alert", message="seeded", source="test")
    context = browser.new_context(viewport=VIEWPORTS["phone-390"])
    page = context.new_page()
    page.on("dialog", lambda dialog: dialog.accept())
    _sign_in(page, server)

    page.click("[data-cc-tab=watchdog]")
    page.fill("#ccTargetForm input[name=name]", "Browser target")
    page.fill("#ccTargetForm input[name=repository]", ".")
    page.click("#ccTargetForm button[type=submit]")
    row = page.locator("#ccTargets .cc-row", has_text="Browser target")
    row.wait_for(timeout=10000)
    row.locator("button", has_text="Pause").click()
    page.locator("#ccTargets .cc-row", has_text="Browser target").locator("button", has_text="Resume").wait_for(timeout=10000)
    assert store.list_monitoring_targets()[0]["enabled"] == 0
    page.locator("#ccTargets .cc-row", has_text="Browser target").locator("button", has_text="Resume").click()
    page.wait_for_function("() => [...document.querySelectorAll('#ccTargets button')].some(b => b.textContent === 'Pause')")
    page.locator("#ccTargets .cc-row", has_text="Browser target").locator("button", has_text="Remove").click()
    page.wait_for_function("() => !document.querySelector('#ccTargets').textContent.includes('Browser target')", timeout=10000)
    assert store.list_monitoring_targets() == []
    _assert_no_overflow(page, "watchdog after actions")

    page.click("[data-cc-tab=alerts]")
    alert_row = page.locator("[data-cc-pane=alerts] .cc-row", has_text="Browser test alert").last
    alert_row.wait_for(timeout=10000)
    assert "(" in page.inner_text("[data-cc-tab=alerts]")  # unread badge
    page.locator("[data-cc-pane=alerts] .cc-row", has_text="Browser test alert").first.locator("button", has_text="Mark read").click()
    page.locator("[data-cc-pane=alerts] .cc-row", has_text="Browser test alert").last.locator("button", has_text="Acknowledge").click()
    page.locator("[data-cc-pane=alerts] .cc-row", has_text="Browser test alert").last.locator("button", has_text="Resolve").click()
    page.wait_for_function("() => document.querySelector('[data-cc-pane=alerts]').textContent.includes('resolved')", timeout=10000)
    alert = next(a for a in store.list_alerts() if a["title"] == "Browser test alert")
    assert alert["acknowledged_at"] and alert["resolved_at"]
    context.close()


def test_csrf_actions_work_across_multiple_tabs(server, browser):
    context = browser.new_context(viewport=VIEWPORTS["phone-430"])
    first = context.new_page()
    _sign_in(first, server)
    second = context.new_page()  # same session; its start-up rotates the CSRF token
    second.goto(f"{server}/#commandCentre", wait_until="networkidle")
    second.wait_for_function("document.querySelector('#ccIdentity').textContent.includes('browseradmin')", timeout=15000)

    first.click("[data-cc-tab=backup]")
    first.click("#ccCreateBackup")
    first.wait_for_function("document.querySelector('#ccToast').textContent.includes('Backup created')", timeout=20000)
    # The original dashboard's own fetch() calls also carry the token (required mode).
    status = first.evaluate("""async () => (await fetch('/api/analyses', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: '{}'})).status""")
    assert status == 400  # passed auth + CSRF, rejected only by input validation
    context.close()


def test_responsive_table_and_chart_remain_usable_on_phone(server, browser):
    context = browser.new_context(viewport=VIEWPORTS["phone-390"])
    page = context.new_page()
    _sign_in(page, server)
    if page.locator(".table-wrap").count():
        page.locator(".table-wrap").first.scroll_into_view_if_needed()
        wrap = page.evaluate("() => { const w = document.querySelector('.table-wrap'); return {sw: w.scrollWidth, cw: w.clientWidth}; }")
        assert wrap["cw"] <= 390 and wrap["sw"] >= wrap["cw"]  # table scrolls inside its frame
        page.evaluate("document.querySelector('.table-wrap').scrollLeft = 10000")
        assert page.evaluate("document.querySelector('.table-wrap').scrollLeft") > 0 or wrap["sw"] == wrap["cw"]
    if page.locator("#motionOscilloscopeCanvas").count():
        box = page.locator("#motionOscilloscopeCanvas").bounding_box()
        assert box and 0 < box["width"] <= 390 and box["height"] > 0
    _assert_no_overflow(page, "table/chart")
    context.close()


def test_offline_shows_honest_fallback_and_caches_no_private_data(server, browser):
    context = browser.new_context(viewport=VIEWPORTS["phone-390"])
    page = context.new_page()
    _sign_in(page, server)
    page.evaluate("navigator.serviceWorker.ready")
    page.reload(wait_until="networkidle")  # page is now controlled by the worker
    for tab in TABS:  # generate private API traffic through the worker
        page.click(f"[data-cc-tab={tab}]")
    page.wait_for_timeout(500)
    cached = page.evaluate(CACHED_URLS_JS)
    assert cached and not any("/api/" in url for url in cached), cached
    assert not any(url.rstrip("/") == server or url.endswith("/#commandCentre") for url in cached), cached
    context.set_offline(True)
    page.goto(f"{server}/#commandCentre")
    assert "Live operational data is unavailable" in page.content()
    _assert_no_overflow(page, "offline")
    context.close()


def test_automated_installability_check(server, browser):
    """Chromium's own installability criteria. This is NOT a real Android install."""
    context = browser.new_context(viewport=VIEWPORTS["phone-390"])
    page = context.new_page()
    _sign_in(page, server)
    page.evaluate("navigator.serviceWorker.ready")
    page.reload(wait_until="networkidle")
    session = context.new_cdp_session(page)
    errors = session.send("Page.getInstallabilityErrors")["installabilityErrors"]
    manifest = session.send("Page.getAppManifest")
    print("\n[installability] errors:", errors, "manifest url:", manifest.get("url"))
    assert errors == [], errors
    context.close()


def test_stale_release_is_replaced_through_the_update_banner(app_server, browser):
    context = browser.new_context(viewport=VIEWPORTS["phone-390"])
    page = context.new_page()
    _sign_in(page, app_server.base)
    page.evaluate("navigator.serviceWorker.ready")
    page.reload(wait_until="networkidle")
    old_caches = page.evaluate("caches.keys()")

    app_server.stop()
    app_server.start(release="release-b")  # deployment of a new release
    page.evaluate("navigator.serviceWorker.getRegistration().then(r => r.update())")
    page.locator("#ccUpdate").wait_for(state="visible", timeout=20000)
    with page.expect_navigation(timeout=20000):
        page.click("#ccUpdateApply")
    page.wait_for_function("navigator.serviceWorker.controller !== null")
    new_caches = page.evaluate("caches.keys()")
    assert new_caches and set(new_caches).isdisjoint(old_caches), (old_caches, new_caches)
    context.close()

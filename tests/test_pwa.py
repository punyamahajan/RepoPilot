"""Installable-shell and offline-safety contract tests."""

from dashboard.app import app


def test_manifest_and_icon_are_served_from_primary_flask_application():
    client = app.test_client()
    manifest_response = client.get("/manifest.webmanifest")
    manifest = manifest_response.get_json()

    assert manifest_response.status_code == 200
    assert manifest["start_url"] == "/m"  # installed app opens the dedicated mobile page
    assert manifest["display"] == "standalone"
    assert manifest["scope"] == "/"
    assert manifest["icons"][0]["src"].startswith("/static/pwa/")
    assert client.get(manifest["icons"][0]["src"]).status_code == 200


def test_service_worker_never_caches_api_or_authenticated_responses():
    client = app.test_client()
    response = client.get("/service-worker.js")
    script = response.get_data(as_text=True)

    assert response.status_code == 200
    assert response.headers["Service-Worker-Allowed"] == "/"
    assert "url.pathname.startsWith('/api/')" in script
    assert "return fetch(request)" in script
    assert "cache.put(request" in script
    assert "response.headers.get('Cache-Control')" in script


def test_offline_fallback_explicitly_says_live_data_is_unavailable():
    response = app.test_client().get("/offline")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Live operational data is unavailable" in page
    assert "stale" in page.lower()


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG file"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def test_manifest_has_installable_raster_and_maskable_icons_that_really_exist():
    client = app.test_client()
    manifest = client.get("/manifest.webmanifest").get_json()
    icons = manifest["icons"]
    for icon in icons:
        assert "any" in icon["purpose"].split() or icon["purpose"] == "maskable"
        assert icon["purpose"] != "any maskable", "combined purposes render badly on Android"
    rasters = [icon for icon in icons if icon["type"] == "image/png"]
    sizes = {icon["sizes"] for icon in rasters if icon["purpose"] == "any"}
    assert {"192x192", "512x512"} <= sizes
    assert any(icon["purpose"] == "maskable" for icon in rasters)
    for icon in rasters:
        response = client.get(icon["src"])
        assert response.status_code == 200
        width, height = _png_size(response.data)
        assert f"{width}x{height}" == icon["sizes"]


def test_page_links_manifest_and_apple_touch_icon():
    client = app.test_client()
    page = client.get("/").get_data(as_text=True)
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert 'rel="apple-touch-icon"' in page
    assert client.get("/static/pwa/apple-touch-icon.png").status_code == 200


def test_service_worker_update_flow_is_user_controlled_and_versioned():
    script = app.test_client().get("/service-worker.js").get_data(as_text=True)
    install = script[script.index("addEventListener('install'"):script.index("addEventListener('message'")]
    assert "skipWaiting" not in install, "a new worker must not take over an open session silently"
    assert "event.data.type === 'SKIP_WAITING'" in script
    assert "codeimpact-static-v" in script
    assert "key.startsWith('codeimpact-static-')" in script  # old versions are deleted on activate


def test_service_worker_never_stores_navigations_or_api_and_falls_back_offline():
    script = app.test_client().get("/service-worker.js").get_data(as_text=True)
    navigate = script[script.index("request.mode === 'navigate'"):script.index("// Static shell")]
    api = script[script.index("url.pathname.startsWith('/api/')"):script.index("request.mode === 'navigate'")]
    assert "cache.put" not in navigate and "caches.match('/offline')" in navigate
    assert "cache" not in api.replace("never stored", "")
    assert "includes('no-store')" in script and "includes('private')" in script
    assert "'/offline'" in script


def test_private_api_responses_are_marked_no_store():
    response = app.test_client().get("/api/mobile/v1/overview")
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_readiness_endpoint_reports_real_checks():
    response = app.test_client().get("/ready")
    body = response.get_json()
    assert response.status_code in {200, 503}
    assert body["status"] in {"ready", "not_ready"}
    assert {check["name"] for check in body["checks"]} >= {"state_directory_writable", "operational_database"}
    assert response.headers["Cache-Control"] == "no-store"


def test_command_centre_markup_has_no_dead_tab_targets():
    import re
    page = app.test_client().get("/").get_data(as_text=True)
    tabs = set(re.findall(r'data-cc-tab="([a-z]+)"', page))
    panes = set(re.findall(r'data-cc-pane="([a-z]+)"', page))
    assert tabs and tabs == panes
    for element_id in ("ccToast", "ccUpdate", "ccUpdateApply", "ccUsers", "ccAudit", "ccUserForm",
                       "ccTargets", "ccJobs", "ccBackups", "ccAuthForm", "ccLogout"):
        assert f'id="{element_id}"' in page


def test_service_worker_cache_version_tracks_shell_content_and_release(monkeypatch):
    client = app.test_client()
    first = client.get("/service-worker.js").get_data(as_text=True)
    assert "const CACHE_VERSION = '2';" not in first  # replaced by a content hash
    assert "const CACHE_VERSION = '" in first
    monkeypatch.setenv("CODEIMPACT_RELEASE", "release-under-test")
    second = client.get("/service-worker.js").get_data(as_text=True)
    assert first != second  # a new release yields a byte-different worker -> update flow

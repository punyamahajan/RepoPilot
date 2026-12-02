"""Contract tests for the mobile companion page at /m and the switching between UIs."""

import re

from dashboard import security
from dashboard.app import app

LOCAL = {"REMOTE_ADDR": "127.0.0.1"}


def get(path):
    return app.test_client().get(path, environ_base=LOCAL)


def test_mobile_page_is_public_shell_without_private_data():
    assert security.classify("mobile_app", "GET") == security.PUBLIC
    html = get("/m").get_data(as_text=True)
    assert get("/m").status_code == 200
    assert "benchmark-matrix.csv" not in html and "rawData" not in html and "evaluation_analysis" not in html


def test_mobile_page_has_the_developer_companion_sections():
    html = get("/m").get_data(as_text=True)
    tabs = re.findall(r'data-tab="([a-z]+)"', html)
    screens = re.findall(r'data-screen="([a-z]+)"', html)
    assert tabs == screens == ["home", "analyses", "questions", "alerts", "more"]
    for element_id in ("mTitle", "mWho", "mRefresh", "mOffline", "mUpdate", "mUpdateApply", "mDetail", "mBack",
                       "mDetailBody", "mToast", "mSignIn", "mSignInForm", "mSignInError"):
        assert html.count(f'id="{element_id}"') == 1, element_id
    # Website-only tools are not on the phone: no repository Q&A form, impact form or ROI calculator.
    for absent in ('id="qa"', 'id="impact"', "ccRoiForm", "ccCompanyForm", "ccUserForm"):
        assert absent not in html


def test_mobile_script_renders_server_data_safely():
    script = get("/static/mobile.js").get_data(as_text=True)
    code = "\n".join(line for line in script.splitlines() if not line.strip().startswith("//"))
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code and "outerHTML" not in code
    assert "textContent" in code
    for endpoint in ("/overview", "/repositories", "/activity", "/analyses", "/questions", "/alerts", "/monitoring/targets"):
        assert endpoint in code, endpoint
    assert "history.pushState" in code and "popstate" in code  # phone Back button closes details
    assert "csrf_failed" in code and "X-CSRF-Token" in code


def test_mobile_page_is_phone_ready():
    html = get("/m").get_data(as_text=True)
    assert "viewport-fit=cover" in html and '<link rel="manifest" href="/manifest.webmanifest">' in html
    assert "fonts.googleapis.com" not in html
    css = get("/static/mobile.css").get_data(as_text=True)
    assert "env(safe-area-inset-bottom)" in css and "font-size: 16px" in css
    assert "repeat(5, minmax(0, 1fr))" in css and "min-height: 44px" in css


def test_full_site_switches_phones_to_mobile_page_unless_full_site_was_chosen():
    html = get("/").get_data(as_text=True)
    head = html[:html.index("</head>")]
    assert "matchMedia('(max-width: 768px)')" in head and "(display-mode: standalone)" in head
    assert "location.replace('/m')" in head and "localStorage.getItem('ci-ui') === 'full'" in head
    assert 'class="m-switch" href="/m"' in html
    dialog = html[html.index('id="ccAuthDialog"'):html.index("</dialog>")]
    assert 'class="cc-dialog-mobile" href="/m"' in dialog  # reachable while the sign-in dialog is open


def test_installed_app_opens_mobile_page_and_shell_is_cached_for_offline():
    client = app.test_client()
    assert client.get("/manifest.webmanifest").get_json()["start_url"] == "/m"
    worker = client.get("/service-worker.js").get_data(as_text=True)
    assert "'/static/mobile.css'" in worker and "'/static/mobile.js'" in worker


def test_mobile_files_are_part_of_the_pwa_release_hash():
    from dashboard import app as app_module
    names = {path.name for path in app_module._PWA_SHELL_FILES}
    assert {"mobile.html", "mobile.css", "mobile.js"} <= names

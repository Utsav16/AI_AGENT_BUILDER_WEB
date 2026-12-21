import pytest


def _browser_available() -> bool:
    try:
        from webpilot.browser.session import BrowserSession

        s = BrowserSession().start()
        s.close()
        return True
    except Exception:
        return False


_BROWSER = None


@pytest.fixture(scope="session")
def browser_ok():
    global _BROWSER
    if _BROWSER is None:
        _BROWSER = _browser_available()
    if not _BROWSER:
        pytest.skip("no Chromium-based browser available (run `playwright install chromium`)")
    return True

"""Test the preview with the dashboard server."""

from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import sync_playwright

from ewb_live import serve


@pytest.mark.e2e
def test_story_preview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	"""Check event navigation and the return path to the existing dashboard."""
	monkeypatch.setattr(serve, "RESULTS_DIR", str(tmp_path))
	with ThreadingHTTPServer(("127.0.0.1", 0), serve.DashboardHandler) as server, sync_playwright() as session:
		Thread(target=server.serve_forever, daemon=True).start()
		try:
			root = f"http://127.0.0.1:{server.server_port}/"
			browser = session.chromium.launch()
			page = browser.new_page()
			response = page.goto(root + "preview.html")
			assert response and response.ok
			assert page.get_by_text("Detector cells", exact=False).count() == 1
			assert page.locator("#preview-events").count() == 1
			page.wait_for_selector("#event-table tr[data-id]", timeout=10000)
			page.locator("#event-table tr[data-id=hw-iberia-0810]").click()
			assert "16.2%" in page.inner_text("#preview-detail")
			page.select_option("#preview-detail select", "24")
			assert "at 24 hours" in page.inner_text("#preview-detail p")
			page.get_by_role("link", name="Main dashboard").click()
			assert page.url == root
			assert page.locator("#preview-detail").count() == 0
			assert page.locator("#global-sec").count() == 1
			browser.close()
		finally:
			server.shutdown()

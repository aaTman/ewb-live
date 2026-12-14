"""Test the preview with the dashboard server."""

import json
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
	raw = tmp_path / "raw_exceedance"
	raw.mkdir()
	grid = {"nx": 360, "ny": 181, "lon0": 0, "lat0": 90, "step_lon": 1, "step_lat": -1}
	(raw / "index.json").write_text(json.dumps({"frames": ["2026081400", "2026081406"], "grid": grid}))
	event = json.loads((Path(serve.SAMPLE_DIR) / "events.json").read_text())[0]
	event.update(type="heat_wave", qualified_at="2026081200")
	(tmp_path / "global_timeline.json").write_text(json.dumps({"events": [event]}))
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
			page.wait_for_selector("#gm-boxes .gm-bbox", timeout=5000)
			assert page.locator("#preview-focus").is_visible()
			assert "16.2%" in page.inner_text("#preview-focus")
			assert "44.8 °C" in page.inner_text("#preview-focus")
			assert "Peak daily-mean" in page.inner_text("#preview-focus")
			assert page.get_attribute("#preview-world", "aria-pressed") == "true"
			world = page.locator(".gm-bbox").bounding_box()
			page.click("#preview-area")
			focused = page.locator(".gm-bbox").bounding_box()
			assert focused and world and focused["width"] > 2 * world["width"]
			page.click("#preview-world")
			assert page.locator(".gm-bbox").bounding_box() == world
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

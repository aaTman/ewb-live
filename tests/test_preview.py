"""Check that the public dashboard and preview share one app."""

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

from ewb_live.serve import DashboardHandler


def test_preview_route() -> None:
	"""Keep preview assets out of the original dashboard."""
	with ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler) as server:
		Thread(target=server.serve_forever, daemon=True).start()
		try:
			for path in ("/", "/index.html", "/preview.html?week=2026-W42"):
				client = HTTPConnection("127.0.0.1", server.server_port)
				client.request("GET", path)
				response = client.getresponse()
				assert response.status == 200
				html = response.read().decode()
				assert 'src="app.js?v=' in html
				assert 'src="mergedmap.js?v=' in html
				for asset in ("preview.js?v=", "preview.css?v=", 'content="noindex"'):
					assert (asset in html) == path.startswith("/preview.html")
				client.close()
		finally:
			server.shutdown()

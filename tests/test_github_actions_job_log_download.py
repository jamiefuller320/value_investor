"""Tests for GitHub Actions job log download (redirect + auth stripping)."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from value_investor.ops_monitor import (
    _github_actions_job_log_api_url,
    github_actions_job_log_text,
)


class _RedirectFixture:
    blob_authorization: str | None = "unset"
    api_port: int = 0
    blob_port: int = 0


def test_github_actions_job_log_text_redirect_strips_authorization(monkeypatch):
    """Bearer must not be sent to the Azure blob host after a 302 from the GitHub API."""
    fx = _RedirectFixture()

    class BlobHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args, **_kwargs) -> None:
            return

        def do_GET(self) -> None:
            fx.blob_authorization = self.headers.get("Authorization")
            body = b"##[error]Process completed with exit code 1.\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    blob_server = HTTPServer(("127.0.0.1", 0), BlobHandler)
    fx.blob_port = int(blob_server.server_address[1])
    blob_thread = threading.Thread(target=blob_server.serve_forever, daemon=True)
    blob_thread.start()

    blob_url = f"http://127.0.0.1:{fx.blob_port}/job-log.txt"

    class ApiHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args, **_kwargs) -> None:
            return

        def do_GET(self) -> None:
            auth = self.headers.get("Authorization")
            if not auth or not auth.startswith("Bearer "):
                self.send_error(401)
                return
            self.send_response(302)
            self.send_header("Location", blob_url)
            self.end_headers()

    api_server = HTTPServer(("127.0.0.1", 0), ApiHandler)
    fx.api_port = int(api_server.server_address[1])
    api_thread = threading.Thread(target=api_server.serve_forever, daemon=True)
    api_thread.start()

    def local_api_url(owner: str, name: str, job_id: int | str) -> str:
        return f"http://127.0.0.1:{fx.api_port}/repos/{owner}/{name}/actions/jobs/{job_id}/logs"

    monkeypatch.setattr(
        "value_investor.ops_monitor._github_actions_job_log_api_url",
        local_api_url,
    )

    try:
        text = github_actions_job_log_text(
            42,
            repo="owner/repo",
            token="test-token",
            max_bytes=10_000,
        )
    finally:
        api_server.shutdown()
        blob_server.shutdown()

    assert "exit code 1" in text
    assert fx.blob_authorization is None


def test_github_actions_job_log_api_url_shape():
    url = _github_actions_job_log_api_url("o", "r", 99)
    assert url.endswith("/repos/o/r/actions/jobs/99/logs")

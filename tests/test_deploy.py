"""Tests for what the deploy relies on: /healthz, no API docs, real client IPs, the deploy files."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import config, db, main
from fakes import ext, run

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"


def test_healthz():
    res = TestClient(main.app).get("/healthz")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "model": config.PRODUCTION_MODEL, "commit": main.COMMIT}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_no_auto_generated_api_docs(path):
    assert TestClient(main.app).get(path).status_code == 404


def test_rate_limit_counts_the_forwarded_visitor_ip_not_nginx(monkeypatch):
    """What uvicorn --proxy-headers --forwarded-allow-ips 127.0.0.1 does in production:
    requests arrive from nginx (127.0.0.1) carrying the visitor's IP in X-Forwarded-For."""
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 1)
    run(monkeypatch, ext(), ext())
    behind_nginx = TestClient(ProxyHeadersMiddleware(main.app, trusted_hosts="127.0.0.1"),
                              client=("127.0.0.1", 50000))

    def say(visitor_ip):
        behind_nginx.cookies.clear()  # each visitor has their own workspace cookie
        return behind_nginx.post("/api/chat", json={"message": "hi"},
                                 headers={"X-Forwarded-For": visitor_ip}).status_code

    assert say("203.0.113.7") == 200
    assert say("203.0.113.7") == 429   # same visitor: limited
    assert say("198.51.100.9") == 200  # another visitor: not limited by the first one


def test_forwarded_header_from_an_untrusted_host_is_ignored(monkeypatch):
    """Someone hitting uvicorn directly can't fake their IP to dodge the limit."""
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 1)
    run(monkeypatch, ext(), ext())
    direct = TestClient(ProxyHeadersMiddleware(main.app, trusted_hosts="127.0.0.1"),
                        client=("198.51.100.50", 50000))
    assert direct.post("/api/chat", json={"message": "hi"}, headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    direct.cookies.clear()
    assert direct.post("/api/chat", json={"message": "hi"}, headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 429


def test_one_workspace_is_limited_even_from_many_addresses(monkeypatch):
    """The limit also counts per workspace cookie, so rotating IPs doesn't dodge it."""
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 1)
    run(monkeypatch, ext(), ext())
    client = TestClient(ProxyHeadersMiddleware(main.app, trusted_hosts="127.0.0.1"), client=("127.0.0.1", 50000))
    first = client.post("/api/chat", json={"message": "hi"}, headers={"X-Forwarded-For": "203.0.113.1"})
    assert first.status_code == 200 and "qr_ws" in client.cookies
    assert client.post("/api/chat", json={"message": "hi"},
                       headers={"X-Forwarded-For": "203.0.113.2"}).status_code == 429


def test_rate_limit_is_shared_by_workers_through_the_database(monkeypatch):
    """Two app processes share one count: simulated by a fresh engine on the same database."""
    from app import limits
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 2)
    assert not limits.hit("ip:1.2.3.4")
    monkeypatch.setattr(db, "_engine", None)   # "another worker" opens its own connection pool
    assert not limits.hit("ip:1.2.3.4")
    assert limits.hit("ip:1.2.3.4")


def test_deploy_script_is_valid_bash():
    subprocess.run(["bash", "-n", str(DEPLOY / "deploy.sh")], check=True)


def test_deploy_files_agree_on_user_port_and_domain():
    unit = (DEPLOY / "quoterunner.service").read_text()
    site = (DEPLOY / "nginx-quoterunner.conf").read_text()
    assert "User=ram" in unit and "EnvironmentFile=/opt/quoterunner/.env" in unit
    assert "--proxy-headers --forwarded-allow-ips 127.0.0.1" in unit
    assert "--port 8000" in unit and "proxy_pass http://127.0.0.1:8000;" in site
    assert "server_name quoterunner.ramiyer.tech;" in site
    assert "X-Forwarded-For $remote_addr;" in site


def test_nginx_takes_the_visitor_ip_from_cloudflare_only_from_cloudflare():
    realip = (DEPLOY / "nginx-cloudflare-realip.conf").read_text()
    assert "real_ip_header CF-Connecting-IP;" in realip
    ranges = [line.split()[1].rstrip(";") for line in realip.splitlines() if line.startswith("set_real_ip_from")]
    assert "173.245.48.0/20" in ranges and "2400:cb00::/32" in ranges
    assert not any(r.startswith(("0.0.0.0", "::/0", "127.", "10.", "192.168.")) for r in ranges)


def test_database_defaults_to_the_data_folder_next_to_the_app():
    """On the server the app lives in /opt/quoterunner, so the database is /opt/quoterunner/data.
    Checked in a fresh process, since the fixtures above replace DB_PATH."""
    env = {k: v for k, v in os.environ.items() if k != "DB_PATH"}
    out = subprocess.run([sys.executable, "-c", "from app import config; print(config.DB_PATH)"],
                         cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout.strip()
    assert out == str(ROOT / "data" / "quoterunner.db")

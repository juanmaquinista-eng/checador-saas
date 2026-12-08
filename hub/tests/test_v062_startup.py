"""0.6.2: arranque rápido del servicio."""
import inspect
import json
from pathlib import Path

from app import server, service_control, tls, winsvc
from app.config import data_path

ROOT = Path(__file__).resolve().parents[1]


def test_no_reverse_dns_and_no_delayed_start():
    assert "getfqdn" not in inspect.getsource(tls)
    assert "delayed-auto" not in (ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
    assert "delayed-auto" not in inspect.getsource(service_control)
    assert "delayed-auto" not in inspect.getsource(winsvc)
    assert "compileall" in (ROOT / "windows" / "build.sh").read_text(encoding="utf-8")
    assert "timeout_graceful_shutdown=3" in inspect.getsource(server)


def test_local_ipv4_never_returns_loopback():
    assert all(not ip.startswith("127.") for ip in tls.local_ipv4())


def test_last_start_time_is_reported():
    server._write_runtime(8443, 8780, "x.crt", ready_seconds=4.2)
    assert json.loads(data_path("runtime/service.json").read_text(encoding="utf-8"))["ready_seconds"] == 4.2
    assert service_control.last_start_seconds() == 4.2

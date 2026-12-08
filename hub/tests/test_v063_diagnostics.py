"""0.6.3: diagnóstico para soporte y Administrador sin ejecutable propio."""
import zipfile
import io
from pathlib import Path

from app import diagnostics

ROOT = Path(__file__).resolve().parents[1]


def test_diagnostics_zip_has_sections_and_never_secrets(monkeypatch, tmp_path):
    data = tmp_path / "data"
    for folder in ("logs", "runtime", "config", "security"):
        (data / folder).mkdir(parents=True)
    (data / "logs" / "service.log").write_text("2026-11-29 [caneit-svc] Servicio iniciado.\n", encoding="utf-8")
    (data / "config" / "caneit.env").write_text("HTTPS_PORT=8443\n", encoding="utf-8")
    (data / "config" / "settings.key").write_text("no-debe-salir", encoding="utf-8")
    (data / "security" / "secret.key").write_text("no-debe-salir", encoding="utf-8")
    monkeypatch.setattr(diagnostics, "DATA_DIR", data)
    monkeypatch.setattr(diagnostics, "run", lambda args, **kw: "$ " + " ".join(args) + "\n")
    archive = zipfile.ZipFile(io.BytesIO(diagnostics.collect()))
    names = set(archive.namelist())
    assert {"resumen.txt", "servicios.txt", "prueba-de-arranque.txt", "eventos-servicios.txt", "antivirus.txt",
            "logs/service.log", "config/caneit.env"} <= names
    assert not any(n.endswith(".key") for n in names)
    assert b"no-debe-salir" not in b"".join(archive.read(n) for n in names)


def test_installer_registers_diagnostics_and_checks_antivirus():
    nsi = (ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
    assert "Diagnóstico de CANE-IT.lnk" in nsi and "Historial de protección" in nsi
    assert 'File "${STAGE}\\bin\\caneit-manager.exe"' not in nsi
    assert "caneit_diagnostico.pyw" in (ROOT / "windows" / "build.sh").read_text(encoding="utf-8")


def test_ansi_env_file_from_old_installers_is_read_and_repaired(tmp_path):
    """0.6.4: the installer wrote caneit.env in ANSI («demás» = 0xE1) and the service could not start."""
    import subprocess
    import sys
    data = tmp_path / "data"
    (data / "config").mkdir(parents=True)
    env = data / "config" / "caneit.env"
    env.write_bytes("# Valores de arranque. Todo lo demás se configura en el portal web.\r\nAPP_ENV=production\r\nHTTPS_PORT=9443\r\n".encode("cp1252"))
    code = "from app.config import settings; print(settings.https_port)"
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={"PATH": "", "CANEIT_DATA_DIR": str(data), "SECRET_KEY": "x" * 48})
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "9443"
    assert "demás" in env.read_text(encoding="utf-8")


def test_installer_writes_ascii_only():
    nsi = (ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
    for line in nsi.splitlines():
        if "FileWrite" in line:
            assert line.isascii() or "${" in line and line.replace("${PRODUCT}", "").isascii(), line


def test_installer_offers_install_update_repair_uninstall():
    """0.6.5: «Instalar» solo si no está instalado; si ya lo está, actualizar, reparar o desinstalar."""
    nsi = (ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
    assert "Page custom MaintenancePage MaintenancePageLeave" in nsi
    for text in ("EnableWindow $RadInstall 0", '"Reparar"', '"Desinstalar"', "WriteUninstaller \"$PLUGINSDIR",
                 "_?=$INSTDIR", '$Mode == "repair"'):
        assert text in nsi, text


def test_ui_stylesheet_is_loaded_everywhere_and_fields_do_not_stretch():
    static = ROOT / "app" / "static"
    from app.licensing import APP_VERSION
    for page in ("index.html", "setup.html", "manager.html"):
        html = (static / page).read_text(encoding="utf-8")
        assert f"/static/ui.css?v={APP_VERSION}" in html, page
    css = (static / "ui.css").read_text(encoding="utf-8")
    assert ".form-grid,.form-stack" in css and "align-items:start" in css
    import re
    assert not re.search(r"font-size:(9|10)px", (static / "styles.css").read_text(encoding="utf-8"))
    assert "vw" not in re.sub(r"min\([^)]*\)", "", css)

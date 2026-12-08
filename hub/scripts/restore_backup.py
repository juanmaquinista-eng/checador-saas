"""Restore a backup: stop the service, swap the files, start again.

* ``restore_backup.py <file.db>``  SQLite copy chosen in the panel (/api/admin/system/backups/<file>/restore).
* ``restore_backup.py --full``     complete backup already decrypted and verified in restore/staging
                                    (first-run wizard or the services manager, 0.7.2).

Started detached (outside the service's job), so stopping the service does not stop this script.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import winsvc  # noqa: E402
from app.backups import restore_sqlite  # noqa: E402
from app.config import data_path  # noqa: E402


def log(message: str) -> None:
    path = data_path("logs/update.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [restauración] {message}\n")


def _status(payload: dict) -> None:
    import json
    path = data_path("restore/last.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **payload}, ensure_ascii=False), encoding="utf-8")


def main(backup: str) -> int:
    try:
        winsvc.control(winsvc.API_SERVICE, "stop", timeout=60)
        if backup == "--full":
            from app.full_backup import apply_staged_restore
            result = apply_staged_restore()
            log(f"Respaldo completo del {result['restored_from']} (versión {result['app_version']}) restaurado; "
                f"lo anterior quedó en {result['previous']}.")
            _status({"ok": True, **result})
        else:
            target = restore_sqlite(Path(backup))
            log(f"Base {target} restaurada desde {Path(backup).name}.")
        code = 0
    except Exception as exc:
        log(f"Falló la restauración: {exc}")
        if backup == "--full":
            _status({"ok": False, "error": str(exc)[:400]})
        code = 1
    try:
        winsvc.control(winsvc.API_SERVICE, "start", timeout=60)
    except Exception as exc:
        log(f"No se pudo iniciar el servicio: {exc}")
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

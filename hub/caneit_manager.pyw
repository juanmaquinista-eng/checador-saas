"""Administrador de servicios CANE-IT (windowless, started from the Start menu, desktop or tray icon).

Administrator rights are requested BEFORE importing the application: loading the
configuration reads files that only administrators can open, so a normal-user
process must not get that far (0.6.3-0.6.5 closed silently right there).
"""
import os
import sys


def _message(text: str) -> None:
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, text, "Administrador de servicios CANE-IT", 0x10)


def _relaunched_as_admin() -> bool:
    if os.name != "nt" or "--print-url" in sys.argv:
        return False
    import ctypes
    if ctypes.windll.shell32.IsUserAnAdmin():
        return False
    script = os.path.abspath(sys.argv[0])
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'-E -s "{script}"',
                                                 os.path.dirname(script), 1)
    if result <= 32 and result != 5:  # 5: the user answered «No» on the UAC prompt
        _message(f"No se pudieron pedir permisos de administrador (código {result}).")
    return True


if not _relaunched_as_admin():
    try:
        from app.manager import main
    except Exception:
        import traceback
        detail = traceback.format_exc()
        target = os.path.join(os.environ.get("TEMP", "."), "caneit-manager.log")
        try:
            with open(target, "a", encoding="utf-8") as stream:
                stream.write(detail + "\n")
        except OSError:
            pass
        if os.name == "nt":
            _message("El Administrador de servicios no pudo cargar.\n\n" + detail.strip().splitlines()[-1][:300]
                     + f"\n\nDetalle guardado en:\n{target}")
        raise
    main()

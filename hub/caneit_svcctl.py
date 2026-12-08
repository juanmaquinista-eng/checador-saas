"""Service control used by the installer and the tray icon: caneit_svcctl.py start|stop|restart <service>."""
import sys

from app.winsvc import main

sys.exit(main(sys.argv))

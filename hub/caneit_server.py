"""Windows service entry point (started by bin\\caneit-svc.exe, no console window)."""
import sys

from app.server import main

sys.exit(main())

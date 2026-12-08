#!/usr/bin/env bash
# Builds CANE-IT-AttendanceHub-Setup-<version>.exe on Linux (makensis + mingw-w64 + pip).
# Usage: windows/build.sh <python-nupkg-tools-dir> <wheels-dir> <out-dir>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$HERE")"
PYDIR="$1"; WHEELS="$2"; OUT="$3"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION.txt")"
STAGE="$(mktemp -d)"
mkdir -p "$STAGE/app" "$STAGE/bin" "$OUT"
# runtime: CPython for Windows (nuget package "python") + win_amd64 wheels
cp -r "$PYDIR" "$STAGE/runtime"
rm -rf "$STAGE/runtime/include" "$STAGE/runtime/libs" "$STAGE/runtime/Lib/test" "$STAGE/runtime/Lib/idlelib" \
       "$STAGE/runtime/Lib/tkinter" "$STAGE/runtime/Lib/turtledemo" "$STAGE/runtime/Lib/ensurepip" \
       "$STAGE/runtime/Lib/site-packages/"pip* "$STAGE/runtime/DLLs/"_tkinter.pyd "$STAGE/runtime/DLLs/"tcl* "$STAGE/runtime/DLLs/"tk*
for w in "$WHEELS"/*.whl; do
  [ -e "$w" ] || continue
  case "$(basename "$w")" in pywin32*|python_xlib*|pytest*|pluggy*|iniconfig*|packaging*|pygments*) continue;; esac
  unzip -qo "$w" -d "$STAGE/runtime/Lib/site-packages"
done
cp "$STAGE/runtime/python.exe" "$STAGE/runtime/caneit-hub.exe"
cp "$STAGE/runtime/pythonw.exe" "$STAGE/runtime/caneit-tray.exe"
# app code (no tests, no vendor license server, no dev files)
cp -r "$ROOT/app" "$STAGE/app/app"
mkdir -p "$STAGE/app/scripts"
cp "$ROOT/scripts/db_tool.py" "$ROOT/scripts/update_guard.py" "$ROOT/scripts/restore_backup.py" "$STAGE/app/scripts/"
cp "$ROOT/caneit_server.py" "$ROOT/caneit_tray.pyw" "$ROOT/caneit_svcctl.py" "$ROOT/caneit_manager.pyw" "$ROOT/caneit_diagnostico.pyw" "$ROOT/VERSION.txt" "$STAGE/app/"
find "$STAGE" -name __pycache__ -prune -exec rm -rf {} +
# Precompile bytecode (same Python 3.13 magic). Without it every start, and every
# tray/manager launch by a normal user, recompiles the whole library.
"${HOST_PYTHON:-python3}" -c 'import sys; assert sys.version_info[:2] == (3, 13), sys.version'
"${HOST_PYTHON:-python3}" -m compileall -q -j0 --invalidation-mode unchecked-hash "$STAGE/runtime/Lib" "$STAGE/app" >/dev/null || true
# native service host
( cd "$HERE/svchost" && x86_64-w64-mingw32-windres caneit-svc.rc -O coff -o "$STAGE/svc.res" )
x86_64-w64-mingw32-gcc -municode -O2 -Wall -static -o "$STAGE/bin/caneit-svc.exe" "$HERE/svchost/caneit-svc.c" "$STAGE/svc.res"
rm -f "$STAGE/svc.res"
# PDF guide
node "$HERE/guia/pdf.js" "$HERE/guia/guia.html" "$STAGE/Guia-de-instalacion.pdf"
cp "$STAGE/Guia-de-instalacion.pdf" "$OUT/Guia-de-instalacion-$VERSION.pdf"
( cd "$HERE" && makensis -V2 -DVERSION="$VERSION" -DSTAGE="$STAGE" -DOUTFILE="$OUT/CANE-IT-AttendanceHub-Setup-$VERSION.exe" installer.nsi )
sha256sum "$OUT/CANE-IT-AttendanceHub-Setup-$VERSION.exe"
echo "stage: $STAGE"

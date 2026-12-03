#!/usr/bin/env bash
# Report whether this machine has what the rebuild needs. Exit 0 when every
# required item is present. Nothing is installed or changed.
fail=0
ok()   { printf 'ok       %s\n' "$*"; }
miss() { printf 'MISSING  %s\n' "$*"; fail=1; }
note() { printf 'note     %s\n' "$*"; }

if command -v python3 >/dev/null 2>&1; then
    v=$(python3 -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')
    if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
        ok "python3 $v"
    else
        miss "python3 $v is too old; 3.10 or newer is needed (3.14 is what the project was built with)"
    fi
    python3 -m venv --help >/dev/null 2>&1 && ok "python3 venv module" \
        || miss "python3 venv module (Debian/Ubuntu: package python3-venv)"
else
    miss "python3"
fi

command -v git >/dev/null 2>&1 && ok "git $(git --version | awk '{print $3}')" || miss "git"

if command -v iio_info >/dev/null 2>&1; then
    lv=$(iio_info --version 2>&1 | sed -n 's/^Libiio version: \([0-9.]*\).*/\1/p' | head -1)
    case "$lv" in
        0.*) ok "libiio $lv with iio_info/iio_attr (the 0.x API, which pylibiio 0.25 matches)" ;;
        1.*) miss "libiio $lv is the 1.x API; the project pins pylibiio 0.25 for libiio 0.x (see troubleshooting.md, 'pylibiio')" ;;
        *)   note "could not read the libiio version from iio_info --version" ;;
    esac
    command -v iio_attr >/dev/null 2>&1 && ok "iio_attr" || miss "iio_attr (Debian/Ubuntu: package libiio-utils)"
else
    miss "libiio and its tools (Debian/Ubuntu: packages libiio0 libiio-utils; needs the machine owner's sudo)"
fi
python3 - <<'PY' 2>/dev/null && ok "libiio shared library is loadable" || miss "libiio shared library (libiio.so.0) not found by the dynamic loader"
import ctypes, ctypes.util, sys
name = ctypes.util.find_library("iio")
sys.exit(0 if name and ctypes.CDLL(name) else 1)
PY

if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    ok "desktop session (DISPLAY=${DISPLAY:-} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-})"
else
    note "no desktop session: the GUI can still be checked with QT_QPA_PLATFORM=offscreen, but not watched"
fi

if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
    note "passwordless sudo is available (not needed unless libiio is missing)"
else
    note "no passwordless sudo (fine: nothing in the rebuild needs root when libiio is installed)"
fi

command -v strace >/dev/null 2>&1 && ok "strace (used by the optional connection check in step 10)" \
    || note "strace not installed: step 10's connection trace is skipped; use its grep check instead"

echo
echo "Facts for PROMPT.md (step 2):"
echo "  date:     $(date +%Y-%m-%d)"
echo "  OS:       $( (. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME") || uname -sr)"
echo "  Python:   $(python3 --version 2>&1)"
echo "  CPU/RAM:  $(nproc 2>/dev/null || echo '?') cores, $(free -h 2>/dev/null | awk '/^Mem:/{print $2}') RAM"
echo "  desktop:  ${XDG_CURRENT_DESKTOP:-none} ${XDG_SESSION_TYPE:-}"
echo "  libiio:   ${lv:-unknown}"
echo
[ "$fail" -eq 0 ] && echo "RESULT: ready" || echo "RESULT: not ready, see MISSING lines"
exit "$fail"

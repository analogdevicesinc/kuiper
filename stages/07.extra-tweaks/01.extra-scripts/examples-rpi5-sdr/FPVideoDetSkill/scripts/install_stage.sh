#!/usr/bin/env bash
# Copy one stage of the reference implementation into a project directory.
#
#   install_stage.sh <stage> [project-dir]      (project-dir defaults to .)
#
# Stages, in build order:
#   base        requirements, .gitignore
#   foundation  radio layer, shared types, channel table, video probe
#   demod       video demodulator + its tests
#   synth       signal simulator + its tests
#   scanner     sweep, detection, classification + their tests
#   app         session logic, command line, reports, launcher + tests
#   gui         desktop application + its tests
#   docs        README.md
#   all         everything above
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
src="$here/project"
stage="${1:-}"
dest="${2:-.}"
[ -n "$stage" ] || { sed -n '2,16p' "${BASH_SOURCE[0]}"; exit 2; }
[ -d "$src/fpvscan" ] || { echo "reference implementation not found at $src" >&2; exit 1; }
mkdir -p "$dest"

put() {   # put <relative path>...   (files or directories, relative to the project root)
    for rel in "$@"; do
        [ -e "$src/$rel" ] || { echo "missing in the skill: $rel" >&2; exit 1; }
        mkdir -p "$dest/$(dirname "$rel")"
        cp -r "$src/$rel" "$dest/$(dirname "$rel")/"
        echo "  $rel"
    done
}

install() {
    case "$1" in
        base)       put requirements.txt requirements-lock.txt
                    # stored under another name so it does not act as a .gitignore inside the skill
                    [ -e "$dest/.gitignore" ] || cp "$src/gitignore.template" "$dest/.gitignore"
                    echo "  .gitignore" ;;
        foundation) put fpvscan/__init__.py fpvscan/types.py fpvscan/channels.py fpvscan/radio.py fpvscan/probe.py ;;
        demod)      put fpvscan/demod tests/test_demod_synthetic.py tests/test_demod_real.py tests/test_site_recordings.py ;;
        synth)      put fpvscan/synth tests/test_synth_video.py tests/test_synth_radio.py tests/test_synth_real.py ;;
        scanner)    put fpvscan/scan.py fpvscan/detect.py fpvscan/classify.py \
                        tests/test_scan.py tests/test_scan_fakes.py tests/test_detect.py \
                        tests/test_classify.py tests/test_probe.py ;;
        app)        put fpvscan/session.py fpvscan/cli.py fpvscan/__main__.py fpvscan/report.py \
                        fpvscan/plotstyle.py fpvscan.sh tests/test_core.py tests/test_pipeline.py
                    chmod +x "$dest/fpvscan.sh" ;;
        gui)        put fpvscan/gui.py tests/test_gui.py ;;
        docs)       put README.md ;;
        all)        for s in base foundation demod synth scanner app gui docs; do install "$s"; done ;;
        *)          echo "unknown stage: $1" >&2; exit 2 ;;
    esac
}

echo "installing stage '$stage' into $dest"
install "$stage"

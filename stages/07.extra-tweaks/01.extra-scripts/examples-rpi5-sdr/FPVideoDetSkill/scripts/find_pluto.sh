#!/usr/bin/env bash
# Locate the ADALM-Pluto and check it can reach the 5.8 GHz FPV band.
#
#   find_pluto.sh [uri]        uri defaults to ip:192.168.2.1 (the Pluto's factory address)
#
# Only the USB bus is enumerated and only the address you give is opened.
# Do not use `iio_info -s` or `iio_info -S` without a backend here: those scan
# the network too, and libiio opens a connection to every IIO device it finds
# there to read its identity.
uri="${1:-ip:192.168.2.1}"

echo "== USB bus =="
usb_line=$(iio_info -S usb 2>&1 | grep -i 'pluto' | head -1)
if [ -n "$usb_line" ]; then
    usb_uri=$(printf '%s\n' "$usb_line" | sed -n 's/.*\[\(usb:[0-9.]*\)\].*/\1/p')
    echo "Pluto on USB at ${usb_uri:-?}"
else
    usb_uri=""
    echo "no Pluto found on USB (unplugged, no udev permission, or a Pluto reached only over the network)"
fi

echo "== $uri =="
model=$(timeout 15 iio_attr -u "$uri" -C hw_model 2>/dev/null | sed -n 's/^hw_model: //p')
if [ -z "$model" ] && [ -n "$usb_uri" ] && [ "$uri" != "$usb_uri" ]; then
    echo "nothing answered at $uri; trying $usb_uri"
    uri="$usb_uri"
    model=$(timeout 15 iio_attr -u "$uri" -C hw_model 2>/dev/null | sed -n 's/^hw_model: //p')
fi
if [ -z "$model" ]; then
    echo "RESULT: no Pluto reachable. See troubleshooting.md, 'Pluto not found'."
    exit 1
fi
case "$model" in
    *Pluto*) ;;
    *) echo "RESULT: $uri answers but is not a Pluto (hw_model: $model). Do not use it."; exit 1 ;;
esac
fw=$(timeout 15 iio_attr -u "$uri" -C fw_version 2>/dev/null | sed -n 's/^fw_version: //p')
range=$(timeout 15 iio_attr -u "$uri" -c ad9361-phy altvoltage0 frequency_available 2>/dev/null | tail -1)
hi=$(printf '%s\n' "$range" | tr -d '[]' | awk '{print $3}')
echo "model:      $model"
echo "firmware:   ${fw:-unknown}"
echo "RX LO range: $range"
if [ -n "$hi" ] && [ "$hi" -ge 5975000000 ] 2>/dev/null; then
    echo "RESULT: use --uri $uri   (tunes to ${hi} Hz: the 5.8 GHz band is reachable)"
    exit 0
fi
echo "RESULT: $uri is a Pluto but tunes only to ${hi:-?} Hz. The 5.8 GHz band needs the AD9361 tuning"
echo "        range; see troubleshooting.md, 'Pluto tunes only to 3.8 GHz'. The 1.2 and 2.4 GHz bands still work."
exit 3

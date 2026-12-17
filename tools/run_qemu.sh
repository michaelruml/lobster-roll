#!/usr/bin/env bash
# Run the Robolobster firmware (the `uart` build profile) in Espressif QEMU, with UART0 on a TCP port.
#
#   tools/run_qemu.sh             build, merge the flash image, start QEMU, wait for the port
#   tools/run_qemu.sh --no-build  start the image already in firmware/build-uart/
#   tools/run_qemu.sh --stop      stop the QEMU this script started
#
# QEMU runs in the background; the script returns once the port accepts connections and the
# firmware has sent its `boot` event. Then:
#
#   ROBOLOBSTER_URL=socket://localhost:5555 python -m unittest discover -s tests -p "test_*conformance*.py"
#
# Needs ESP-IDF (idf.py on PATH, or IDF_PATH set; the script loads export.sh itself) and Espressif's
# QEMU (`python "$IDF_PATH/tools/idf_tools.py" install qemu-xtensa`). QEMU emulates the S3's CPU,
# UART and timers, but no USB and no GPIO, so only the `uart` build runs here. See firmware/README.md.
#
# Environment: QEMU_PORT (default 5555), QEMU_WAIT_S (seconds to wait for the port and for the boot,
# default 30 each).
#
# Run it on Linux. On macOS QEMU's timers fire only to the millisecond, so the firmware's 250 us
# step timer runs at about a fifth of its rate there: every move falls behind its plan and ends in
# the firmware's TIMEOUT fault, and the motion tests fail. Everything else passes on a Mac too.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
FIRMWARE=$REPO/firmware
BUILD=$FIRMWARE/build-uart
PORT=${QEMU_PORT:-5555}
WAIT_S=${QEMU_WAIT_S:-30}
PIDFILE=$BUILD/qemu.pid
LOG=$BUILD/qemu.log

stop() {
    if [[ -f $PIDFILE ]]; then
        kill "$(cat "$PIDFILE")" 2>/dev/null || true
        rm -f "$PIDFILE"
    fi
}

port_open() {
    (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null
}

build=1
case "${1:-}" in
    --stop) stop; exit 0 ;;
    --no-build) build=0 ;;
    "") ;;
    *) echo "usage: $0 [--no-build | --stop]" >&2; exit 2 ;;
esac

# ESP-IDF's environment, unless the caller has loaded it already.
if ! command -v idf.py > /dev/null; then
    : "${IDF_PATH:?ESP-IDF not found: load export.sh or set IDF_PATH}"
    # shellcheck disable=SC1091
    . "$IDF_PATH/export.sh" > /dev/null
fi
command -v qemu-system-xtensa > /dev/null || {
    echo "qemu-system-xtensa not found: python \"\$IDF_PATH/tools/idf_tools.py\" install qemu-xtensa" >&2
    exit 1
}

cd "$FIRMWARE"
if (( build )); then
    # idf.py applies the profile files only when it creates build-uart/sdkconfig: after a profile
    # change, start that file afresh.
    if [[ -f $BUILD/sdkconfig && ( sdkconfig.defaults -nt $BUILD/sdkconfig || sdkconfig.uart -nt $BUILD/sdkconfig ) ]]; then
        rm "$BUILD/sdkconfig"
    fi
    idf.py -B build-uart -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.uart" build
fi

# One 4 MB flash image (bootloader, partition table, app at their offsets), as QEMU's SPI flash.
(cd "$BUILD" && esptool.py --chip esp32s3 merge_bin --fill-flash-size 4MB -o flash.bin @flash_args)

stop # a QEMU left over from an earlier run would hold the port
if port_open; then
    echo "port $PORT is already in use" >&2
    exit 1
fi

# The QEMU monitor goes to the log (stdin is /dev/null); the firmware's UART0 is the TCP port.
# nowait: the firmware boots at once, and lines it writes while no host is connected are dropped.
# QEMU runs in real time (no -icount): the firmware's clocks follow the host's.
qemu-system-xtensa -machine esp32s3 -nographic \
    -drive file="$BUILD/flash.bin",if=mtd,format=raw \
    -serial "tcp::$PORT,server,nowait" \
    < /dev/null > "$LOG" 2>&1 &
echo $! > "$PIDFILE"

fail() {
    echo "$1" >&2
    cat "$LOG" >&2
    stop
    exit 1
}

# Connect as soon as the port opens and stay connected, silent, until the firmware has booted, so
# the caller starts on a running firmware that has seen no input during its boot. (Input during a
# slow emulated boot can crash it: the ROM's flash-boot watchdog raises its interrupt before ESP-IDF
# has set up the task watchdog that takes it over, and the firmware reboots in a loop. Seen under
# QEMU's -icount; real boards never see it.)
connected=0
for (( i = 0; i < WAIT_S * 10; i++ )); do
    kill -0 "$(cat "$PIDFILE")" 2>/dev/null || fail "QEMU exited:"
    if exec 3<>"/dev/tcp/127.0.0.1/$PORT"; then
        connected=1
        break
    fi 2>/dev/null
    sleep 0.1
done
(( connected )) || fail "QEMU's port $PORT did not open within $WAIT_S s"

# Then wait for the `boot` event. Should it have gone out before the connection (nobody listening,
# so QEMU dropped it), a ping after 5 s finds a firmware that is up.
ready=0
pinged=0
deadline=$(( SECONDS + WAIT_S ))
while (( SECONDS < deadline )); do
    if IFS= read -r -t 1 line <&3; then
        case $line in
            *'"ev":"boot"'* | *'"ok":true'*) ready=1; break ;;
        esac
    elif (( ! pinged && SECONDS + WAIT_S - 5 >= deadline )); then
        printf '{"id":1,"cmd":"ping"}\n' >&3
        pinged=1
    fi
done
exec 3>&-
(( ready )) || fail "the firmware did not boot within $WAIT_S s"

echo "QEMU (pid $(cat "$PIDFILE")) runs the firmware; its UART0 is socket://localhost:$PORT"
echo "log: $LOG; stop it with: $0 --stop"

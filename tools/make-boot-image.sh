#!/bin/bash
# Package a temporary SURYA image on macOS, Linux or Windows with Git Bash.
# Needs Python 3 and the bundle (default research/macos-bundle): shim-Image, smpN.adt for N CPUs, stock.dtb, mkbootimg/, fw/.
# Never touches the phone: the result is only for "fastboot boot".
#
# Usage: tools/make-boot-image.sh KERNEL PROFILE OUT.img [CPUS]
#   PROFILE  gui | gui-usb | gui-observe | gui-lab | gui-cycle | osm | cpu-probe | cpu-bench | gpu-bench | radio-bench | touch | gpu | gpu-zap | gpu-core1..3 | diag    (only osm and cpu-bench request CPU clock changes,
#                                                   gpu-zap = gpu + the zap shader handed to TrustZone, gpu-core1..3 = gpu-zap + the 3D core up to stage N, diag = daemon-stderr diagnostic)
#   CPUS     boot CPU count, default 6 (8 is not stable)
set -euo pipefail
PYTHON=python3
command -v python3 >/dev/null || PYTHON=python
[ $# -ge 3 ] || { sed -n 2,11p "$0"; exit 1; }
REPO=$(cd "$(dirname "$0")/.." && pwd)
BUNDLE=${BUNDLE:-$REPO/research/macos-bundle}
KERNEL=$1 PROFILE=$2 OUT=$3 CPUS=${4:-6}
case "$CPUS" in [1-8]) ;; *) echo "CPUS must be 1..8" >&2; exit 1 ;; esac
ADT="$BUNDLE/smp$CPUS.adt"
RAM_ONLY=0
if [[ "$PROFILE" = *-bench || "$PROFILE" = cpu-probe ]]; then
	RAM_ONLY=1
	ADT="$BUNDLE/ram$CPUS.adt"
	[ -s "$BUNDLE/test-init" ] || { echo "$PROFILE needs test-init (see tools/mkinit.py)" >&2; exit 1; }
fi
FW=$BUNDLE/fw
for f in "$KERNEL" "$BUNDLE/shim-Image" "$ADT" "$BUNDLE/stock.dtb" "$BUNDLE/mkbootimg/mkbootimg.py"; do
	[ -e "$f" ] || { echo "make-boot-image.sh: missing $f" >&2; exit 1; }
done
case "$PROFILE" in
	gui)      ARGS=(--gui) ;;
	gui-usb)  ARGS=(--gui-usb) ;;
	gui-observe) ARGS=(--gui-observe) ;;
	gui-lab) ARGS=(--gui-lab) ;;
	gui-cycle) ARGS=(--gui-cycle) ;;
	osm)      ARGS=(--osm) ;;
	cpu-probe) ARGS=(--cpu-probe) ;;
	cpu-bench) ARGS=(--cpu-bench) ;;
	gpu-bench) ARGS=(--gpu-bench "$FW") ;;
	radio-bench) ARGS=(--radio-bench) ;;
	touch)    ARGS=(--touch-diagnostic) ;;
	gpu)      ARGS=(--gpu-table-diagnostic) ;;
	gpu-zap)  ARGS=(--gpu-zap-diagnostic --zap-dir "$FW") ;;
	gpu-core[1-3]) ARGS=(--gpu-core-stage "${PROFILE#gpu-core}" --zap-dir "$FW") ;;
	diag)     ARGS=(--diagnostic) ;;
	*) echo "unknown profile $PROFILE" >&2; exit 1 ;;
esac
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
if [[ "$RAM_ONLY" = 1 ]]; then
	"$PYTHON" "$REPO/tools/mksurya-payload.py" "$KERNEL" "$ADT" "$BUNDLE/test-init" "$WORK/payload.bin" "${ARGS[@]}" --cpus "$CPUS"
else
	if [ "$PROFILE" != diag ]; then
		ARGS+=(--touch-firmware "$FW/novatek_ts_huaxing_fw.bin" --gmu-firmware "$FW/a618_gmu.bin")
	fi
	"$PYTHON" "$REPO/tools/mksurya-apple-root.py" "$KERNEL" "$ADT" "$WORK/payload.bin" "${ARGS[@]}" --cpus "$CPUS"
fi
"$PYTHON" "$REPO/tools/check-surya-payload.py" "$WORK/payload.bin"
"$PYTHON" "$BUNDLE/mkbootimg/mkbootimg.py" --header_version 2 --os_version 16.0.0 --os_patch_level 2026-10 \
	--kernel "$BUNDLE/shim-Image" --ramdisk "$WORK/payload.bin" --dtb "$BUNDLE/stock.dtb" \
	--pagesize 0x1000 --base 0 --kernel_offset 0x8000 --ramdisk_offset 0x1000000 --second_offset 0 \
	--tags_offset 0x100 --dtb_offset 0x1f00000 --cmdline console=null -o "$OUT"
shasum -a 256 "$OUT" 2>/dev/null || sha256sum "$OUT"
echo "ready: $OUT  (fastboot boot $OUT; temporary, nothing is flashed)"

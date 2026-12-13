#!/system/bin/sh
# Run only from recovery on a Surya with Bluetooth powered down.
# Print a single HCI response in hex to survive ADB newline conversion.
# Uses WCN3990 pulse rates and HCI version request per Linux hci_qca / btqca.
set -e
[ "$(getprop ro.product.device)" = surya ] || exit 4
[ "$(cat /sys/devices/soc0/soc_id)" = 365 ] || exit 5
rf=/sys/class/rfkill/rfkill0
[ "$(getprop init.svc.recovery)" = running ] || exit 6
[ "$(cat $rf/name)" = bt_power ] && [ "$(cat $rf/state)" = 0 ] || exit 1
[ "$(readlink /sys/class/tty/ttyHS0/device)" = ../../../88c000.qcom,qup_uart ] || exit 2
trap 'echo 0 > $rf/state' EXIT
echo 1 > $rf/state
sleep 0.2
[ "$(cat $rf/state)" = 1 ] || exit 3
exec 3<>/dev/ttyHS0
original="$(stty -g <&3)"
finish() {
  set +e
  stty raw 2400 cs8 -cstopb -parenb -crtscts <&3
  printf '\300' >&3
  sleep 0.08
  stty "$original" <&3 || :
  exec 3>&-
  echo 0 > $rf/state
}
trap finish EXIT
stty raw 2400 cs8 -cstopb -parenb -crtscts <&3
printf '\300' >&3
sleep 0.08
stty raw 115200 cs8 -cstopb -parenb -crtscts <&3
printf '\374' >&3
sleep 0.12
stty raw 115200 cs8 -cstopb -parenb crtscts min 0 time 10 <&3
printf '\001\000\374\001\031' >&3
sleep 0.1
dd bs=64 count=1 <&3 2>/dev/null | od -An -tx1

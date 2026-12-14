# WCN3990 on POCO X3 NFC

## What has been measured

The 0118 GUI log from the physical POCO shows bluetoothd failing to
find the Bluetooth device-tree service and rejecting an all-zero address.
It repeatedly reports no Bluetooth device. No wifid output appeared in
the selected /dev/null stream during initial observation. Absence of
messages alone cannot establish whether a process is running. No address
has been invented or copied from another phone.

The recovery kernel on this Huaxing unit bound the ICNSS driver to
0x18800000 and the Bluetooth driver to the WCN3990 power node. A version
request through ttyHS0 returned product 10, ROM 0x0201, SoC 0x40010214 and
patch 1. The power switch was off before and after the test. The matching
crbtfw21.tlv has patch revision 2. No firmware was uploaded.

The Bluetooth UART is GENI SE3 at 0x88c000, length 0x4000, wrapper 0,
with a 64-byte FIFO. Recovery reports firmware 0xcc, hardware 2.0.0.
The four board supplies are IO, XTAL, core and PA. There is no reset GPIO.
Read the controller version before selecting any firmware.

The WLAN driver uses an 8 MiB MMIO window, with a fixed MSA address
0x97500000. Only 1 MiB is requested within the 1.5 MiB reserved region.
SMEM is at 0x86000000, length 2 MiB. The modem peer ID is 1. These regions
are outside the XNU allocation range on this device.

## Repeatable checks

Use the recovery shell script only with the intended device in recovery and
Bluetooth initially off. It briefly powers the controller, sends the WCN3990
UART pulses and queries the ROM version. No pairing or address commands are
issued. Use a private directory under research for the output and all blobs.

~~~sh
adb -s "$SERIAL" shell -T sh < tools/surya-bt-version.sh > research/live/radio/response.hex
python tools/surya_radio.py research/live/radio research/live/radio/response.hex
~~~

The radio directory should contain image/crbtfw21.tlv and image/crnv21.bin
from the bluetooth partition, and wlanmdsp.mbn, bdwlan.bin and bdf_j20g.bin
from the modem partition's image directory. Only the exact measured files
are accepted. Board data selection must wait for the WLFW capabilities reply.

The XNU radio-bench profile requires patch 0115 and a RAM ADT without UFS.
Open tools/surya-console.py with a fresh private log path before temporary
boot. The probe votes for QUP clocks, reports GENI protocol and revision,
then drops only its added votes. It checks the SMEM partition and records
the sizes of GLINK and SMP2P metadata. Zero sizes mean the corresponding
uncached items were absent. Even a complete set does not establish a live link.

## Transport code on the host

The freestanding C implementation in `xnu/wcn3990/transport.c` can be linked
into the eventual UART and QRTR drivers. It is currently tested separately
from the boot kernel. It sends nothing to hardware.

The HCI reader consumes exactly one WCN3990 version event, even when split
across FIFO reads. Process version command completion separately. Validate
both firmware files with `tools/surya_radio.py` before starting a transfer.
The transport emits up to 243 bytes per frame. Mode 3 in the verified patch
suppresses intermediate events but requires the final vendor result.
The NVM path expects vendor and command-complete events for each segment.
The caller must report actual UART drain, abort on timeout and reinitialize
after a controller reset. The tests replay the local firmware with simulated
acknowledgments. Pin configuration, controller power, NVM configuration,
UART flow control and baud changes still belong to the hardware driver.

The Wi-Fi state machine starts at registration with a connected WLFW v1
service. It checks transaction IDs, TLV lengths and the granted MSA regions.
It stops at SR_CHECK_REGIONS until the platform driver has set up those
regions. A real port must handle modem restart, timeouts and platform
permissions before continuing. The next requests consume the MSA ready
indication and the board ID in the capability reply. No board file is
selected automatically. The caller must provide a matching board ID and a
verified board file. Each of its five segments advances after a successful
response. An empty calibration report and a FW_READY indication complete
the exchange. The firmware may already be running at registration.

The QRTR v1 wrapper accepts a WLFW 69/v1 announcement from the configured
remote node, binds a single server, validates replies and drops pending
state on server removal or BYE. It expects one complete GLINK packet at
a time. The lower layer must handle link startup, HELLO and flow control.
SMEM host IDs and QRTR node addresses occupy different namespaces.
Calling `sr_qrtr_disconnect` on link reset releases the borrowed BDF reference.
Kernel 0121 can inspect the GLINK indices in the separate gui-observe
profile. That snapshot does not read the payloads or send requests.

Run `python -m unittest discover -s tests -p test_wcn3990.py -v` with a
host C compiler and Clang. When the three local Bluetooth files are present
the test repeats with the captured response and both actual files. WLFW
responses in these tests are synthetic.

## Remaining work

Bluetooth needs driver-managed rail power, pin control and UART transport in
XNU, followed by HCI configuration and an interface to the OS Bluetooth stack.
WLAN needs the modem boot path, GLINK and QRTR transport to WLFW service 69,
the MSA handshake, board data, copy engines and the HTC/WMI network driver.
No AP association, Bluetooth pairing or user-space radio support has been
demonstrated.

## References

- [Linux GLINK transport descriptors](https://github.com/torvalds/linux/blob/master/drivers/rpmsg/qcom_glink_smem.c)
- [QRTR v1 header layout](https://github.com/torvalds/linux/blob/master/net/qrtr/af_qrtr.c)
- [QRTR control frames](https://github.com/torvalds/linux/blob/master/include/uapi/linux/qrtr.h)

- [Xiaomi clock controller](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/surya-q-oss/drivers/clk/qcom/gcc-sdmmagpie.c)
- [Linux WCN3990 UART power sequence](https://github.com/torvalds/linux/blob/master/drivers/bluetooth/hci_qca.c)
- [Linux QCA HCI version format](https://github.com/torvalds/linux/blob/master/drivers/bluetooth/btqca.c)
- [Linux shared-memory format](https://github.com/torvalds/linux/blob/master/drivers/soc/qcom/smem.c)
- [ath10k WLFW handshake](https://github.com/torvalds/linux/blob/master/drivers/net/wireless/ath/ath10k/qmi.c)
- [WLFW message definitions](https://github.com/torvalds/linux/blob/master/drivers/net/wireless/ath/ath10k/qmi_wlfw_v01.c)
- [HCI patch opcodes and segment limit](https://github.com/torvalds/linux/blob/master/drivers/bluetooth/btqca.h)
- [HakiOS device-specific driver and transport observations](https://github.com/yavuzhanozyer/hakios-xnu-kernel/blob/main/devices/surya/drivers/wifi/hakios.wcn3990.c)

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
from the bluetooth partition, and wlanmdsp.mbn and bdf_j20g.bin
from the modem partition's image directory. Only the exact measured files
are accepted. The generic bdwlan.bin is an optional negative test fixture.
Board data selection must wait for the WLFW capabilities reply.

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

After reset the driver can issue Read BD_ADDR using sr_hci_read_addr
with a zeroed sr_addr_check and verified, immutable crnv21.bin. Its type 4
wrapper holds a 3627-byte Bluetooth section with 46 tags on this unit.
The six bytes in tag 2 are the firmware default. Keep the NVM mapped
until sr_hci_addr_event finishes or the caller clears the state on timeout.
The reader checks H4 Command Complete for opcode 0x1009 and reports only
zero, erased, matching default or distinct. Do not log the returned bytes.
A distinct value still needs confirmation against the board identity.
No address is written or published to iOS by this code. See the Linux
[HCI layouts](https://github.com/torvalds/linux/blob/master/include/net/bluetooth/hci.h)
and [Qualcomm default comparison](https://github.com/torvalds/linux/blob/master/drivers/bluetooth/btqca.c).

The Wi-Fi state machine starts at registration with a connected WLFW v1
service. It checks transaction IDs, TLV lengths and the granted MSA regions.
It stops at SR_CHECK_REGIONS until the platform driver has set up those
regions. A real port must handle modem restart, timeouts and platform
permissions before continuing. The driver may request capabilities as soon
as MSA_READY is acknowledged. The asynchronous MSA indication can arrive
before, during or after the capabilities transaction. Both are required
for board selection. Only HOST_CAP accepts the optional QMI error 94.

The [Surya WLFW implementation](https://github.com/yavuzhanozyer/hakios-xnu-kernel/blob/ae9af139963fe6c27e048051e15ec48d6c98c966/devices/surya/drivers/wifi/hakios.wcn3990.c)
reports chip 0x30214, family 0x4001 and missing board information on a
different handset. Like [Linux ath10k](https://github.com/torvalds/linux/blob/master/drivers/net/wireless/ath/ath10k/qmi.c),
the decoder represents absent board information as 0xff and also records
whether it was explicit. This does not substitute a missing chip identity.
The [SM7150 board database](https://github.com/sm7150-mainline/firmware-qcom-sm7150-ath10k/blob/792c716c85c06861c4d17bce5ec21fba7f0f7de6/board-2.json)
maps that SNOC tuple and xiaomi_surya to bdf_j20g.bin. The local 26,328
bytes matched that entry byte for byte. The platform supplies SHA-256
computed on the exact buffer. The transport checks that digest before
borrowing the buffer. No generic or Karna board fallback is allowed.

Each of the five segments advances upon acknowledgment. After the empty
calibration report and FW_READY, the caller can explicitly request SNOC
configuration with sr_wifi_configure. A firmware instance already running
at registration lacks this transaction history and cannot enter that path.
The 559-byte WLAN_CFG message carries 12 pipe records, 21 service routes
including the terminator, and 12 shadow registers. Transaction 12 was
reconstructed independently from the Linux [SNOC tables](https://github.com/torvalds/linux/blob/master/drivers/net/wireless/ath/ath10k/snoc.c)
and [WLFW message definitions](https://github.com/torvalds/linux/blob/master/drivers/net/wireless/ath/ath10k/qmi_wlfw_v01.c).
Its byte-for-byte comparison passed. A successful configuration reply
allows a mission-mode request. The state machine then waits for HTC. It
does not touch DMA, change hardware state or report a network connection.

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

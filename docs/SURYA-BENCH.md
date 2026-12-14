# RAM diagnostics on a Huaxing POCO X3 NFC

The RAM profiles use the test-init root, omit UFS and keep root writes off.
Only the separate CPU bench asks for higher clock votes. GPU and radio
tests keep the CPU vote registers unchanged. The kernel requests Fastboot
40 seconds after the RAM test marker. On this unit 0122 returned from
PSCI without a reset. From 0123 the test uses PS_HOLD after PON and IMEM
verification. Require a real USB transition to Fastboot. A hang can
prevent a reset. A Fastboot transfer alone gives no boot result.

| Image profile | CPUs to try | Console check | What to look for |
|---|---|---|---|
| cpu-probe | 1, then 6 | probe | CPU count, SGI1 on SMP, current LUT and votes |
| cpu-bench | 8 | cpu | A55 and A76 votes, readback and counter progress |
| gpu-bench | 6 | gpu | Fault-free scratch marker, then 8/8 matches from 0124 |
| radio-bench | 6 | radio | GENI SE3 UART protocol and nonempty GLINK metadata |

On 0124 the GPU test checks an idle ring and clean IRQ, hardware and
IOMMU state before the first doorbell. Stop 14 indicates failure there.
After the original marker the worker submits eight memory writes in one
batch. The four ring targets are 9, 11, 15 and 47. Stop 15 identifies a
batch execution failure and 16 indicates a short readback. An older image
can still be evaluated against the original test. Passing the new test
demonstrates command processor writes only. It cannot establish Metal support.

The private bundle needs shim-Image, stock.dtb, mkbootimg/mkbootimg.py,
test-init and a RAM tree for each requested CPU count. Generate each tree
from the device's reviewed physical memory map, with no storage argument.
Use the firmware directory from the same unit for the GPU test.

~~~sh
python tools/surya.py research/macos-bundle/ram1.adt --cpus 1 --dram-base "$BASE" --dram-size "$SIZE" --memory-evidence "$FDT"
bash tools/make-boot-image.sh "$KERNEL" cpu-probe research/probe1.img 1
python tools/surya-console.py research/probe1.txt --expect probe --cpus 1 --timeout 120
~~~

The last command needs pyserial. Start it before temporary boot. In another
terminal check the serial and product, then use `fastboot -s "$SERIAL" boot research/probe1.img`
only for the intended surya. Keep console logs private. To inspect an
existing capture, add `--replay` to the console command.

The OSM lookup checks requested rows and activity. It cannot establish the
effective clock rate. A successful GPU marker would prove command submission
to a private scratch page. Rendering still needs a graphics driver. See
[WCN3990](SURYA-RADIO.md) for the limits of the radio test.

For patch 0121 check the 32-byte GLINK descriptor, FIFO sizes and the
aligned tail/head snapshot. The checker rejects an invalid index report
or a capture containing multiple CPU reports. A single valid snapshot
does not establish that the modem is running. Stop a background GUI
recorder before opening this same COM port with the bench utility.

Patch 0117 applies the [board kernel's FSR_FAULT mask](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/surya-q-oss/drivers/iommu/arm-smmu-regs.h#L222-L235).
The older 0115 GPU diagnostic may stop at step 8 on a raw CB_FSR of 0x400.
Preserve the raw status, CP interrupt, hardware fault and scratch lines.

# Boot the SURYA RAM disk with eight CPUs

Use the unstripped DEVELOPMENT_ARM64_SURYA kernel and a test-init RAM disk
as built by `tools/mkinit.py`. QEMU needs its AArch64 system emulator with
TCG, the virt machine, GICv3 and a Cortex-A76 CPU model. Put llvm-nm on PATH.
The example assumes the kernel and test-init are in the current directory.

~~~sh
python tools/surya.py virt.adt --qemu-smc --cpus 8 --dram-base 0xa0000000 --dram-size 0x20000000 --memory-evidence tools/qemu-sweet.py
python tools/mksurya-payload.py kernel.development.surya virt.adt test-init virt.bin --cpus 8
python tools/qemu-sweet.py virt.bin research/virt8 --kernel kernel.development.surya --smp 8 --secs 120 --require-init
~~~

The SMC profile tests the SM7150 PSCI CPU_ON path, including the secondary
EL2 to EL1 transition. QEMU virt groups 16 processor slots per Aff1 value.
The ADT exposes only the first slot in each group, giving MPIDRs 0x000,
0x100 through 0x700. Eight guest CPUs therefore need 113 QEMU slots.
The remaining 105 stay powered off. The redistributor mapping covers the
full low GICR window. The boot stub initializes EL2 before entering XNU.
This profile works with the kernel built at patch 0115.

For a compact run with patch 0116, use `--qemu` instead of `--qemu-smc`.
This uses HVC with consecutive Aff0 values. Use the same CPU count in all
three commands. The Android image builder rejects both virtual topologies.

Inspect `console.txt` and `result.json` in the output directory.
`--require-init` checks the secondary CPU acknowledgments, the SGI1
summary, md0, the test PID 1 and at least one heartbeat. Panic text in the
kernel console or on the decoded screen causes failure. A wrapped console
can lose early evidence. The snapshot alone can miss earlier events.

This tests the kernel and the RAM disk. It cannot verify the phone's clock
controllers, power rails, Adreno, radio or Apple graphical environment.
The SMC fixture uses the same CPU affinity numbers as the phone and
eight emulated Cortex-A76 cores. The physical phone has six A55 and two A76.

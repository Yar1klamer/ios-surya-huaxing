# XNU for the POCO X3 NFC

Built on GitHub's macOS arm64 runners by `.github/workflows/xnu.yml`, using
[blacktop/darwin-xnu-build](https://github.com/blacktop/darwin-xnu-build) (MIT) at a pinned commit.

- `MACOS_VERSION=13.5` -> xnu-8796 (same generation as iOS 16.6/16.7, the last iOS for iPhone 8).
- `patches/*.patch` are copied into the build script's patch dir and applied to the xnu tree with `git apply`.
- The default output is `kernel.development.surya` in the `xnu-kernel` artifact.
- The Linux follow-up job boots a test RAM disk in QEMU using both SMC and HVC.
  Its `surya-boot` artifact contains console logs, framebuffer snapshots and JSON results.

Use a successful run from [this fork](https://github.com/Yar1klamer/ios-surya-huaxing/actions/workflows/xnu.yml).
Check the commit and the build job before downloading. From the repository root run

~~~sh
gh run download "$RUN_ID" -R Yar1klamer/ios-surya-huaxing -n xnu-kernel -D "xnu/out-$RUN_ID"
(cd "xnu/out-$RUN_ID" && shasum -a 256 -c SHA256SUMS)
~~~

For manual builds use the `SURYA` machine and `DEVELOPMENT` kernel. The primary
host is macos-15. An Intel host can be selected in the workflow when needed.
Only the AMD64 host tools differ. The kernel target remains ARM64.
See [virtual tests](../docs/SURYA-QEMU.md) and [phone diagnostics](../docs/SURYA-BENCH.md).

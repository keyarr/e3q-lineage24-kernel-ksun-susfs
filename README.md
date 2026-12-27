# e3q-lineage24-kernel-ksun-susfs

Linux `6.1.177-gfa5eaa9fa454` kernel for the Samsung Galaxy S24 Ultra (`SM-S928B` / `e3q`) running LineageOS 24.0 (`lineage-24.0-20261119-UNOFFICIAL-e3q`), with KernelSU Next (UAPI 7), SUSFS v2.4.0, and idle power/charging fixes.

## Base and components

- Kernel base: `LineageOS/android_kernel_qcom_sm8650` at `fa5eaa9fa454b0bfbb43bf49e421f2b89b2b530f`
- KernelSU Next: `dev` branch at `32cfed95` (`KSU_VERSION=33768`, UAPI 7, manager signature hash `79e590113c4c4c0c222978e413a5faa801666957b1212a328e46c00c69821bf7`) vendored in `drivers/kernelsu/`
- SUSFS: `simonpunk/susfs4ksu` (`gki-android14-6.1` branch, `v2.4.0`)

## ABI and module compatibility

- `UTS_RELEASE` is locked to `6.1.177-gfa5eaa9fa454` (`CONFIG_LOCALVERSION="-gfa5eaa9fa454"`, `CONFIG_LOCALVERSION_AUTO=n`, and `-dirty`/`+` suppressed in `scripts/setlocalversion`) so `vermagic` and CRCs (`CONFIG_MODVERSIONS=y`, `CONFIG_LTO_NONE=y`, `CONFIG_ANDROID_KABI_RESERVE=y`) match the stock modules in `vendor_dlkm` and `vendor_boot`.
- `abi_gki_protected_exports` is bypassed in `kernel/module/gki_module.c` by removing `android/abi_gki_protected_exports_*` and returning permissive results from `gki_is_module_protected_export()` and `gki_is_module_unprotected_symbol()` while keeping `CONFIG_MODULE_SIG_PROTECT=y`. Without this, the kernel rejects prebuilt ROM GKI modules (`cfg80211.ko`, `mac80211.ko`, `bluetooth.ko`, `rfkill.ko`) signed with the maintainer's ephemeral key, breaking Wi-Fi (`qca_cld3_kiwi_v2.ko`) and Bluetooth.
- `CONFIG_MODULE_SIG_SHA256=y` keeps module signing compatible with OpenSSL 3.5+ hosts (Fedora/Nobara) without affecting `vendor_dlkm` (`CONFIG_MODULE_SIG_FORCE=n`, `CONFIG_MODULE_SIG_ALL=n`).

## Driver fixes

All six fixes below are in loadable kernel modules (`=m`), so deploying them requires updating the `.ko` files in `vendor_dlkm` (and `vendor_boot` where applicable) after stripping debug info, rather than flashing `boot.img` alone.

- NFC (`nfc_nxp_sec.ko` in `drivers/nfc/nxp_combined/{common.h,common.c,i2c_drv.c}`): retried `-ENOTCONN` I2C reads up to 3 times in `i2c_read()` and returned `-EIO` when `ven` is low so NXP's `phTmlNfc_TmlThread` does not `abort()` on airplane-mode or power-off transitions; fixed the `NFC_POWER_OFF` vs `read_mutex` wakeup race using `release_read`; gated `clk_req_irq` wakeups in suspend on `dev_ref_count > 0 && clk_req_irq_enabled`; dropped the `nfc_pvdd` load vote from 300 mA to LPM (`0`) when `/dev/pn547` is closed.
- UWB (`uwb.ko` in `drivers/uwb/{sr200.h,sr200.c}`): switched `uwb_vdd_io` and `uwb_vdd_sw` to `devm_regulator_get()` in `sr200_probe()` and stopped enabling them at boot; moved regulator toggling to `SR200_SET_PWR` (`PWR_ENABLE`/`PWR_DISABLE`) and a new `sr200_dev_release()` callback; gated `enable_irq_wake()` in suspend on `powered && irq_enabled` while leaving rails intact during active UWB sessions.
- Laser ToF (`stmvl53l8.ko` in `drivers/sensors/vl53l8/{inc/vl53l8_k_module_data.h,src/vl53l8_k_ioctl_controls.c,src/vl53l8_k_module.c}`): added per-rail `ldo_enabled` tracking and an unconditional 2 ms power-up settling delay; stopped powering `IOVDD`, `AVDD`, and `COREVDD` at boot and on idle system resumes (`!enabled && open_count <= 0`); powered the sensor on demand for ioctl and sysfs SPI access and off when idle.
- S-Pen (`wez02.ko` in `drivers/input/sec_input/wacom/wacom_core.c`): powered off the Wacom IC in `wacom_select_survey_mode_with_pdct()` when the screen is off, AOP is disabled, the pen is inserted or blocked, and BLE pen charging is inactive; restored `SEC_INPUT_STATE_POWER_ON` on wake and returned early in `wacom_pdct_survey_mode()` when powered off.
- Touchscreen suspend (`synaptics_ts_spi.ko` in `drivers/input/sec_input/synaptics/{synaptics_core.c,synaptics_spi.c}`): serialized `reinit_completion(&ts->plat_data->resume_done)` under `ts->transfer_mutex` in `synaptics_ts_pm_suspend()` and re-checked `resume_done.done` after taking `transfer_mutex` in `synaptics_ts_spi_write()` and `synaptics_ts_spi_only_read()` to eliminate `-EBUSY` (`-16`) suspend aborts on `a90000.spi` while keeping double-tap-to-wake active.
- LineageOS Charging Control (`sec-battery.ko` in `drivers/battery/common/{sec_battery.c,sec_battery_sysfs.c,sec_battery_thermal.c}`): changed `charging_enabled=0` (`capacity > 5`) to vote `SEC_BAT_CHG_MODE_CHARGING_OFF` (`MAX77775_MODE_4_BUCK_ON` hardware bypass) via `VOTER_USER` on `chgen_vote` with `POWER_SUPPLY_STATUS_NOT_CHARGING` instead of `SEC_BAT_CHG_MODE_BUCK_OFF` (>70% drain/micro-cycling); removed `parse_mode_dt_work` from `CHARGING_ENABLED` so WPC limits are not overwritten; prevented status flicker in `sec_bat_thermal_charging_status()` and reset `charging_enabled` on cable disconnect (`cw_nocharge_type()`).

## Build

```bash
make O=out ARCH=arm64 LLVM=1 LLVM_IAS=1 e3q_lineage24_ksun_susfs_defconfig
make O=out -j$(nproc) ARCH=arm64 LLVM=1 LLVM_IAS=1 Image modules
```

To rebuild only the patched driver modules and strip debug symbols before deploying to `vendor_dlkm` / `vendor_boot`:

```bash
for mod in drivers/nfc/nxp_combined drivers/uwb drivers/sensors/vl53l8 drivers/input/sec_input/wacom drivers/input/sec_input/synaptics drivers/battery/common; do
  make O=out -j$(nproc) ARCH=arm64 LLVM=1 M="$mod" modules
done

llvm-strip --strip-debug \
  out/drivers/nfc/nxp_combined/nfc_nxp_sec.ko \
  out/drivers/uwb/uwb.ko \
  out/drivers/sensors/vl53l8/stmvl53l8.ko \
  out/drivers/input/sec_input/wacom/wez02.ko \
  out/drivers/input/sec_input/synaptics/synaptics_ts_spi.ko \
  out/drivers/battery/common/sec-battery.ko
```

## Offline module verification

With the device `.ko` files placed in `device_modules/vendor_dlkm` and `device_modules/vendor_boot`, run `scripts/verify_modversions.py` to check `vermagic`, CRCs, and symbol exports against `out/Module.symvers`.

## Packaging (boot.img and Odin .tar.md5)

```bash
mkbootimg \
  --kernel out/arch/arm64/boot/Image \
  --header_version 4 \
  --os_version 17.0.0 \
  --os_patch_level 2026-11 \
  --cmdline "" \
  --output boot.img

avbtool add_hash_footer \
  --image boot.img \
  --partition_size 100663296 \
  --partition_name boot

tar -H ustar -cf KSUN_SUSFS_LINEAGE24_BOOT_ONLY.tar boot.img
md5sum -t KSUN_SUSFS_LINEAGE24_BOOT_ONLY.tar >> KSUN_SUSFS_LINEAGE24_BOOT_ONLY.tar
mv KSUN_SUSFS_LINEAGE24_BOOT_ONLY.tar KSUN_SUSFS_LINEAGE24_BOOT_ONLY.tar.md5
```

## Userspace

- Because the kernel uses UAPI 7, install a KernelSU Next APK from the `dev` branch (tested with `KernelSU_Next_v3.4.2-421-g5fcb1bab_33776-release.apk`).
- For `ksu_susfs`, also install the `susfs4ksu` module (`ksu_module_susfs` from `simonpunk/susfs4ksu`).

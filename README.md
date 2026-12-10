# 🔋 HN-WX9X 3S 18650 Battery Emulator & Ryzen SMU Power Toolkit

[![CI](https://github.com/Zektopic/HN-WX9X-Battery-Emulator/actions/workflows/ci.yml/badge.svg)](https://github.com/Zektopic/HN-WX9X-Battery-Emulator/actions/workflows/ci.yml)

Scripts, ESP32 SMBus firmware, ACPI DSDT reverse-engineering notes, and systemd automation for **3S 18650 battery emulation and sustained 35W SMU power tuning** on Huawei MateBook D (`HN-WX9X`, AMD Ryzen 5 3500U Picasso platform).

> [!WARNING]
> **Hardware & Root Privilege Warning:**
> - `ec_voltage_patcher.py` runs as `root` and writes directly to Embedded Controller RAM (`/sys/kernel/debug/ec/ec0/io`) and AMD SMU registers via `ryzenadj`.
> - When wiring `esp32_battery_emulator.ino` to a laptop battery header, verify ground continuity, 3.3V SMBus logic levels, and resistor divider polarity with a multimeter before powering on. Incorrect wiring can damage motherboard or battery electronics.

---

## Table of Contents

- [Overview & Repository Structure](#-overview--repository-structure)
- [ACPI DSDT & Embedded Controller (EC) Architecture](#-acpi-dsdt--embedded-controller-ec-architecture)
- [Unlocking Sustained 35W Power (Option A Profile)](#-unlocking-sustained-35w-power-option-a-profile)
- [Prerequisites](#-prerequisites)
- [Installation & Usage](#-installation--usage)
- [Benchmarking & Telemetry Audit](#-benchmarking--telemetry-audit)
- [Testing](#-testing)
- [Security & Contributing](#-security--contributing)
- [License](#-license)

---

## 📁 Overview & Repository Structure

| File | Description |
| :--- | :--- |
| [`ec_voltage_patcher.py`](ec_voltage_patcher.py) | High-speed daemon (20 ms / 50 Hz EC RAM loop) that injects Huawei DSDT battery offsets into EC RAM, locks `/dev/cpu_dma_latency` to `0`, enables CPU boost, pins Vega GPU MCLK to State 3 (`1.2 GHz`) and SCLK to State 1, and refreshes Option A (`35W` / `70A` EDC / `88°C` Tctl) SMU limits every 3 seconds. |
| [`install_service.sh`](install_service.sh) | Persistent installer: configures `/etc/modules-load.d/ec_sys.conf`, `/etc/modprobe.d/ec_sys.conf` (`write_support=1`), and registers `ec-voltage-patcher.service` in systemd using the current repository path. |
| [`uninstall_service.sh`](uninstall_service.sh) | Uninstaller to stop, disable, and remove `ec-voltage-patcher.service` and `ec_sys` module configuration files. |
| [`monitor_battery.sh`](monitor_battery.sh) | Real-time `watch` terminal dashboard displaying `BAT0` sysfs status, per-core CPU frequencies, `ryzenadj -i` SMU state, and `amdgpu` GPU load. |
| [`benchmark_10min_gpu_cpu.py`](benchmark_10min_gpu_cpu.py) | 10-minute (configurable) telemetry monitor tracking CPU MHz, `sensors` `Tctl` temperature (with `86°C` emergency GPU suspend failsafe), GPU DPM clocks, VRAM/GTT usage, and `400 MHz` throttle drops. |
| [`watchdog_10min_audit.py`](watchdog_10min_audit.py) | 10-minute system watchdog collecting CPU/GPU/thermal averages, BOINC `genefer` & Frigate `ffmpeg` process status, and new kernel `dmesg` errors (when run with sufficient privileges). |
| [`esp32_battery_emulator.ino`](esp32_battery_emulator.ino) | ESP32 Arduino C++ sketch emulating a Huawei Desay `HB4593J6ECW` Smart Battery over SMBus (`I2C 0x0B`) with 12-bit ADC pack voltage sensing on `GPIO 34`. |
| [`ESP32_EMULATOR_GUIDE.md`](ESP32_EMULATOR_GUIDE.md) | Hardware wiring diagram, `100kΩ / 22kΩ` voltage divider math, multimeter pinout guide, and Arduino IDE flashing steps. |
| [`docs/ARCHITECTURE_AND_THEORY.md`](docs/ARCHITECTURE_AND_THEORY.md) | Deep technical whitepaper covering Zen+ Precision Boost 2, `BD PROCHOT` 400 MHz throttling, DSDT `_BIX` disassembly, `kernfs` / `btop` battery visibility, IRQ 9 overhead analysis, and UMA memory architecture. |
| [`docs/THERMAL_AND_POWER_TUNING.md`](docs/THERMAL_AND_POWER_TUNING.md) | Power profile comparison matrix, PTM7950 + VRM thermal pad measurements, Option A vs. Option B empirical findings, and live SMU verification commands. |
| [`tests/test_patcher_and_monitors.py`](tests/test_patcher_and_monitors.py) | `pytest` unit test suite for EC binary packing, `ryzenadj`/sysfs helpers, sensor/DPM parsing, and CLI argument validation. |
| [`SECURITY.md`](SECURITY.md) | Vulnerability reporting policy and operational safety notes. |

---

## 🔍 ACPI DSDT & Embedded Controller (EC) Architecture

Through disassembly of the laptop's ACPI DSDT table (`/sys/firmware/acpi/tables/DSDT`), the exact field layout of the Embedded Controller (`EC0`) battery interface was identified:

### 1. Exact EC RAM Offset Mapping

```text
Offset   Field   Size    Description
─────────────────────────────────────────────────────────────────────────────
0x80     ACST    1 bit   Bit 0: AC Connected (1 = Mains power online)
         BST1    1 bit   Bit 1: Battery 1 Present (1 = Battery slot active)
0x84     BTDC    16-bit  Battery Design Capacity (3610 mAh)
0x86     BTDV    16-bit  Battery Design Voltage (11400 mV)
0x88     BTFC    16-bit  Battery Full Charge Capacity (3610 mAh)
0x90     BAPV    16-bit  Battery Present Voltage (12500 mV / 12.5 V)
0x92     BARC    16-bit  Battery Remaining Capacity (2888 mAh / 80%)
0x94     BFCC    16-bit  Battery Current Capacity (3610 mAh)
0x9A     BTEM    16-bit  Battery Temperature (2980 = 25.0 °C / 298.15 K)
```

### 2. Why Earlier Patchers Failed & How to Restore `capacity` in BTOP

In the DSDT, the ACPI Battery Extended Info method (`_BIX`) explicitly evaluates:

```asl
If (((BTDV && BTFC) && BTDC))
```

If `BTDC` (`0x84`) or `BTDV` (`0x86`) are zero at boot, `_BIX` fails. The Linux kernel switches to `energy_battery_full_cap_broken_props`, omitting `energy_full` and `capacity`. Because `capacity` is missing, `btop` sets `has_battery = false` and hides the battery widget.

Once `ec_voltage_patcher.py` is actively writing the offsets to EC RAM, you can force the kernel to re-probe `_BIX` and restore `capacity` and `energy_full` without rebooting:

```bash
echo -n "PNP0C0A:00" | sudo tee /sys/bus/platform/drivers/acpi-battery/unbind
echo -n "PNP0C0A:00" | sudo tee /sys/bus/platform/drivers/acpi-battery/bind
```

*(With the ESP32 hardware emulator connected to SMBus, this is handled before boot).*

---

## ⚡ Unlocking Sustained 35W Power (Option A Profile)

By default, when running on AC without a valid OEM battery, Huawei firmware caps the Ryzen APU to an **18.0W STAPM limit**. Under combined CPU and GPU workloads, this starves the CPU and locks cores near ~2.1 GHz.

The active default configuration in [`ec_voltage_patcher.py`](ec_voltage_patcher.py) (**Option A — Balanced 35W**, verified in [`docs/THERMAL_AND_POWER_TUNING.md`](docs/THERMAL_AND_POWER_TUNING.md) to eliminate VRM OCP overshoot trips) applies the following every 3 seconds:

- **STAPM Limit (`--stapm-limit`):** `35000` mW (`35W` sustained package budget)
- **Fast PPT Limit (`--fast-limit`):** `35000` mW (`35W`, matched to Slow PPT to prevent VRM OCP latching)
- **Slow PPT Limit (`--slow-limit`):** `35000` mW (`35W`)
- **VRM Current TDC (`--vrm-current`):** `55000` mA (`55A`)
- **VRM Max Current EDC (`--vrmmax-current`):** `70000` mA (`70A`)
- **SoC Current (`--vrmsoc-current` / `--vrmsocmax-current`):** `14000` mA / `18000` mA
- **Thermal Limit (`--tctl-temp`):** `88°C`
- **PROCHOT Deassertion Ramp (`--prochot-deassertion-ramp=1`):** Collapses 400 MHz recovery ramp to 1 ms
- **GPU DPM Pinning:** `power_dpm_force_performance_level=manual`, `pp_dpm_mclk=3` (`1.2 GHz` / DDR4-2400), `pp_dpm_sclk=1`
- **CPU Boost:** `/sys/devices/system/cpu/cpufreq/boost` set to `1`, `/dev/cpu_dma_latency` locked to `0`

---

## 📋 Prerequisites

- **OS:** Linux with systemd, `debugfs`, and the `ec_sys` kernel module (`write_support=1`)
- **Python:** Python 3.8+ (standard library only — no third-party Python runtime dependencies)
- **System Tools:**
  - `/usr/local/bin/ryzenadj` (optional but required for Ryzen SMU power tuning)
  - `watch` (`procps`) for `monitor_battery.sh`
  - `sensors` (`lm-sensors`) for `Tctl` temperature monitoring in `benchmark_10min_gpu_cpu.py` and `watchdog_10min_audit.py`
  - `boinccmd` (optional, for BOINC GPU mode control in `benchmark_10min_gpu_cpu.py`)

---

## 🚀 Installation & Usage

### 1. Clone and Install Persistent Systemd Service

```bash
git clone https://github.com/Zektopic/HN-WX9X-Battery-Emulator.git
cd HN-WX9X-Battery-Emulator
sudo ./install_service.sh
```

`install_service.sh` resolves its own directory dynamically and:
1. Writes `/etc/modules-load.d/ec_sys.conf` so `ec_sys` loads at boot.
2. Writes `/etc/modprobe.d/ec_sys.conf` with `options ec_sys write_support=1`.
3. Installs, enables, and starts `/etc/systemd/system/ec-voltage-patcher.service`.

### 2. Manual Daemon Invocation (Optional)

```bash
sudo python3 ec_voltage_patcher.py --ec-interval 0.02 --power-interval 3.0
```

### 3. Real-Time Monitoring

```bash
./monitor_battery.sh
```

*(Run with `sudo ./monitor_battery.sh` or configure passwordless `sudo` for `/usr/local/bin/ryzenadj -i` to include live SMU telemetry in the dashboard.)*

### 4. Service Management & Uninstall

```bash
# Check service status
systemctl status ec-voltage-patcher.service

# Restart service
sudo systemctl restart ec-voltage-patcher.service

# Uninstall service and kernel module configs
sudo ./uninstall_service.sh
```

---

## 📊 Benchmarking & Telemetry Audit

Run the 10-minute benchmark or watchdog scripts with optional `--duration` and `--interval` overrides:

```bash
# 10-minute benchmark monitor (requires sensors; root/sudo recommended for boinccmd)
python3 benchmark_10min_gpu_cpu.py --duration 600 --interval 1.0

# 10-minute system & kernel dmesg watchdog audit (run with sudo for dmesg access)
sudo python3 watchdog_10min_audit.py --duration 600 --interval 1.0
```

---

## 🧪 Testing

The unit test suite mocks sysfs, EC RAM buffers, and `ryzenadj` subprocess calls so it can run safely on any development machine:

```bash
pytest -v
python3 -m py_compile ec_voltage_patcher.py benchmark_10min_gpu_cpu.py watchdog_10min_audit.py
bash -n install_service.sh uninstall_service.sh monitor_battery.sh
```

---

## 🔒 Security & Contributing

- See [`SECURITY.md`](SECURITY.md) for responsible disclosure instructions and operational safety guidelines.
- Contributions via Pull Requests should keep shell scripts `set -euo pipefail`-clean (`bash -n`), preserve Python stdlib-only runtime dependencies, and pass `pytest`.

---

## 📄 License

No `LICENSE` file is currently present in this repository. All rights remain with the repository author unless a license is added.

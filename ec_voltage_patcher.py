#!/usr/bin/env python3
"""
EC Voltage, Capacity & Anti-400MHz Fast PPT Patcher Daemon.

Solves both battery emulation and the 400 MHz throttling issue on Huawei
MateBook laptops (AMD Ryzen Picasso platform):
  1. EC RAM Injection (Exact Huawei DSDT Layout):
     - Offset 0x80: ACST | BST1 (0x03: AC connected & Battery present)
     - Offset 0x84: BTDC (Design Capacity: 3610 mAh)
     - Offset 0x86: BTDV (Design Voltage: 11400 mV)
     - Offset 0x88: BTFC (Full Charge Capacity: 3610 mAh)
     - Offset 0x90: BAPV (Present Voltage: 12500 mV / 12.5 V)
     - Offset 0x92: BARC (Remaining Capacity: 2888 mAh / 80%)
     - Offset 0x94: BFCC (Full Capacity: 3610 mAh)
     - Offset 0x9A: BTEM (Temperature: 2980 = 25.0 C)
  2. CPU C-State Latency Lock:
     - Locks /dev/cpu_dma_latency to 0 to eliminate C-state sleep drops.
  3. Anti-400MHz & Ryzen Fast PPT Boost (Option A Balanced 35W Profile):
     - Sets --prochot-deassertion-ramp=1 (instantly recovers from BD PROCHOT trips).
     - Enforces steady 35W STAPM/Fast/Slow PPT & 55A TDC / 70A EDC VRM limits.
     - Sets --tctl-temp=88 to prevent motherboard thermal sensor trips.
     - Pins GPU VRAM (MCLK) to State 3 (1.2 GHz) and SCLK to State 1.
"""

import argparse
import os
import signal
import struct
import subprocess
import sys
import time
from typing import BinaryIO, Dict, Iterable, Optional, Sequence

EC_CANDIDATE_PATHS = (
    "/sys/kernel/debug/ec/ec0/io",
    "/sys/kernel/debug/ec/ec_sys",
)
RYZENADJ_BIN = "/usr/local/bin/ryzenadj"
DRM_CARD_PATHS = (
    "/sys/class/drm/card0/device",
    "/sys/class/drm/card1/device",
)
CPU_BOOST_PATH = "/sys/devices/system/cpu/cpufreq/boost"
CPU_DMA_LATENCY_PATH = "/dev/cpu_dma_latency"

# Packed binary values matching exact Huawei DSDT fields
EC_REGISTER_VALUES: Dict[int, bytes] = {
    0x84: struct.pack("<H", 3610),   # BTDC: Design Capacity (mAh)
    0x86: struct.pack("<H", 11400),  # BTDV: Design Voltage (mV)
    0x88: struct.pack("<H", 3610),   # BTFC: Full Charge Capacity (mAh)
    0x90: struct.pack("<H", 12500),  # BAPV: Present Voltage (mV)
    0x92: struct.pack("<H", 2888),   # BARC: Remaining Capacity (mAh - 80%)
    0x94: struct.pack("<H", 3610),   # BFCC: Full Capacity (mAh)
    0x9A: struct.pack("<H", 2980),   # BTEM: Temperature (25.0 C in 0.1 K)
}

RYZENADJ_OPTION_A_ARGS = (
    "--stapm-limit=35000",
    "--fast-limit=35000",
    "--slow-limit=35000",
    "--vrm-current=55000",
    "--vrmmax-current=70000",
    "--vrmsoc-current=14000",
    "--vrmsocmax-current=18000",
    "--tctl-temp=88",
    "--prochot-deassertion-ramp=1",
)


def _run_quiet(cmd: Sequence[str], timeout: float = 5.0) -> None:
    """Execute a subprocess safely without invoking a shell, ignoring transient failures."""
    try:
        subprocess.run(
            list(cmd),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def ensure_ec_path(candidate_paths: Iterable[str] = EC_CANDIDATE_PATHS) -> Optional[str]:
    """Load ec_sys/debugfs if needed and return the first existing EC debugfs node."""
    paths = tuple(candidate_paths)
    _run_quiet(["modprobe", "ec_sys", "write_support=1"], timeout=10.0)

    for path in paths:
        if os.path.exists(path):
            return path

    _run_quiet(["mount", "-t", "debugfs", "none", "/sys/kernel/debug"], timeout=10.0)
    for path in paths:
        if os.path.exists(path):
            return path

    return None


def lock_cpu_dma_latency(path: str = CPU_DMA_LATENCY_PATH) -> Optional[int]:
    """Lock /dev/cpu_dma_latency to 0 us; returns the open fd (must remain open while locked)."""
    try:
        fd = os.open(path, os.O_WRONLY)
        try:
            os.write(fd, struct.pack("i", 0))
        except OSError:
            os.close(fd)
            raise
        print(f"Locked {path} to 0 (Disabled 400 MHz C-state drops)")
        return fd
    except OSError as exc:
        print(f"Warning: Could not lock cpu_dma_latency: {exc}", file=sys.stderr)
        return None


def apply_fast_ppt(ryzenadj_bin: str = RYZENADJ_BIN) -> bool:
    """Apply Option A: steady 35W sustained profile (eliminates 38W overshoot) with 70A EDC."""
    if not os.path.exists(ryzenadj_bin):
        return False
    try:
        result = subprocess.run(
            [ryzenadj_bin, *RYZENADJ_OPTION_A_ARGS],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def apply_gpu_vram_pin(card_paths: Iterable[str] = DRM_CARD_PATHS) -> bool:
    """Pin GPU VRAM (MCLK) to 1.2 GHz (State 3) and SCLK to State 1 (~700-750 MHz)."""
    try:
        for card in card_paths:
            dpm_level_path = os.path.join(card, "power_dpm_force_performance_level")
            dpm_mclk_path = os.path.join(card, "pp_dpm_mclk")
            dpm_sclk_path = os.path.join(card, "pp_dpm_sclk")
            if os.path.exists(dpm_level_path) and os.path.exists(dpm_mclk_path):
                with open(dpm_level_path, "w", encoding="utf-8") as f:
                    f.write("manual")
                with open(dpm_mclk_path, "w", encoding="utf-8") as f:
                    f.write("3")
                if os.path.exists(dpm_sclk_path):
                    with open(dpm_sclk_path, "w", encoding="utf-8") as f:
                        f.write("1")
                return True
    except OSError:
        pass
    return False


def enable_cpu_boost(boost_path: str = CPU_BOOST_PATH) -> bool:
    """Ensure CPU boost is enabled so cores dynamically boost to ~2.60 - 3.05 GHz."""
    try:
        if os.path.exists(boost_path):
            with open(boost_path, "w", encoding="utf-8") as f:
                f.write("1")
            return True
    except OSError:
        pass
    return False


def write_ec_registers(
    ec_file: BinaryIO,
    register_values: Dict[int, bytes] = EC_REGISTER_VALUES,
) -> None:
    """Write battery presence flag and static/dynamic DSDT battery fields into EC RAM."""
    ec_file.seek(0x80)
    b80 = ec_file.read(1)
    curr_80 = b80[0] if b80 else 0
    ec_file.seek(0x80)
    ec_file.write(bytes([curr_80 | 0x03]))

    for offset, payload in register_values.items():
        ec_file.seek(offset)
        ec_file.write(payload)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="EC RAM battery emulator and Ryzen SMU Option A (35W/70A) patcher daemon."
    )
    parser.add_argument(
        "--ec-interval",
        type=float,
        default=0.02,
        help="EC RAM refresh interval in seconds (default: 0.02 / 50 Hz).",
    )
    parser.add_argument(
        "--power-interval",
        type=float,
        default=3.0,
        help="Ryzen SMU and GPU DPM re-application interval in seconds (default: 3.0).",
    )
    return parser.parse_args(argv)


def run_daemon(ec_interval: float = 0.02, power_interval: float = 3.0) -> int:
    if ec_interval <= 0 or power_interval <= 0:
        print("Error: --ec-interval and --power-interval must be positive.", file=sys.stderr)
        return 2

    ec_path = ensure_ec_path()
    if not ec_path:
        print("Error: EC debug node not found! Make sure debugfs is mounted.", file=sys.stderr)
        return 1

    print(f"EC Voltage & Fast PPT Patcher active on {ec_path}...")
    latency_fd = lock_cpu_dma_latency()

    apply_fast_ppt()
    apply_gpu_vram_pin()
    enable_cpu_boost()
    last_power_time = time.monotonic()

    running = True

    def stop_handler(_sig: int, _frame: object) -> None:
        nonlocal running
        running = False
        print("EC Voltage Patcher stopping...")

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)

    try:
        with open(ec_path, "r+b", buffering=0) as ec_file:
            while running:
                write_ec_registers(ec_file)

                now = time.monotonic()
                if now - last_power_time >= power_interval:
                    apply_fast_ppt()
                    apply_gpu_vram_pin()
                    enable_cpu_boost()
                    last_power_time = now

                time.sleep(ec_interval)
    except OSError as exc:
        print(f"EC Patcher Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if latency_fd is not None:
            try:
                os.close(latency_fd)
            except OSError:
                pass

    print("EC Voltage Patcher stopped cleanly.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    return run_daemon(ec_interval=args.ec_interval, power_interval=args.power_interval)


if __name__ == "__main__":
    sys.exit(main())

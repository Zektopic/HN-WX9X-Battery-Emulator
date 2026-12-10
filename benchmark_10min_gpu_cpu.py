#!/usr/bin/env python3
"""
10-Minute Continuous Benchmark & Telemetry Monitor:
Simultaneous Full CPU BOINC (6 AVX threads) + GPU BOINC (PrimeGrid Genefer OpenCL) + Frigate NVR.
Monitors thermal stability, CPU scaling, GPU clocks, memory allocation, and 400 MHz throttling.
"""

import argparse
import os
import re
import subprocess
import sys
import time
from typing import List, Optional, Sequence, Tuple

DURATION = 600  # 10 minutes
INTERVAL = 1.0  # 1 second sampling interval
TCTL_RE = re.compile(r"Tctl:\s*\+?(-?\d+(?:\.\d+)?)")


def get_freqs(cpuinfo_path: str = "/proc/cpuinfo") -> List[float]:
    with open(cpuinfo_path, encoding="utf-8") as f:
        return [float(line.split(":")[1]) for line in f if "cpu MHz" in line]


def parse_tctl_from_sensors(output: str) -> float:
    for line in output.splitlines():
        match = TCTL_RE.search(line)
        if match:
            return float(match.group(1))
    return 0.0


def get_temp() -> float:
    try:
        out = subprocess.check_output(["sensors"], stderr=subprocess.DEVNULL, timeout=5).decode()
        return parse_tctl_from_sensors(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0


def parse_active_dpm_clock(text: str) -> str:
    for line in text.splitlines():
        if "*" in line:
            parts = line.strip().split()
            if len(parts) >= 2:
                return parts[1]
    return "N/A"


def get_gpu_clocks(drm_dir: str = "/sys/class/drm/card0/device") -> Tuple[str, str]:
    sclk = "N/A"
    mclk = "N/A"
    try:
        with open(os.path.join(drm_dir, "pp_dpm_sclk"), encoding="utf-8") as f:
            sclk = parse_active_dpm_clock(f.read())
        with open(os.path.join(drm_dir, "pp_dpm_mclk"), encoding="utf-8") as f:
            mclk = parse_active_dpm_clock(f.read())
    except OSError:
        pass
    return sclk, mclk


def get_gpu_mem(drm_dir: str = "/sys/class/drm/card0/device") -> Tuple[float, float]:
    vram_mb = 0.0
    gtt_mb = 0.0
    try:
        with open(os.path.join(drm_dir, "mem_info_vis_vram_used"), encoding="utf-8") as f:
            vram_mb = int(f.read().strip()) / (1024 * 1024)
        with open(os.path.join(drm_dir, "mem_info_gtt_used"), encoding="utf-8") as f:
            gtt_mb = int(f.read().strip()) / (1024 * 1024)
    except (OSError, ValueError):
        pass
    return vram_mb, gtt_mb


def check_genefer() -> bool:
    try:
        out = subprocess.check_output(
            ["pgrep", "-f", "genefer"], stderr=subprocess.DEVNULL, timeout=5
        ).decode().strip()
        return bool(out)
    except (OSError, subprocess.SubprocessError):
        return False


def set_boinc_gpu_mode(mode: str) -> bool:
    """Set BOINC GPU mode without hardcoded credentials (direct or passwordless sudo)."""
    cmds = [["boinccmd", "--set_gpu_mode", mode]]
    if os.geteuid() != 0:
        cmds.append(["sudo", "-n", "boinccmd", "--set_gpu_mode", mode])

    for cmd in cmds:
        try:
            result = subprocess.run(
                cmd,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if result.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="10-minute continuous GPU/CPU benchmark & telemetry monitor."
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=DURATION,
        help=f"Benchmark duration in seconds (default: {DURATION}).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=INTERVAL,
        help=f"Sampling interval in seconds (default: {INTERVAL}).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.duration <= 0 or args.interval <= 0:
        print("Error: --duration and --interval must be positive.", file=sys.stderr)
        return 2

    print("=" * 70)
    print("STARTING 10-MINUTE BENCHMARK: CPU BOINC + GPU BOINC + FRIGATE NVR")
    print(f"Target Duration: {args.duration:g} seconds | Sampling Rate: {args.interval:g}s")
    print("=" * 70)

    if not set_boinc_gpu_mode("always"):
        print(
            "Warning: Could not set BOINC GPU mode automatically "
            "(run as root or configure passwordless sudo for boinccmd).",
            file=sys.stderr,
        )

    all_avg_freqs: List[float] = []
    all_temps: List[float] = []
    drops_400 = 0
    total_samples = 0
    start_time = time.monotonic()
    next_log_time = start_time + 30.0

    try:
        while True:
            now = time.monotonic()
            elapsed = now - start_time
            if elapsed >= args.duration:
                break

            freqs = get_freqs()
            temp = get_temp()
            sclk, mclk = get_gpu_clocks()
            vram_mb, gtt_mb = get_gpu_mem()
            genefer_alive = check_genefer()

            if freqs:
                avg_freq = sum(freqs) / len(freqs)
                min_freq = min(freqs)
                max_freq = max(freqs)
                all_avg_freqs.append(avg_freq)
                if any(f <= 450.0 for f in freqs):
                    drops_400 += 1
            else:
                avg_freq = min_freq = max_freq = 0.0

            if temp > 0:
                all_temps.append(temp)

            total_samples += 1

            if now >= next_log_time or total_samples == 1:
                next_log_time = now + 30.0
                print(
                    f"[{elapsed:5.1f}s / {args.duration:g}s] Tctl: {temp:4.1f}°C | "
                    f"CPU Avg: {avg_freq:6.1f} MHz (Min: {min_freq:6.1f}, Max: {max_freq:6.1f}) | "
                    f"GPU SCLK: {sclk:>7} | MCLK: {mclk:>7} | VRAM: {vram_mb:5.0f}MB | "
                    f"GTT: {gtt_mb:5.0f}MB | Drops: {drops_400} | "
                    f"Genefer: {'RUNNING' if genefer_alive else 'STOPPED'}"
                )

            if temp >= 86.0:
                print(f"\n[EMERGENCY FAILSAFE] Temp reached {temp}°C! Suspending GPU mode...")
                if not set_boinc_gpu_mode("never"):
                    print(
                        "Warning: Failed to suspend BOINC GPU mode via boinccmd.",
                        file=sys.stderr,
                    )
                break

            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\nBenchmark interrupted by user.")

    total_time = time.monotonic() - start_time

    print("\n" + "=" * 70)
    print("10-MINUTE BENCHMARK COMPLETED — FINAL TELEMETRY REPORT")
    print("=" * 70)
    print(f"Actual Test Duration:    {total_time:.2f} seconds ({total_samples} samples)")
    if all_avg_freqs:
        print(f"CPU Average Frequency:   {sum(all_avg_freqs)/len(all_avg_freqs):.1f} MHz")
        print(f"CPU Min Frequency:       {min(all_avg_freqs):.1f} MHz")
        print(f"CPU Max Frequency:       {max(all_avg_freqs):.1f} MHz")
    if all_temps:
        print(f"Tctl Temperature Avg:    {sum(all_temps)/len(all_temps):.2f}°C")
        print(f"Tctl Temperature Min:    {min(all_temps):.1f}°C")
        print(f"Tctl Temperature Max:    {max(all_temps):.1f}°C")
    drop_pct = (drops_400 / total_samples) * 100 if total_samples > 0 else 0.0
    print(f"400 MHz Throttling Hits: {drops_400} / {total_samples} ({drop_pct:.2f}%)")
    print(f"GPU Genefer Status:      {'Still running' if check_genefer() else 'Exited'}")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())

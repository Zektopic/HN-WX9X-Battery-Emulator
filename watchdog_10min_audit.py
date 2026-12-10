#!/usr/bin/env python3
"""
10-Minute Comprehensive System Watchdog & Telemetry Auditor.

Monitors:
  - CPU frequencies across all threads (detects any 400 MHz throttling)
  - GPU Core (SCLK), VRAM (MCLK), Busy %, VRAM & GTT allocations
  - Tctl Junction Temperature & Headroom vs 84C/88C SMU ceiling
  - BOINC OpenCL Genefer execution progress & stability
  - Frigate NVR & FFmpeg camera stream continuity
  - Kernel dmesg logs for panics, resets, MCEs, or thermal alarms
"""

import argparse
import os
import re
import subprocess
import sys
import time
from typing import List, Optional, Sequence, Tuple

DURATION = 600  # 10 minutes
INTERVAL = 1.0  # 1.0 second per sample
TCTL_RE = re.compile(r"Tctl:\s*\+?(-?\d+(?:\.\d+)?)")
DPM_MHZ_RE = re.compile(r"(\d+)\s*mhz", re.IGNORECASE)
DMESG_ERROR_KEYWORDS = (
    "panic",
    "error",
    "oops",
    "bug",
    "mce",
    "warn",
    "throttl",
    "wedged",
)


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


def parse_active_dpm_mhz(text: str) -> int:
    for line in text.splitlines():
        if "*" in line:
            match = DPM_MHZ_RE.search(line)
            if match:
                return int(match.group(1))
    return 0


def get_gpu_metrics(drm_dir: str = "/sys/class/drm/card0/device") -> Tuple[int, int, int, float, float]:
    sclk = 0
    mclk = 0
    busy = 0
    vram_mb = 0.0
    gtt_mb = 0.0
    try:
        with open(os.path.join(drm_dir, "pp_dpm_sclk"), encoding="utf-8") as f:
            sclk = parse_active_dpm_mhz(f.read())
        with open(os.path.join(drm_dir, "pp_dpm_mclk"), encoding="utf-8") as f:
            mclk = parse_active_dpm_mhz(f.read())
        with open(os.path.join(drm_dir, "gpu_busy_percent"), encoding="utf-8") as f:
            busy = int(f.read().strip())
        with open(os.path.join(drm_dir, "mem_info_vis_vram_used"), encoding="utf-8") as f:
            vram_mb = int(f.read().strip()) / (1024 * 1024)
        with open(os.path.join(drm_dir, "mem_info_gtt_used"), encoding="utf-8") as f:
            gtt_mb = int(f.read().strip()) / (1024 * 1024)
    except (OSError, ValueError):
        pass
    return sclk, mclk, busy, vram_mb, gtt_mb


def get_process_stats() -> Tuple[bool, Optional[str], bool, int]:
    genefer_alive = False
    genefer_pid: Optional[str] = None
    frigate_alive = False
    ffmpeg_count = 0

    try:
        g_out = subprocess.check_output(
            ["pgrep", "-f", "genefer"], stderr=subprocess.DEVNULL, timeout=5
        ).decode().strip()
        if g_out:
            genefer_alive = True
            genefer_pid = g_out.splitlines()[0]
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        f_out = subprocess.check_output(
            ["pgrep", "-f", "frigate.detecto"], stderr=subprocess.DEVNULL, timeout=5
        ).decode().strip()
        if f_out:
            frigate_alive = True
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        ff_out = subprocess.check_output(
            ["pgrep", "-c", "-f", "ffmpeg"], stderr=subprocess.DEVNULL, timeout=5
        ).decode().strip()
        ffmpeg_count = int(ff_out)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    return genefer_alive, genefer_pid, frigate_alive, ffmpeg_count


def get_dmesg_lines() -> Optional[List[str]]:
    """Read kernel dmesg lines without hardcoded credentials."""
    cmds = [["dmesg"]]
    if os.geteuid() != 0:
        cmds.append(["sudo", "-n", "dmesg"])

    for cmd in cmds:
        try:
            out = subprocess.check_output(
                cmd, stderr=subprocess.DEVNULL, timeout=5
            ).decode(errors="replace")
            return out.splitlines()
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def filter_dmesg_errors(lines: Sequence[str]) -> List[str]:
    return [
        line
        for line in lines
        if any(keyword in line.lower() for keyword in DMESG_ERROR_KEYWORDS)
    ]


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="10-minute comprehensive system watchdog & telemetry auditor."
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=DURATION,
        help=f"Audit duration in seconds (default: {DURATION}).",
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

    print("=" * 80)
    print("STARTING 10-MINUTE SYSTEM WATCHDOG & TELEMETRY AUDIT")
    print(f"Target Duration: {args.duration:g} seconds | Sampling Interval: {args.interval:g}s")
    print("Workload: Full BOINC CPU (6 AVX threads) + BOINC GPU (Genefer OpenCL) + Frigate NVR")
    print("Power Profile: 35W STAPM / 35W Fast PPT (Option A) on 100W USB-PD Charger")
    print("=" * 80)

    initial_dmesg = get_dmesg_lines()
    dmesg_available = initial_dmesg is not None
    initial_dmesg_count = len(initial_dmesg) if initial_dmesg is not None else 0
    if not dmesg_available:
        print(
            "Note: dmesg requires elevated privileges; run as root for kernel dmesg auditing.",
            file=sys.stderr,
        )

    all_cpu_avgs: List[float] = []
    all_cpu_mins: List[float] = []
    all_cpu_maxs: List[float] = []
    all_temps: List[float] = []
    all_sclks: List[int] = []
    all_mclks: List[int] = []
    all_busys: List[int] = []
    all_vram: List[float] = []
    all_gtt: List[float] = []
    throttle_400_hits = 0
    total_samples = 0

    start_time = time.monotonic()
    next_log = start_time + 30.0

    try:
        while True:
            now = time.monotonic()
            elapsed = now - start_time
            if elapsed >= args.duration:
                break

            freqs = get_freqs()
            temp = get_temp()
            sclk, mclk, busy, vram_mb, gtt_mb = get_gpu_metrics()
            genefer_alive, _genefer_pid, _frigate_alive, ffmpeg_count = get_process_stats()

            if freqs:
                avg_freq = sum(freqs) / len(freqs)
                min_freq = min(freqs)
                max_freq = max(freqs)
                all_cpu_avgs.append(avg_freq)
                all_cpu_mins.append(min_freq)
                all_cpu_maxs.append(max_freq)
                if any(f <= 450.0 for f in freqs):
                    throttle_400_hits += 1
            else:
                avg_freq = min_freq = 0.0

            if temp > 0:
                all_temps.append(temp)
            if sclk > 0:
                all_sclks.append(sclk)
            if mclk > 0:
                all_mclks.append(mclk)
            all_busys.append(busy)
            all_vram.append(vram_mb)
            all_gtt.append(gtt_mb)

            total_samples += 1

            if now >= next_log or total_samples == 1:
                next_log = now + 30.0
                print(
                    f"[{elapsed:5.1f}s / {args.duration:g}s] Tctl: {temp:4.1f}°C | "
                    f"CPU: {avg_freq:6.1f} MHz (Min: {min_freq:6.1f}) | "
                    f"GPU: {sclk:4d}MHz ({busy:3d}% busy) | "
                    f"VRAM: {mclk:4d}MHz ({vram_mb:4.0f}MB) | "
                    f"Genefer: {'RUNNING' if genefer_alive else 'STOPPED'} | "
                    f"FFmpeg: {ffmpeg_count} | 400MHz Drops: {throttle_400_hits}"
                )

            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\nWatchdog interrupted by user.")

    total_time = time.monotonic() - start_time

    final_dmesg = get_dmesg_lines() if dmesg_available else None
    if final_dmesg is not None and len(final_dmesg) >= initial_dmesg_count:
        new_dmesg_lines = final_dmesg[initial_dmesg_count:]
    else:
        new_dmesg_lines = []
    error_lines = filter_dmesg_errors(new_dmesg_lines)

    print("\n" + "=" * 80)
    print("10-MINUTE SYSTEM WATCHDOG AUDIT COMPLETED — FINAL AGGREGATE REPORT")
    print("=" * 80)
    print(f"Total Test Duration:       {total_time:.2f} seconds ({total_samples} samples)")
    if all_cpu_avgs:
        print(f"CPU Average Frequency:     {sum(all_cpu_avgs)/len(all_cpu_avgs):.1f} MHz")
        print(f"CPU Minimum Frequency:     {min(all_cpu_mins):.1f} MHz")
        print(f"CPU Maximum Frequency:     {max(all_cpu_maxs):.1f} MHz")
    else:
        print("CPU Frequency Telemetry:   N/A")

    if all_temps:
        print(
            f"Tctl Core Temperature Avg: {sum(all_temps)/len(all_temps):.2f}°C "
            f"(Min: {min(all_temps):.1f}°C, Max: {max(all_temps):.1f}°C)"
        )
        print(f"Thermal Headroom below 84C:{84.0 - max(all_temps):.1f}°C")
    else:
        print("Tctl Core Temperature Avg: N/A")

    drop_pct = (throttle_400_hits / total_samples) * 100 if total_samples > 0 else 0.0
    print(f"400 MHz Throttling Drops:  {throttle_400_hits} / {total_samples} ({drop_pct:.2f}%)")
    print(f"GPU Core SCLK Average:     {sum(all_sclks)/len(all_sclks) if all_sclks else 0:.1f} MHz")
    print(
        f"GPU VRAM MCLK Average:     "
        f"{sum(all_mclks)/len(all_mclks) if all_mclks else 0:.1f} MHz (Pinned to 1200 MHz)"
    )
    print(f"GPU Busy Utilization Avg:  {sum(all_busys)/len(all_busys) if all_busys else 0:.1f}%")
    print(
        f"GPU VRAM Used Avg:         "
        f"{sum(all_vram)/len(all_vram) if all_vram else 0:.1f} MB (Dedicated)"
    )
    print(
        f"GPU GTT Used Avg:          "
        f"{sum(all_gtt)/len(all_gtt) if all_gtt else 0:.1f} MB (Dynamic Shared)"
    )
    g_alive, g_pid, f_alive, ff_count = get_process_stats()
    print(f"BOINC Genefer Status:      {'ACTIVE (PID ' + str(g_pid) + ')' if g_alive else 'STOPPED'}")
    print(f"Frigate Detector Status:   {'ACTIVE' if f_alive else 'STOPPED'}")
    print(f"Frigate FFmpeg Streams:    {ff_count} active camera decoders")
    if not dmesg_available or final_dmesg is None:
        print("Kernel Dmesg Audit:        SKIPPED (insufficient permissions)")
    else:
        print(f"New Kernel Dmesg Entries:  {len(new_dmesg_lines)} lines")
        print(f"Kernel Hardware Errors:    {len(error_lines)} errors/panics")
        if error_lines:
            print("Detected Kernel Errors:")
            for err in error_lines[:10]:
                print("  - " + err)
        else:
            print("Kernel Status:             CLEAN (Zero panics, zero resets, zero MCE errors)")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main())

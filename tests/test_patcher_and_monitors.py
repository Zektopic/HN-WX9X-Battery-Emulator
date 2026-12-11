"""Unit tests for EC patcher, benchmark monitor, and watchdog audit scripts."""

import io
import os
import struct
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import benchmark_10min_gpu_cpu as bench
import ec_voltage_patcher as patcher
import watchdog_10min_audit as watchdog


def test_ec_register_values_match_dsdt_spec():
    expected = {
        0x84: 3610,   # BTDC
        0x86: 11400,  # BTDV
        0x88: 3610,   # BTFC
        0x90: 12500,  # BAPV
        0x92: 2888,   # BARC
        0x94: 3610,   # BFCC
        0x9A: 2980,   # BTEM
    }
    for offset, expected_val in expected.items():
        raw = patcher.EC_REGISTER_VALUES[offset]
        assert struct.unpack("<H", raw)[0] == expected_val


def test_write_ec_registers_preserves_high_bits_at_0x80():
    buf = io.BytesIO(bytearray(256))
    buf.seek(0x80)
    buf.write(bytes([0xA0]))

    patcher.write_ec_registers(buf)

    data = buf.getvalue()
    assert data[0x80] == 0xA3
    assert struct.unpack_from("<H", data, 0x84)[0] == 3610
    assert struct.unpack_from("<H", data, 0x86)[0] == 11400
    assert struct.unpack_from("<H", data, 0x88)[0] == 3610
    assert struct.unpack_from("<H", data, 0x90)[0] == 12500
    assert struct.unpack_from("<H", data, 0x92)[0] == 2888
    assert struct.unpack_from("<H", data, 0x94)[0] == 3610
    assert struct.unpack_from("<H", data, 0x9A)[0] == 2980


def test_apply_fast_ppt_missing_binary(tmp_path):
    assert patcher.apply_fast_ppt(str(tmp_path / "missing_ryzenadj")) is False


def test_apply_fast_ppt_invokes_ryzenadj_option_a(tmp_path):
    fake_bin = tmp_path / "ryzenadj"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    with patch("ec_voltage_patcher.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        assert patcher.apply_fast_ppt(str(fake_bin)) is True
        called_cmd = mock_run.call_args[0][0]
        assert called_cmd[0] == str(fake_bin)
        assert "--stapm-limit=35000" in called_cmd
        assert "--fast-limit=35000" in called_cmd
        assert "--vrmmax-current=70000" in called_cmd
        assert "--tctl-temp=88" in called_cmd
        assert "--prochot-deassertion-ramp=1" in called_cmd


def test_apply_gpu_vram_pin_writes_sysfs_nodes(tmp_path):
    card_dir = tmp_path / "card0" / "device"
    card_dir.mkdir(parents=True)
    dpm_level = card_dir / "power_dpm_force_performance_level"
    dpm_mclk = card_dir / "pp_dpm_mclk"
    dpm_sclk = card_dir / "pp_dpm_sclk"
    dpm_level.write_text("auto", encoding="utf-8")
    dpm_mclk.write_text("0: 667Mhz *\n3: 1200Mhz\n", encoding="utf-8")
    dpm_sclk.write_text("0: 200Mhz *\n1: 750Mhz\n", encoding="utf-8")

    assert patcher.apply_gpu_vram_pin([str(card_dir)]) is True
    assert dpm_level.read_text(encoding="utf-8") == "manual"
    assert dpm_mclk.read_text(encoding="utf-8") == "3"
    assert dpm_sclk.read_text(encoding="utf-8") == "1"


def test_enable_cpu_boost(tmp_path):
    boost_file = tmp_path / "boost"
    boost_file.write_text("0", encoding="utf-8")
    assert patcher.enable_cpu_boost(str(boost_file)) is True
    assert boost_file.read_text(encoding="utf-8") == "1"


def test_parse_tctl_from_sensors_handles_standard_and_annotated_lines():
    sample = (
        "k10temp-pci-00c3\n"
        "Adapter: PCI adapter\n"
        "Tctl:         +71.2°C  (high = +70.0°C)\n"
    )
    assert bench.parse_tctl_from_sensors(sample) == 71.2
    assert watchdog.parse_tctl_from_sensors(sample) == 71.2
    assert bench.parse_tctl_from_sensors("no temp here") == 0.0


def test_parse_active_dpm_clock_and_mhz():
    sclk_text = "0: 200Mhz\n1: 750Mhz *\n2: 1200Mhz\n"
    assert bench.parse_active_dpm_clock(sclk_text) == "750Mhz"
    assert watchdog.parse_active_dpm_mhz(sclk_text) == 750
    assert bench.parse_active_dpm_clock("empty") == "N/A"
    assert watchdog.parse_active_dpm_mhz("empty") == 0


def test_get_freqs_and_gpu_metrics(tmp_path):
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text("processor\t: 0\ncpu MHz\t\t: 2850.123\nprocessor\t: 1\ncpu MHz\t\t: 2910.456\n")
    assert bench.get_freqs(str(cpuinfo)) == [2850.123, 2910.456]
    assert watchdog.get_freqs(str(cpuinfo)) == [2850.123, 2910.456]

    drm_dir = tmp_path / "drm"
    drm_dir.mkdir()
    (drm_dir / "pp_dpm_sclk").write_text("1: 750Mhz *\n", encoding="utf-8")
    (drm_dir / "pp_dpm_mclk").write_text("3: 1200Mhz *\n", encoding="utf-8")
    (drm_dir / "gpu_busy_percent").write_text("98\n", encoding="utf-8")
    (drm_dir / "mem_info_vis_vram_used").write_text(str(512 * 1024 * 1024), encoding="utf-8")
    (drm_dir / "mem_info_gtt_used").write_text(str(256 * 1024 * 1024), encoding="utf-8")

    sclk, mclk, busy, vram_mb, gtt_mb = watchdog.get_gpu_metrics(str(drm_dir))
    assert (sclk, mclk, busy, vram_mb, gtt_mb) == (750, 1200, 98, 512.0, 256.0)
    assert bench.get_gpu_clocks(str(drm_dir)) == ("750Mhz", "1200Mhz")
    assert bench.get_gpu_mem(str(drm_dir)) == (512.0, 256.0)


def test_filter_dmesg_errors():
    lines = [
        "[    1.000] usb 1-1: new high-speed USB device",
        "[    2.000] amdgpu 0000:03:00.0: GPU wedged!",
        "[    3.000] mce: Hardware Error detected",
    ]
    assert watchdog.filter_dmesg_errors(lines) == lines[1:]


def test_benchmark_and_watchdog_reject_non_positive_args():
    assert bench.main(["--duration", "0"]) == 2
    assert watchdog.main(["--interval", "-1"]) == 2
    assert patcher.main(["--ec-interval", "0"]) == 2

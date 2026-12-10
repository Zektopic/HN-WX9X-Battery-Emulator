# Security Policy

## Supported Scope

This repository provides Linux userspace automation, monitoring scripts, documentation, and an ESP32 SMBus firmware sketch for Huawei MateBook D (`HN-WX9X`, AMD Ryzen Picasso) battery emulation and SMU power tuning.

## Reporting a Vulnerability

If you discover a security vulnerability (for example, privilege escalation in systemd/shell scripts, unsafe command execution, or credential exposure):

1. **Do not** open a public GitHub issue with exploit details.
2. Report it privately via GitHub Security Advisories ("Report a vulnerability" under the **Security** tab of `Zektopic/HN-WX9X-Battery-Emulator`).
3. Include a clear description of the affected file(s), reproduction steps, and suggested remediation if available.

## Operational & Hardware Safety Notes

- `ec_voltage_patcher.py` writes directly to `/sys/kernel/debug/ec/ec0/io` and invokes `ryzenadj` as `root`. Always review script contents before installing the systemd service.
- Verify hardware polarity, GND continuity, and 3.3V SMBus logic levels with a multimeter before connecting an ESP32 or 18650 pack to a laptop motherboard.

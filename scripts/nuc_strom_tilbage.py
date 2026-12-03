#!/usr/bin/env python3
"""Værten skal tænde selv når strømmen kommer tilbage efter et svigt.

Kender to chipsæt (bit 0 = AFTERG3_EN ved offset 0xA4 på begge):
- OptiPlex 3040 (hovedmaskine fra 27/11, Skylake H110): PMC D31:F2
  8086:a121, GEN_PMCON_B. Write-1-to-clear: bit 1 PWR_FLR, 2 RTC_BATTERY_DEAD,
  9 HOST_RST_STS, 14 SUS_PWR_FLR. Målt 27/11: 0x1808 = tænder (BIOS-token
  0x00a3 AC recovery On sat 27/11).
- NUC5i5RYB (Broadwell-U PCH-LP, LPC 8086:9cc3). Chipsættets GEN_PMCON_3
(LPC D31:F0, offset 0xA4) bit 0 = AFTERG3_EN: 0 = boot når strømmen kommer
tilbage, 1 = bliv slukket (S5). Målt 2026-11-01: 0x3809, dvs. BIOS står på
"Stay Off" og huset var uden HA efter hvert strømsvigt (ingen UPS).

Bitten ligger i RTC-brønden (CMOS-batteriet holder den gennem svigtet), men
BIOS skriver sin egen værdi ved hver boot → sensoren kører ved HA-start og
hver time og retter den kun når den står forkert (value-compare). Bit 1-2 er
write-1-to-clear statusbits og skrives som 0 (= rør ikke). Fortryd: skriv
bit 0 = 1 eller genstart værten. Den permanente løsning er BIOS (F2 → Power →
After Power Failure = Power On); så skriver scriptet aldrig.

Udskrift (JSON): {"tilstand": "taender"|"slukket"|"ukendt", "rettet": bool, ...}
"""

import json
import sys

OFFSET = 0xA4
AFTERG3_EN = 0x0001
# (sysfs-config, (vendor, device), write-1-to-clear-bits i de 16 bit vi skriver)
CHIPS = [
    ("/sys/bus/pci/devices/0000:00:1f.2/config", (0x8086, 0xA121), 0x4206),  # OptiPlex
    ("/sys/bus/pci/devices/0000:00:1f.0/config", (0x8086, 0x9CC3), 0x0006),  # NUC
]


def find_chip():
    fundet = []
    for config, chip_id, rwc in CHIPS:
        try:
            with open(config, "rb") as f:
                hdr = f.read(4)
        except OSError:
            continue
        ids = (int.from_bytes(hdr[0:2], "little"), int.from_bytes(hdr[2:4], "little"))
        if ids == chip_id:
            return config, rwc, None
        fundet.append(f"{ids[0]:04x}:{ids[1]:04x}")
    return None, None, "ukendt chipsæt " + ",".join(fundet)


def main() -> int:
    ud = {"tilstand": "ukendt", "rettet": False}
    try:
        config, rwc, fejl = find_chip()
        if fejl:
            ud["fejl"] = fejl
            print(json.dumps(ud, ensure_ascii=False))
            return 0
        with open(config, "rb") as f:
            cfg = f.read(256)
        val = int.from_bytes(cfg[OFFSET : OFFSET + 2], "little")
        ud["register_foer"] = f"0x{val:04x}"
        ud["stroemsvigt_flag"] = bool(val & 0x0002)
        ud["cmos_doed_flag"] = bool(val & 0x0004)
        if val & AFTERG3_EN:
            ny = val & ~AFTERG3_EN & ~rwc & 0xFFFF
            with open(config, "r+b") as f:
                f.seek(OFFSET)
                f.write(ny.to_bytes(2, "little"))
            with open(config, "rb") as f:
                f.seek(OFFSET)
                val = int.from_bytes(f.read(2), "little")
            ud["rettet"] = True
        ud["register"] = f"0x{val:04x}"
        ud["tilstand"] = "slukket" if val & AFTERG3_EN else "taender"
    except OSError as e:
        ud["fejl"] = str(e)
    print(json.dumps(ud))
    return 0


if __name__ == "__main__":
    sys.exit(main())

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gcc_size


LINKER_SCRIPT = """
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x08000000, LENGTH = 0x80000
  RAM (xrw)   : ORIGIN = 0x20000000, LENGTH = 128K
  CCMRAM      : org = 0x10000000, len = 64 K
  BKPSRAM (rw): o = 1073889280, l = 4096
}
"""

BERKELEY = (
    "   text\t   data\t    bss\t    dec\t    hex\tfilename\n"
    "  65536\t   1024\t  15360\t  81920\t  14000\tapp.elf\n"
)
SYSV = "app.elf  :\nsection   size        addr\n.text    65536   134217728\n"


class LinkerScriptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.ld = self.dir / "app.ld"
        self.ld.write_text(LINKER_SCRIPT, encoding="utf-8")

    def test_hex_decimal_suffix_and_abbreviated_regions(self):
        regions = gcc_size._parse_linker_script(str(self.ld))
        self.assertEqual(regions["FLASH"], {"origin": 0x08000000, "length": 0x80000})
        self.assertEqual(regions["RAM"], {"origin": 0x20000000, "length": 128 * 1024})
        self.assertEqual(regions["CCMRAM"], {"origin": 0x10000000, "length": 64 * 1024})
        self.assertEqual(regions["BKPSRAM"], {"origin": 0x40024000, "length": 4096})

    def test_analyze_reports_usage_against_hex_flash_length(self):
        elf = self.dir / "app.elf"
        elf.write_bytes(b"\x7fELF")
        with patch.object(
            gcc_size.subprocess, "run",
            side_effect=[
                subprocess.CompletedProcess([], 0, BERKELEY, ""),
                subprocess.CompletedProcess([], 0, SYSV, ""),
            ],
        ):
            result = gcc_size.analyze(str(elf), "arm-none-eabi-", "", str(self.ld))

        self.assertEqual(result["status"], "ok", result)
        summary = result["summary"]
        self.assertEqual(summary["flash_total"], 0x80000)
        self.assertEqual(summary["flash_percent"], 12.7)
        self.assertEqual(summary["ram_total"], 128 * 1024)
        self.assertEqual(summary["ram_percent"], 12.5)


if __name__ == "__main__":
    unittest.main()

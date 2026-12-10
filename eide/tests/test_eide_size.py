from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import eide_size


SIZE_OUTPUT = (
    "   text\t   data\t    bss\t    dec\t    hex\tfilename\n"
    "   1234\t     56\t    789\t   2079\t    81f\tapp.elf\n"
)


class SizeAnalyzeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.elf = Path(temp.name) / "app.elf"
        self.elf.write_bytes(b"\x7fELF")

    def test_size_tool_output_is_parsed(self):
        with patch.object(
            eide_size.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, SIZE_OUTPUT, ""),
        ) as run:
            result = eide_size.run_size_analyze(str(self.elf), "arm-none-eabi-size")

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(run.call_args.args[0], ["arm-none-eabi-size", str(self.elf.resolve())])
        metrics = result["metrics"]
        self.assertEqual((metrics["text"], metrics["data"], metrics["bss"]), (1234, 56, 789))
        self.assertEqual(metrics["flash_bytes"], 1290)
        self.assertEqual(metrics["ram_bytes"], 845)

    def test_compare_reports_delta(self):
        after = SIZE_OUTPUT.replace("   1234\t", "   1300\t")
        with patch.object(
            eide_size.subprocess, "run",
            side_effect=[
                subprocess.CompletedProcess([], 0, SIZE_OUTPUT, ""),
                subprocess.CompletedProcess([], 0, after, ""),
            ],
        ):
            result = eide_size.run_size_compare(str(self.elf), str(self.elf), "arm-none-eabi-size")

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["metrics"]["delta"]["text_delta"], 66)


if __name__ == "__main__":
    unittest.main()

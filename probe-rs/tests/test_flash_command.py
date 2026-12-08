from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from probe_rs_exec import build_command


class FlashCommandTests(unittest.TestCase):
    def flash(self, name, chip="esp32c3", address=""):
        with tempfile.TemporaryDirectory() as directory:
            firmware = Path(directory) / name
            firmware.write_bytes(b"\0")
            params = {"exe": "probe-rs", "chip": chip, "file": str(firmware)}
            args = SimpleNamespace(chip_erase=False, verify=False, address=address)
            return build_command("flash", params, args), str(firmware)

    def test_elf_uses_the_chip_default_image_format(self):
        # probe-rs flashes ELF files for ESP32 chips as ESP-IDF images unless a format is forced.
        for name in ("app.elf", "app.axf", "app"):
            with self.subTest(name=name):
                cmd, firmware = self.flash(name)
                self.assertNotIn("--binary-format", cmd)
                self.assertEqual(cmd, ["probe-rs", "download", "--non-interactive", "--chip", "esp32c3", firmware])

    def test_raw_images_keep_an_explicit_format(self):
        cmd, firmware = self.flash("app.hex", chip="STM32F103C8")
        self.assertEqual(cmd[-3:], ["--binary-format", "hex", firmware])
        cmd, firmware = self.flash("app.bin", chip="STM32F103C8", address="0x08000000")
        self.assertEqual(cmd[-5:], ["--binary-format", "bin", "--base-address", "0x08000000", firmware])
        cmd, firmware = self.flash("app.uf2", chip="RP2040")
        self.assertEqual(cmd[-3:], ["--binary-format", "uf2", firmware])


if __name__ == "__main__":
    unittest.main()

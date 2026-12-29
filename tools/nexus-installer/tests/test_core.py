#!/usr/bin/env python3
"""Testes do núcleo do instalador, sem hardware: python -m unittest discover -s tests"""

import hashlib
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nexus_core as core

TOKEN = "a" * 64
WIFI_PASSWORD = "senha-super-secreta"
LMK = "b" * 32
PMK = "c" * 32


def make_package(profile="devkit-central", version="1.1.3", chip="esp32",
                 flash="4MB", nvs=True, binary=None):
    binary = binary if binary is not None else b"\x00" * 0x9000 + b"\xff" * 0x5000 + b"\x42" * 4096
    manifest = {
        "profile": profile, "version": version, "chip": chip, "flashSize": flash,
        "sha256": hashlib.sha256(binary).hexdigest(),
        "binaryBytes": len(binary),
    }
    if nvs:
        manifest.update(nvsOffset=0x9000, nvsSize=0x5000)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("firmware-completo.bin", binary)
        archive.writestr("manifest.json", json.dumps(manifest))
    data = buffer.getvalue()
    entry = dict(manifest, archive=f"{profile}.zip",
                 archiveSha256=hashlib.sha256(data).hexdigest())
    return data, manifest, entry


class FakeSerial:
    """Porta falsa: responde conforme o roteiro {prefixo: [linhas]}."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.pending = []
        self.written = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def reset_input_buffer(self):
        pass

    def write(self, data):
        line = data.decode().strip()
        self.written.append(line)
        for prefix, lines in self.script.items():
            if line.startswith(prefix) and lines:
                self.pending.extend(lines.pop(0))
                break
        return len(data)

    def flush(self):
        pass

    def readline(self):
        if self.pending:
            return (self.pending.pop(0) + "\n").encode()
        return b""


def no_sleep(_seconds):
    pass


class CatalogTests(unittest.TestCase):
    def test_validate_catalog_ok(self):
        _data, _manifest, entry = make_package()
        entries = core.validate_catalog([entry])
        self.assertEqual(entries[0]["profile"], "devkit-central")

    def test_validate_catalog_rejects_bad_hash_and_profile(self):
        _data, _manifest, entry = make_package()
        with self.assertRaises(core.InstallerError):
            core.validate_catalog([dict(entry, archiveSha256="xyz")])
        with self.assertRaises(core.InstallerError):
            core.validate_catalog([dict(entry, profile="desconhecido")])
        with self.assertRaises(core.InstallerError):
            core.validate_catalog([dict(entry, archive="../evil.zip")])


class PackageTests(unittest.TestCase):
    def test_package_checksums(self):
        data, _manifest, entry = make_package()
        package = core.package_from_zip_bytes(data, expected_profile="devkit-central", entry=entry)
        self.assertEqual(package.version, "1.1.3")
        with self.assertRaises(core.InstallerError):  # archiveSha256 errado
            core.package_from_zip_bytes(data, entry=dict(entry, archiveSha256="0" * 64))
        with self.assertRaises(core.InstallerError):  # perfil errado
            core.package_from_zip_bytes(data, expected_profile="s3-central")

    def test_binary_checksum_mismatch(self):
        data, manifest, _entry = make_package()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("firmware-completo.bin", b"adulterado")
            archive.writestr("manifest.json", json.dumps(manifest))
        with self.assertRaises(core.InstallerError):
            core.package_from_zip_bytes(buffer.getvalue())

    def test_safe_extract_rejects_traversal_and_symlink(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../fora.txt", "x")
        with self.assertRaises(core.InstallerError):
            core.safe_extract_zip(buffer.getvalue())

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            info = zipfile.ZipInfo("link")
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "/etc/passwd")
        with self.assertRaises(core.InstallerError):
            core.safe_extract_zip(buffer.getvalue())

    def test_split_preserves_nvs_and_refuses_unknown_map(self):
        data, _manifest, _entry = make_package()
        package = core.package_from_zip_bytes(data)
        boot, app = core.split_firmware(package)
        self.assertEqual(len(boot), 0x9000)
        self.assertTrue(app.startswith(b"\x42"))
        self.assertNotIn(b"\xff" * 16, boot + app)  # faixa da NVS fora da gravação

        data, _manifest, _entry = make_package(profile="c3-slave", chip="esp32c3", nvs=False)
        slave = core.package_from_zip_bytes(data)
        with self.assertRaises(core.InstallerError):
            core.split_firmware(slave)


class FlashTests(unittest.TestCase):
    def _runner(self, flash_size="4MB", probe_code=0):
        calls = []

        def runner(command, log=None):
            calls.append(command)
            if "flash_id" in command:
                return probe_code, f"Detected flash size: {flash_size}\n"
            return 0, "Hash of data verified.\n"

        return calls, runner

    def test_flash_two_ranges(self):
        data, _manifest, _entry = make_package()
        package = core.package_from_zip_bytes(data)
        calls, runner = self._runner()
        core.flash_firmware("COM4", package, runner=runner)
        write = [c for c in calls if "write_flash" in c][0]
        self.assertIn("0x0", write)
        self.assertIn("0xe000", write)
        self.assertEqual(write[write.index("--flash_size") + 1], "4MB")

    def test_flash_blocked_on_flash_mismatch(self):
        data, _manifest, _entry = make_package()
        package = core.package_from_zip_bytes(data)
        calls, runner = self._runner(flash_size="16MB")
        with self.assertRaises(core.InstallerError):
            core.flash_firmware("COM4", package, runner=runner)
        self.assertFalse(any("write_flash" in c for c in calls))

    def test_flash_blocked_when_probe_fails(self):
        data, _manifest, _entry = make_package()
        package = core.package_from_zip_bytes(data)
        _calls, runner = self._runner(probe_code=2)
        with self.assertRaises(core.InstallerError):
            core.flash_firmware("COM4", package, runner=runner)


class MaskAndProvisionTests(unittest.TestCase):
    def test_masks(self):
        self.assertEqual(core.mask_from_channels([1, 3], 4), 0b0101)
        self.assertEqual(core.mask_from_channels([], 2), 0)
        with self.assertRaises(core.InstallerError):
            core.mask_from_channels([3], 2)

    def test_provision_validation(self):
        good = {"cloudUrl": core.CLOUD_URL, "gatewayId": "x" * 36, "gatewayToken": TOKEN}
        self.assertEqual(core.validate_provision(good)["gatewayId"], "x" * 36)
        with self.assertRaises(core.InstallerError):
            core.validate_provision(dict(good, cloudUrl="https://outro.example"))
        with self.assertRaises(core.InstallerError):
            core.validate_provision(dict(good, gatewayToken="curto"))
        with self.assertRaises(core.InstallerError):
            core.validate_provision(dict(good, profile="s3-hub"),
                                    expected_profile="devkit-central")


class SerialFlowTests(unittest.TestCase):
    def test_configure_central(self):
        logs = []
        dev = FakeSerial({
            "INFO": [['INFO {"profile":"devkit-central","mac":"AA:BB:CC:DD:EE:FF","channel":6}']],
            "CONFIG ": [["CONFIG_OK"]],
        })
        provision = {"cloudUrl": core.CLOUD_URL, "gatewayId": "x" * 36, "gatewayToken": TOKEN}
        info = core.configure_central(
            "COM4", provision, "MinhaRede", WIFI_PASSWORD, [1, 2], [1], True,
            expected_profile="devkit-central",
            serial_factory=lambda port: dev, sleep=no_sleep, log=logs.append)
        self.assertEqual(info["profile"], "devkit-central")
        sent = json.loads(dev.written[1][len("CONFIG "):])
        self.assertEqual(sent["enabledMask"], 0b0011)
        self.assertEqual(sent["reedMask"], 0b0001)
        self.assertTrue(sent["pumpEnabled"])
        joined = "\n".join(logs)
        self.assertNotIn(TOKEN, joined)
        self.assertNotIn(WIFI_PASSWORD, joined)

    def test_configure_refuses_wrong_profile(self):
        dev = FakeSerial({
            "INFO": [['INFO {"profile":"devkit-slave","mac":"AA:BB:CC:DD:EE:FF","channel":0}']],
        })
        provision = {"cloudUrl": core.CLOUD_URL, "gatewayId": "x" * 36, "gatewayToken": TOKEN}
        with self.assertRaises(core.InstallerError):
            core.configure_central(
                "COM4", provision, "Rede", "senha", [], [], False,
                serial_factory=lambda port: dev, sleep=no_sleep)

    def test_pair_slave(self):
        logs = []
        central = FakeSerial({
            "INFO": [['INFO {"profile":"devkit-hub","mac":"11:22:33:44:55:66","channel":6}']],
            "PAIR_CENTRAL ": [[f'PAIR_READY {{"pmk":"{PMK}","centralMac":"11:22:33:44:55:66","channel":6}}']],
        })
        slave = FakeSerial({
            "INFO": [['INFO {"profile":"c3-slave","mac":"AA:BB:CC:DD:EE:FF","channel":0}']],
            "PAIR ": [["PAIR_OK"]],
        })
        ports = {"COM5": central, "COM4": slave}
        result = core.pair_slave(
            "COM5", "COM4", [1], [2], True,  # bomba deve ser ignorada no C3
            expected_slave_profile="c3-slave",
            serial_factory=lambda port: ports[port], sleep=no_sleep,
            log=logs.append, key_factory=lambda: LMK)
        self.assertEqual(result["slaveMac"], "AA:BB:CC:DD:EE:FF")
        sent = json.loads(slave.written[1][len("PAIR "):])
        self.assertEqual(sent["enabledMask"], 0b01)
        self.assertEqual(sent["reedMask"], 0b10)
        self.assertFalse(sent["pumpEnabled"])
        joined = "\n".join(logs)
        self.assertNotIn(LMK, joined)
        self.assertNotIn(PMK, joined)

    def test_pair_refuses_same_port_and_offline_hub(self):
        with self.assertRaises(core.InstallerError):
            core.pair_slave("COM4", "com4", [], [], False,
                            serial_factory=lambda port: FakeSerial({}), sleep=no_sleep)
        central = FakeSerial({
            "INFO": [['INFO {"profile":"devkit-hub","mac":"11:22:33:44:55:66","channel":0}']],
        })
        slave = FakeSerial({
            "INFO": [['INFO {"profile":"devkit-slave","mac":"AA:BB:CC:DD:EE:FF","channel":0}']],
        })
        ports = {"COM5": central, "COM4": slave}
        with self.assertRaises(core.InstallerError):
            core.pair_slave("COM5", "COM4", [], [], False,
                            serial_factory=lambda port: ports[port], sleep=no_sleep)


class ScrubTests(unittest.TestCase):
    def test_scrub_removes_secrets(self):
        core.register_secret(TOKEN)
        core.register_secret(WIFI_PASSWORD)
        line = core.scrub(f'CONFIG {{"gatewayToken":"{TOKEN}","wifiPassword":"{WIFI_PASSWORD}"}}')
        self.assertNotIn(TOKEN, line)
        self.assertNotIn(WIFI_PASSWORD, line)
        line = core.scrub(f'{{"lmk":"{LMK}","pmk":"{PMK}"}}')
        self.assertNotIn(LMK, line)
        self.assertNotIn(PMK, line)


if __name__ == "__main__":
    unittest.main()

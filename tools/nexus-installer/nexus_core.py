#!/usr/bin/env python3
"""Núcleo do instalador Nexus, sem interface gráfica e sem hardware nos testes.

Reaproveita as validações dos scripts de firmware/family (gravar.py,
configurar.py e parear-escravo.py):

- pacote conferido por SHA-256 do arquivo e do binário contra catálogo/manifesto;
- gravação em duas faixas (0x0..0x9000 e 0xe000+) preservando a NVS
  0x9000..0xdfff; mapa NVS desconhecido é recusado;
- probe de chip/tamanho de flash via esptool antes de gravar;
- troca serial INFO/CONFIG/PAIR com as mesmas validações de perfil.

Segredos (gatewayToken, senha Wi-Fi, LMK/PMK, conteúdo do provision.json)
nunca são registrados em log: toda linha passa por `scrub` e os valores
conhecidos podem ser registrados em `register_secret`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import secrets as _secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

CATALOG_URL = "https://painel-nexus-nexus-iot.vercel.app/firmwares/catalog.json"
CLOUD_URL = "https://painel-nexus-nexus-iot.vercel.app"
NVS_OFFSET = 0x9000
NVS_SIZE = 0x5000
APP_OFFSET = NVS_OFFSET + NVS_SIZE  # 0xe000
BAUD = 115200
FLASH_BAUD = "460800"

CENTRAL_PROFILES = ("devkit-central", "devkit-hub", "s3-central", "s3-hub")
HUB_PROFILES = ("devkit-hub", "s3-hub")
SLAVE_PROFILES = ("devkit-slave", "c3-slave")

# profile -> (rótulo, canais de relé/reed, tem entrada de bomba)
PROFILES = {
    "devkit-central": ("DevKit — Central direta", 4, True),
    "devkit-hub": ("DevKit — Central + escravos", 4, True),
    "s3-central": ("ESP32-S3 — Central direta", 4, True),
    "s3-hub": ("ESP32-S3 — Central + escravos", 4, True),
    "devkit-slave": ("DevKit — Somente escravo", 4, True),
    "c3-slave": ("ESP32-C3 — Somente escravo", 2, False),
}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_MAC = re.compile(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
_SECRET_KEYS = ("gatewayToken", "wifiPassword", "lmk", "pmk", "password", "token")
_known_secrets: set[str] = set()


class InstallerError(Exception):
    """Erro com mensagem em linguagem simples e próximo passo."""


def register_secret(value) -> None:
    if isinstance(value, str) and len(value) >= 4:
        _known_secrets.add(value)


def scrub(text) -> str:
    """Remove segredos conhecidos e campos sensíveis de uma linha de log."""
    out = str(text)
    for secret in _known_secrets:
        if secret:
            out = out.replace(secret, "***")
    for key in _SECRET_KEYS:
        out = re.sub(
            r'("%s"\s*:\s*")[^"]*(")' % key, r"\1***\2", out, flags=re.IGNORECASE
        )
    # Linhas de comando serial carregam o JSON inteiro: nunca registrar.
    if out.lstrip().startswith(("CONFIG ", "PAIR ", "PAIR_CENTRAL ", "PORTAL ")):
        out = out.split(" ", 1)[0] + " ***"
    return out


def _log(log, message) -> None:
    if log:
        log(scrub(message))


# ---------------------------------------------------------------- portas


@dataclass
class SerialPortInfo:
    device: str
    description: str = ""

    @property
    def label(self) -> str:
        return f"{self.device} — {self.description}" if self.description else self.device


def list_serial_ports(comports=None) -> list[SerialPortInfo]:
    if comports is None:
        try:
            from serial.tools import list_ports
        except ImportError:
            raise InstallerError(
                "pyserial não instalado. Execute: python -m pip install -r requirements.txt"
            )
        comports = list_ports.comports
    ports = []
    for port in comports():
        device = getattr(port, "device", "") or ""
        if not device:
            continue
        description = (getattr(port, "description", "") or "").strip()
        if description.lower() in ("n/a", "unknown"):
            description = ""
        ports.append(SerialPortInfo(device, description))
    return sorted(ports, key=lambda p: p.device)


# ---------------------------------------------------------------- catálogo


def _check_hash(value, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.match(value):
        raise InstallerError(f"Catálogo inválido: {what} sem SHA-256 válido.")
    return value


def validate_catalog(data) -> list[dict]:
    if not isinstance(data, list) or not data:
        raise InstallerError("Catálogo de firmwares vazio ou inválido. Confira a conexão e tente de novo.")
    entries = []
    for item in data:
        if not isinstance(item, dict):
            raise InstallerError("Catálogo de firmwares inválido.")
        profile = item.get("profile")
        if profile not in PROFILES:
            raise InstallerError(f"Catálogo com perfil desconhecido: {profile!r}.")
        archive = item.get("archive", "")
        if not archive or PurePosixPath(archive).name != archive or not archive.endswith(".zip"):
            raise InstallerError(f"Catálogo inválido: arquivo do perfil {profile}.")
        for key in ("version", "chip", "flashSize"):
            if not item.get(key):
                raise InstallerError(f"Catálogo inválido: {profile} sem {key}.")
        _check_hash(item.get("sha256"), f"binário {profile}")
        _check_hash(item.get("archiveSha256"), f"pacote {profile}")
        entries.append(dict(item))
    return entries


def fetch_catalog(url: str = CATALOG_URL, opener=None, timeout: int = 30) -> list[dict]:
    opener = opener or urllib.request.urlopen
    try:
        with opener(url, timeout=timeout) as response:
            raw = response.read()
    except Exception as exc:  # rede, HTTP, timeout
        raise InstallerError(
            "Não foi possível baixar o catálogo de firmwares. Confira a internet ou use um ZIP local."
        ) from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise InstallerError("O catálogo baixado não é um JSON válido.") from exc
    return validate_catalog(data)


def catalog_entry(entries: list[dict], profile: str) -> dict:
    for entry in entries:
        if entry["profile"] == profile:
            return entry
    raise InstallerError(f"Perfil {profile} não encontrado no catálogo.")


# ---------------------------------------------------------------- pacote


@dataclass
class FirmwarePackage:
    manifest: dict
    binary: bytes
    source: str = ""

    @property
    def profile(self) -> str:
        return self.manifest["profile"]

    @property
    def version(self) -> str:
        return self.manifest["version"]


def safe_extract_zip(data: bytes) -> dict[str, bytes]:
    """Extrai um ZIP em memória recusando path traversal e links."""
    files: dict[str, bytes] = {}
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InstallerError("Arquivo ZIP inválido ou corrompido. Baixe o pacote novamente.") from exc
    for info in archive.infolist():
        name = info.filename
        if info.is_dir():
            continue
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name.split("/")[0]:
            raise InstallerError(f"Pacote recusado: caminho inseguro dentro do ZIP ({name}).")
        # Symlinks em ZIP têm o tipo de arquivo nos bits altos de external_attr.
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise InstallerError(f"Pacote recusado: link simbólico dentro do ZIP ({name}).")
        files[name] = archive.read(info)
    return files


def package_from_zip_bytes(data: bytes, expected_profile=None, entry=None, source="") -> FirmwarePackage:
    if entry is not None:
        digest = hashlib.sha256(data).hexdigest()
        if digest != entry["archiveSha256"]:
            raise InstallerError(
                "Checksum do pacote não confere com o catálogo. Baixe novamente; nada foi gravado."
            )
    files = safe_extract_zip(data)
    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
        binary = files["firmware-completo.bin"]
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise InstallerError(
            "Pacote incompleto: faltam manifest.json ou firmware-completo.bin. Extraia/baixe o ZIP completo."
        ) from exc
    profile = manifest.get("profile")
    if profile not in PROFILES:
        raise InstallerError(f"Pacote com perfil desconhecido: {profile!r}.")
    if expected_profile and profile != expected_profile:
        raise InstallerError(
            f"O pacote é do perfil {profile}, mas o selecionado é {expected_profile}. Nada foi gravado."
        )
    for key in ("version", "chip", "flashSize"):
        if not manifest.get(key):
            raise InstallerError(f"Manifesto do pacote sem {key}. Baixe o pacote novamente.")
    _check_hash(manifest.get("sha256"), "manifesto")
    if hashlib.sha256(binary).hexdigest() != manifest["sha256"]:
        raise InstallerError("Checksum do binário não confere com o manifesto. Baixe o pacote novamente.")
    if entry is not None:
        for key in ("profile", "version", "chip", "flashSize", "sha256"):
            if str(manifest.get(key)) != str(entry.get(key)):
                raise InstallerError(
                    f"O pacote não corresponde ao catálogo ({key} diferente). Baixe novamente."
                )
    return FirmwarePackage(manifest=manifest, binary=binary, source=source)


def download_package(entry: dict, catalog_url: str = CATALOG_URL, opener=None,
                     timeout: int = 120, log=None) -> FirmwarePackage:
    base = catalog_url.rsplit("/", 1)[0] + "/"
    url = base + entry["archive"]
    opener = opener or urllib.request.urlopen
    _log(log, f"Baixando {entry['archive']} (versão {entry['version']})…")
    try:
        with opener(url, timeout=timeout) as response:
            data = response.read()
    except Exception as exc:
        raise InstallerError(
            "Não foi possível baixar o pacote de firmware. Confira a internet ou use um ZIP local."
        ) from exc
    package = package_from_zip_bytes(data, expected_profile=entry["profile"], entry=entry, source=url)
    _log(log, f"Pacote conferido: {package.profile} {package.version}, checksums OK.")
    return package


def load_local_package(path, expected_profile=None, entry=None) -> FirmwarePackage:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise InstallerError("Não foi possível abrir o ZIP selecionado.") from exc
    return package_from_zip_bytes(data, expected_profile=expected_profile, entry=entry, source=str(path))


def split_firmware(package: FirmwarePackage) -> tuple[bytes, bytes]:
    """Divide o binário em boot+app preservando a NVS, como o gravar.py."""
    manifest, raw = package.manifest, package.binary
    if manifest.get("nvsOffset") != NVS_OFFSET or manifest.get("nvsSize") != NVS_SIZE or len(raw) <= APP_OFFSET:
        raise InstallerError(
            "Mapa NVS do pacote não reconhecido (pacotes antigos de escravo não trazem essa "
            "informação). Nenhuma gravação realizada — reempacote o firmware ou use um pacote atual."
        )
    return raw[:NVS_OFFSET], raw[APP_OFFSET:]


# ---------------------------------------------------------------- esptool


def _default_runner(command, log=None):
    """Executa um comando transmitindo a saída (sem segredos) para o log."""
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
    )
    lines = []
    assert process.stdout is not None
    for line in process.stdout:
        lines.append(line)
        _log(log, line.rstrip())
    return process.wait(), "".join(lines)


def _esptool_command(*args, check=True) -> list[str]:
    try:
        if check:
            import esptool  # noqa: F401
    except ImportError:
        raise InstallerError(
            "esptool não instalado. Execute: python -m pip install -r requirements.txt"
        )
    return [sys.executable, "-m", "esptool", *args]


def probe_board(port: str, package: FirmwarePackage, runner=None, log=None) -> str:
    """Confere chip e tamanho da flash; devolve o tamanho detectado."""
    check = runner is None
    runner = runner or _default_runner
    manifest = package.manifest
    _log(log, f"Identificando a placa em {port} (chip esperado: {manifest['chip']})…")
    code, output = runner(
        _esptool_command("--chip", manifest["chip"], "--port", port, "flash_id", check=check), log
    )
    if code != 0:
        raise InstallerError(
            "Não foi possível identificar a placa. Confira a porta, o cabo USB (dados), "
            "se o perfil corresponde ao chip e feche outros monitores seriais."
        )
    match = re.search(r"Detected flash size:\s*(\S+)", output or "")
    detected = match.group(1) if match else ""
    if detected != manifest["flashSize"]:
        raise InstallerError(
            f"A memória flash detectada ({detected or 'desconhecida'}) não corresponde ao pacote "
            f"({manifest['flashSize']}). Nenhuma gravação realizada — confira o perfil/placa."
        )
    _log(log, f"Placa identificada: flash de {detected}, compatível com {package.profile}.")
    return detected


def flash_firmware(port: str, package: FirmwarePackage, runner=None, log=None) -> None:
    check = runner is None
    runner = runner or _default_runner
    boot, app = split_firmware(package)  # recusa mapa NVS desconhecido antes de tudo
    probe_board(port, package, runner=runner, log=log)
    manifest = package.manifest
    _log(log, f"Gravando {package.profile} {package.version} em {port}, preservando a NVS…")
    with tempfile.TemporaryDirectory() as temp:
        boot_path = Path(temp) / "boot.bin"
        app_path = Path(temp) / "app.bin"
        boot_path.write_bytes(boot)
        app_path.write_bytes(app)
        command = _esptool_command(
            "--chip", manifest["chip"], "--port", port, "--baud", FLASH_BAUD,
            "write_flash", "--flash_size", manifest["flashSize"],
            "0x0", str(boot_path), hex(APP_OFFSET), str(app_path), check=check,
        )
        code, _output = runner(command, log)
    if code != 0:
        raise InstallerError(
            "A gravação falhou no meio. Confira cabo/porta, não desligue a placa e tente gravar de novo."
        )
    _log(log, "Gravação concluída; NVS preservada e saídas começam desligadas.")


# ---------------------------------------------------------------- serial


def mask_from_channels(channels, count: int) -> int:
    mask = 0
    for channel in channels or []:
        if not isinstance(channel, int) or channel < 1 or channel > count:
            raise InstallerError(f"Canal inválido: {channel}. Use canais de 1 a {count}.")
        mask |= 1 << (channel - 1)
    return mask


def _open_serial(port: str):
    try:
        import serial
    except ImportError:
        raise InstallerError(
            "pyserial não instalado. Execute: python -m pip install -r requirements.txt"
        )
    try:
        return serial.Serial(port, BAUD, timeout=0.3, write_timeout=5)
    except Exception as exc:
        raise InstallerError(
            f"Não foi possível abrir a porta {port}. Confira o cabo e feche outros monitores seriais."
        ) from exc


class SerialExchange:
    """Troca de linhas com a placa, no mesmo protocolo dos scripts."""

    def __init__(self, dev, log=None):
        self.dev = dev
        self.log = log

    def exchange(self, line: str, prefix: str, timeout: float = 15) -> str:
        self.dev.write((line + "\n").encode())
        self.dev.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = self.dev.readline().decode(errors="replace").strip()
            if not text:
                continue
            if text.startswith(prefix):
                return text[len(prefix):].strip()
            if text.startswith(("CONFIG_ERROR", "PAIR_ERROR")):
                raise InstallerError(
                    f"A placa recusou: {scrub(text)}. Confira perfil, versão e Wi-Fi da central."
                )
            _log(self.log, text)
        raise InstallerError(
            "Sem confirmação da placa. Confira a porta, se o firmware da família está gravado "
            "e feche outros monitores seriais."
        )

    def info(self, timeout: float = 15) -> dict:
        raw = self.exchange("INFO", "INFO ", timeout=timeout)
        try:
            info = json.loads(raw)
        except ValueError as exc:
            raise InstallerError("Resposta INFO inválida da placa.") from exc
        if info.get("profile") not in PROFILES:
            raise InstallerError("A placa respondeu, mas não tem firmware desta família (perfil desconhecido).")
        return info

    def monitor(self, seconds: float = 8, log=None) -> list[str]:
        """Coleta linhas relevantes do monitor serial por alguns segundos."""
        interesting = ("WIFI_OK", "HTTPS", "CLOUD_OK", "CLOUD_ERROR", "PORTAL_OK",
                       "NEXUS", "MEMORIA", "MEMÓRIA")
        found = []
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            text = self.dev.readline().decode(errors="replace").strip()
            if text and any(token in text for token in interesting):
                found.append(scrub(text))
                _log(log or self.log, text)
        return found


def identify_board(port: str, serial_factory=None, sleep=time.sleep, log=None) -> dict:
    factory = serial_factory or _open_serial
    with factory(port) as dev:
        sleep(2)
        dev.reset_input_buffer()
        info = SerialExchange(dev, log=log).info()
    _log(log, f"Placa detectada: {info['profile']} (MAC {info.get('mac', '?')}).")
    return info


def validate_provision(data, expected_profile=None) -> dict:
    if not isinstance(data, dict):
        raise InstallerError("provision.json inválido: conteúdo não é um objeto JSON.")
    if data.get("cloudUrl") != CLOUD_URL:
        raise InstallerError("provision.json de outro Master (cloudUrl diferente). Gere um novo no painel.")
    gateway_id, token = data.get("gatewayId", ""), data.get("gatewayToken", "")
    if not isinstance(gateway_id, str) or len(gateway_id) != 36:
        raise InstallerError("provision.json inválido: gatewayId ausente ou incorreto.")
    if not isinstance(token, str) or len(token) != 64:
        raise InstallerError("provision.json inválido: gatewayToken ausente ou incorreto.")
    profile = data.get("profile")
    if profile is not None and profile not in CENTRAL_PROFILES:
        raise InstallerError("provision.json com perfil que não é de central.")
    if expected_profile and profile and profile != expected_profile:
        raise InstallerError(
            f"O provision.json é do perfil {profile}, mas o selecionado é {expected_profile}."
        )
    register_secret(token)
    return {"cloudUrl": CLOUD_URL, "gatewayId": gateway_id, "gatewayToken": token}


def load_provision(path, expected_profile=None) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InstallerError("Não foi possível abrir o provision.json selecionado.") from exc
    return validate_provision(data, expected_profile=expected_profile)


def configure_central(port, provision, ssid, password, relay_channels, reed_channels,
                      pump_enabled, expected_profile=None, serial_factory=None,
                      sleep=time.sleep, log=None) -> dict:
    ssid = (ssid or "").strip()
    if not ssid:
        raise InstallerError("Informe o nome da rede Wi-Fi 2,4 GHz.")
    register_secret(password)
    cfg = validate_provision(provision, expected_profile=expected_profile)
    factory = serial_factory or _open_serial
    with factory(port) as dev:
        sleep(2)
        dev.reset_input_buffer()
        exchange = SerialExchange(dev, log=log)
        info = exchange.info()
        profile = info["profile"]
        if profile not in CENTRAL_PROFILES:
            raise InstallerError("A porta selecionada não tem firmware de central desta família.")
        if expected_profile and profile != expected_profile:
            raise InstallerError(
                f"A placa é {profile}, mas o perfil selecionado é {expected_profile}. "
                "Grave o firmware certo ou troque a seleção."
            )
        count = PROFILES[profile][1]
        cfg.update(
            profile=profile,
            enabledMask=mask_from_channels(relay_channels, count),
            reedMask=mask_from_channels(reed_channels, count),
            pumpEnabled=bool(pump_enabled),
            wifiSsid=ssid,
            wifiPassword=password or "",
        )
        _log(log, f"Enviando configuração para a central {profile} (segredos não são registrados)…")
        exchange.exchange(
            "CONFIG " + json.dumps(cfg, separators=(",", ":"), ensure_ascii=True),
            "CONFIG_OK",
        )
    _log(log, "Configuração confirmada pela central.")
    return info


def pair_slave(central_port, slave_port, relay_channels, reed_channels, pump_enabled,
               expected_slave_profile=None, serial_factory=None, sleep=time.sleep,
               log=None, key_factory=None) -> dict:
    if central_port.lower() == slave_port.lower():
        raise InstallerError("Escolha duas portas diferentes: uma da central hub e outra do escravo.")
    factory = serial_factory or _open_serial
    key = (key_factory or (lambda: _secrets.token_hex(16)))()
    register_secret(key)
    with factory(central_port) as central, factory(slave_port) as slave:
        sleep(3)
        central.reset_input_buffer()
        slave.reset_input_buffer()
        central_x = SerialExchange(central, log=log)
        slave_x = SerialExchange(slave, log=log)
        c_info = central_x.info(timeout=20)
        s_info = slave_x.info(timeout=20)
        if c_info["profile"] not in HUB_PROFILES or s_info["profile"] not in SLAVE_PROFILES:
            raise InstallerError(
                "Combinação de firmwares inválida: a central deve ser Central + Escravos (hub) "
                "e a outra placa, somente escravo."
            )
        if expected_slave_profile and s_info["profile"] != expected_slave_profile:
            raise InstallerError(
                f"O escravo é {s_info['profile']}, mas o perfil selecionado é {expected_slave_profile}."
            )
        if not c_info.get("channel"):
            raise InstallerError("Conecte primeiro a central hub ao Wi-Fi e tente novamente.")
        slave_mac = s_info.get("mac", "")
        if not _MAC.match(slave_mac or ""):
            raise InstallerError("O escravo não informou um MAC válido.")
        count = PROFILES[s_info["profile"]][1]
        fields = {
            "profile": s_info["profile"],
            "enabledMask": mask_from_channels(relay_channels, count),
            "reedMask": mask_from_channels(reed_channels, count),
            "pumpEnabled": bool(pump_enabled) and PROFILES[s_info["profile"]][2],
        }
        _log(log, "Registrando o escravo na central hub (chaves só pelos cabos USB)…")
        radio_raw = central_x.exchange(
            "PAIR_CENTRAL " + json.dumps({"mac": slave_mac, "lmk": key}),
            "PAIR_READY ",
            timeout=20,
        )
        try:
            radio = json.loads(radio_raw)
        except ValueError as exc:
            raise InstallerError("Resposta de pareamento inválida da central.") from exc
        register_secret(radio.get("pmk", ""))
        if not _MAC.match(radio.get("centralMac", "") or "") or not radio.get("channel"):
            raise InstallerError("A central não devolveu MAC/canal válidos para o pareamento.")
        if not isinstance(radio.get("pmk"), str) or len(radio["pmk"]) != 32:
            raise InstallerError("A central não devolveu uma chave de rádio válida.")
        fields.update(radio, lmk=key)
        slave_x.exchange(
            "PAIR " + json.dumps(fields, separators=(",", ":"), ensure_ascii=True),
            "PAIR_OK",
            timeout=20,
        )
    _log(log, f"Pareamento confirmado. MAC do escravo: {slave_mac} — cadastre esse MAC e os canais no Master.")
    return {"slaveMac": slave_mac, "slaveProfile": s_info["profile"],
            "centralProfile": c_info["profile"], "channel": radio["channel"]}


def monitor_board(port, seconds: float = 8, serial_factory=None, sleep=time.sleep, log=None) -> list[str]:
    factory = serial_factory or _open_serial
    with factory(port) as dev:
        sleep(1)
        dev.reset_input_buffer()
        return SerialExchange(dev, log=log).monitor(seconds=seconds, log=log)

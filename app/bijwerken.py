#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Updates van de app en de firmware, via de releases van de GitHub-repo.

Een release (gebouwd door GitHub Actions, zie .github/workflows/release.yml)
bevat:
    versie.json              {"app": <n>, "firmware": <n>}
    firmware.bin             de firmware (app-partitie, vanaf 0x10000)
    StreamDeck-linux.tar.gz  StreamDeck-windows.zip
    StreamDeck-macos-arm64.zip (Apple-chip)  StreamDeck-macos-x86_64.zip (Intel)

Privé-repo: dan is een GitHub-token nodig dat deze repo mag lezen. Dat
bewaart de app alleen lokaal (instellingen.json); het gaat alleen naar
api.github.com, nooit mee naar de downloadserver waar GitHub naar doorverwijst.

Firmware flashen gebeurt met esptool, net als PlatformIO: de streamdeck gaat
via de 1200-baud-truc naar zijn bootloader, esptool schrijft de nieuwe
firmware en herstart hem. Tegels, plaatjes en kalibratie blijven staan (die
staan in andere partities).

App bijwerken: het nieuwe pakket wordt naast de huidige installatie
uitgepakt; een klein hulpscript wacht tot deze app dicht is, wisselt de mappen
om en start de nieuwe versie.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

HIER = os.path.dirname(os.path.abspath(__file__))
if HIER not in sys.path:
    sys.path.insert(0, HIER)

import versie                     # noqa: E402
from acties import os_naam        # noqa: E402

log = logging.getLogger("streamdeck.update")

API = f"https://api.github.com/repos/{versie.REPO}"
TOKEN_PAGINA = "https://github.com/settings/personal-access-tokens/new"
ASSET_VERSIE = "versie.json"
ASSET_FIRMWARE = "firmware.bin"


def app_asset_naam():
    """Naam van het app-pakket voor deze computer in een release."""
    n = os_naam()
    if n == "mac":
        import platform
        return f"StreamDeck-macos-{'arm64' if platform.machine() == 'arm64' else 'x86_64'}.zip"
    return {"linux": "StreamDeck-linux.tar.gz", "win": "StreamDeck-windows.zip"}[n]

FIRMWARE_ADRES = "0x10000"        # app-partitie (default_16MB.csv)
ESPRESSIF_VID = 0x303A


class UpdateFout(RuntimeError):
    """Iets ging mis; de tekst is bedoeld voor de gebruiker."""


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------
def _ssl_context():
    try:
        import certifi           # PyInstaller-pakketten op macOS hebben geen systeemcertificaten
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _open(url, token=None, accept="application/vnd.github+json", timeout=20):
    verzoek = urllib.request.Request(url, headers={
        "Accept": accept,
        "User-Agent": "StreamDeck-app",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    if token:
        # 'unredirected': niet meesturen als GitHub doorverwijst naar de
        # downloadserver (die weigert een tweede soort aanmelding, en het
        # token hoort daar niet).
        verzoek.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        return urllib.request.urlopen(verzoek, timeout=timeout, context=_ssl_context())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise UpdateFout("GitHub weigert het token (verlopen of verkeerd ingevuld?).") from e
        if e.code == 404:
            if token:
                raise UpdateFout("Geen release gevonden, of het token mag deze repo niet "
                                 "lezen.") from e
            raise UpdateFout("Geen release gevonden. Is de repo privé? Vul dan een "
                             "GitHub-token in.") from e
        if e.code == 403:
            raise UpdateFout("GitHub weigert de vraag (te vaak gevraagd? probeer het over "
                             "een uur opnieuw, of vul een token in).") from e
        raise UpdateFout(f"GitHub gaf een fout: {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise UpdateFout(f"Geen verbinding met GitHub: {e.reason}") from e


def zoek_release(token=None):
    """Nieuwste release: {tag, app, firmware, assets, notities}."""
    with _open(f"{API}/releases/latest", token) as r:
        rel = json.load(r)
    assets = {a["name"]: a for a in rel.get("assets", [])}
    if ASSET_VERSIE not in assets:
        raise UpdateFout(f"Release {rel.get('tag_name')} heeft geen {ASSET_VERSIE}.")
    with _open(assets[ASSET_VERSIE]["url"], token, accept="application/octet-stream") as r:
        data = json.loads(r.read().decode("utf-8"))
    return {"tag": rel.get("tag_name", "?"), "app": int(data["app"]),
            "firmware": int(data["firmware"]), "assets": assets,
            "notities": (rel.get("body") or "").strip()}


def download(asset, token, doel, voortgang=None):
    """Asset naar bestand `doel`; voortgang(procent)."""
    tmp = doel + ".deel"
    with _open(asset["url"], token, accept="application/octet-stream", timeout=60) as r:
        totaal = int(r.headers.get("Content-Length") or asset.get("size") or 0)
        binnen = 0
        with open(tmp, "wb") as f:
            while True:
                stuk = r.read(1 << 16)
                if not stuk:
                    break
                f.write(stuk)
                binnen += len(stuk)
                if voortgang and totaal:
                    voortgang(min(100, binnen * 100 // totaal))
    if asset.get("size") and os.path.getsize(tmp) != asset["size"]:
        raise UpdateFout(f"{asset['name']} is niet helemaal binnengekomen.")
    os.replace(tmp, doel)
    return doel


# ---------------------------------------------------------------------------
# Firmware flashen
# ---------------------------------------------------------------------------
def esptool_beschikbaar():
    try:
        import esptool  # noqa: F401
        return True
    except ImportError:
        return False


def _poorten():
    from serial.tools import list_ports
    return [p for p in list_ports.comports() if p.vid == ESPRESSIF_VID]


def _serie(p):
    """Serienummer zonder dubbele punten: bootloader en firmware geven
    allebei het MAC-adres, maar anders opgeschreven."""
    return re.sub(r"[^0-9A-F]", "", (p.serial_number or "").upper())


def _is_jtag(p):
    return "JTAG" in ((p.product or "") + " " + (p.description or "")).upper()


def deck_serie(poort):
    echt = os.path.realpath(poort) if os.name == "posix" else poort
    for p in _poorten():
        if p.device in (poort, echt):
            return _serie(p)
    return ""


class _Regels:
    """Vangt de uitvoer van esptool op (die print gewoon naar stdout) en geeft
    de voortgang door."""

    def __init__(self, voortgang):
        self.voortgang = voortgang
        self.tekst = []

    def write(self, s):
        self.tekst.append(s)
        m = re.search(r"\((\d+) ?%\)", s)
        if m and self.voortgang:
            self.voortgang(int(m.group(1)))
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False


def _esptool(argumenten, voortgang=None):
    try:
        import esptool
    except ImportError as e:
        raise UpdateFout("esptool ontbreekt (pip install esptool); de gebouwde app heeft "
                         "hem wel.") from e
    uit = _Regels(voortgang)
    try:
        with contextlib.redirect_stdout(uit), contextlib.redirect_stderr(uit):
            esptool.main(argumenten)
    except BaseException as e:           # esptool gooit soms SystemExit
        staart = "".join(uit.tekst)[-400:].strip()
        log.warning("esptool %s mislukt: %s\n%s", argumenten[-1:], e, staart)
        raise UpdateFout(f"esptool: {e or staart}") from e
    log.info("esptool %s: %s", " ".join(argumenten[4:]), "".join(uit.tekst)[-300:].strip())


def naar_bootloader(poort, serie, voor, wacht=10.0):
    """1200-baud-truc: de firmware springt naar de bootloader. Geeft de
    bootloaderpoorten terug, beste kandidaat eerst."""
    import serial
    try:
        s = serial.Serial(poort, 1200)
        time.sleep(0.3)
        s.close()
    except Exception as e:
        log.info("1200-baud: %s (normaal als de poort meteen verdwijnt)", e)
    tot = time.monotonic() + wacht
    while time.monotonic() < tot:
        time.sleep(0.3)
        kandidaten = []
        for p in _poorten():
            if p.device == poort and not _is_jtag(p):
                continue                 # de firmware zelf (nog niet weg)
            rang = (0 if _is_jtag(p) else 1, 0 if serie and _serie(p) == serie else 1,
                    0 if p.device not in voor else 1)
            if _is_jtag(p) or (serie and _serie(p) == serie) or p.device not in voor:
                kandidaten.append((rang, p.device))
        if kandidaten:
            time.sleep(0.5)              # poort even laten klaarzetten
            return [d for _, d in sorted(kandidaten)]
    raise UpdateFout("De streamdeck ging niet naar de flashmodus. Haal hem even los, "
                     "steek hem weer in en probeer het opnieuw.")


def flash_firmware(poort, bestand, voortgang=None):
    """Firmware op de streamdeck aan `poort` zetten. De poort moet dicht zijn.
    Geeft de bootloaderpoort terug (voor een eventuele herstart)."""
    serie = deck_serie(poort)
    voor = {p.device for p in _poorten()}
    kandidaten = naar_bootloader(poort, serie, voor)
    laatste = None
    for kandidaat in kandidaten:
        try:
            _esptool(["--chip", "esp32s3", "--port", kandidaat, "--before", "default_reset",
                      "--after", "hard_reset", "write_flash", "-z", FIRMWARE_ADRES, bestand],
                     voortgang)
            return kandidaat
        except UpdateFout as e:
            laatste = e
    raise laatste or UpdateFout("Geen bootloaderpoort gevonden.")


def herstart_via_bootloader(bootpoort):
    """Bleef de streamdeck na het flashen in de bootloader hangen (gebeurt soms
    bij de eerste keer): nog een keer netjes herstarten."""
    if not any(p.device == bootpoort for p in _poorten()):
        return False
    _esptool(["--chip", "esp32s3", "--port", bootpoort, "--before", "default_reset",
              "--after", "hard_reset", "read_mac"])
    return True


# ---------------------------------------------------------------------------
# App bijwerken
# ---------------------------------------------------------------------------
def kan_app_bijwerken():
    """Alleen de gebouwde app (bouw_app.py / release) kan zichzelf vervangen."""
    return bool(getattr(sys, "frozen", False))


def installatiemap():
    exe = os.path.abspath(sys.executable)
    if os_naam() == "mac":
        return os.path.abspath(os.path.join(os.path.dirname(exe), "..", ".."))   # StreamDeck.app
    return os.path.dirname(exe)


def _programma(map_):
    n = os_naam()
    if n == "win":
        return os.path.join(map_, "StreamDeck.exe")
    if n == "mac":
        return os.path.join(map_, "Contents", "MacOS", "StreamDeck")
    return os.path.join(map_, "StreamDeck")


def pak_uit(archief):
    """Nieuwe versie naast de huidige uitpakken; geeft die map terug."""
    doel = installatiemap()
    nieuw = doel + ".nieuw"
    shutil.rmtree(nieuw, ignore_errors=True)
    werk = tempfile.mkdtemp(prefix="streamdeck-update-", dir=os.path.dirname(doel))
    try:
        n = os_naam()
        if n == "mac":
            # ditto houdt symlinks, rechten en de app-bundel heel (zipfile niet).
            subprocess.check_call(["ditto", "-x", "-k", archief, werk])
            bron = os.path.join(werk, "StreamDeck.app")
        elif n == "win":
            with zipfile.ZipFile(archief) as z:
                z.extractall(werk)
            bron = os.path.join(werk, "StreamDeck")
        else:
            with tarfile.open(archief) as t:
                if hasattr(tarfile, "tar_filter"):
                    t.extractall(werk, filter="tar")
                else:
                    t.extractall(werk)
            bron = os.path.join(werk, "StreamDeck")
        if not os.path.exists(_programma(bron)):
            raise UpdateFout("Het gedownloade pakket ziet er niet uit als de app.")
        os.replace(bron, nieuw)
    finally:
        shutil.rmtree(werk, ignore_errors=True)
    return nieuw


def start_omwisselen(nieuw):
    """Hulpscript starten dat wacht tot deze app dicht is, de mappen omwisselt
    en de nieuwe versie start. Daarna moet de app zichzelf afsluiten."""
    doel = installatiemap()
    pid = os.getpid()
    n = os_naam()
    if n == "win":
        exe = _programma(doel)
        script = os.path.join(tempfile.gettempdir(), "streamdeck-update.cmd")
        tekst = f"""@echo off
chcp 65001 >nul
:wacht
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (ping -n 2 127.0.0.1 >nul & goto wacht)
rmdir /s /q "{doel}.oud" 2>nul
set /a poging=0
:verplaats
move "{doel}" "{doel}.oud" >nul 2>&1
if errorlevel 1 (
  set /a poging+=1
  if %poging% lss 20 (ping -n 2 127.0.0.1 >nul & goto verplaats)
  goto start
)
move "{nieuw}" "{doel}" >nul 2>&1
if exist "{exe}" (rmdir /s /q "{doel}.oud") else (move "{doel}.oud" "{doel}" >nul 2>&1)
:start
start "" "{exe}"
del "%~f0"
"""
        with open(script, "w", encoding="utf-8") as f:   # chcp 65001: paden met accenten
            f.write(tekst)
        subprocess.Popen(["cmd", "/c", script], close_fds=True,
                         creationflags=0x08000000 | 0x00000200)   # geen venster, eigen groep
        return
    if n == "mac":
        start = f'open -a "{doel}"'
    else:
        start = f'"{_programma(doel)}" >/dev/null 2>&1 &'
    script = os.path.join(tempfile.gettempdir(), f"streamdeck-update-{pid}.sh")
    tekst = f"""#!/bin/sh
i=0
while kill -0 {pid} 2>/dev/null && [ $i -lt 300 ]; do sleep 0.1; i=$((i+1)); done
rm -rf "{doel}.oud"
if mv "{doel}" "{doel}.oud"; then
  if mv "{nieuw}" "{doel}"; then rm -rf "{doel}.oud"; else mv "{doel}.oud" "{doel}"; fi
fi
{start}
rm -f "$0"
"""
    with open(script, "w", encoding="utf-8") as f:
        f.write(tekst)
    subprocess.Popen(["/bin/sh", script], start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    # Zelftest zonder netwerk of hardware.
    r = _Regels(None)
    r.write("Writing at 0x00010000... (12 %)\n")
    gezien = []
    _Regels(gezien.append).write("Writing at 0x0001c000... (37 %)")
    assert gezien == [37], gezien

    class P:
        def __init__(self, sn, product):
            self.serial_number, self.product, self.description = sn, product, ""
    assert _serie(P("30:30:F9:67:4A:E8", "")) == _serie(P("3030F9674AE8", "")) == "3030F9674AE8"
    assert _is_jtag(P("", "USB JTAG/serial debug unit")) and not _is_jtag(P("", "StreamDeck"))
    assert app_asset_naam().startswith("StreamDeck-")
    print("bijwerken OK")

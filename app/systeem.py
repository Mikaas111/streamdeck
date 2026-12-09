#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Alles wat per besturingssysteem anders is, behalve de acties zelf:

  - opslagmap voor instellingen en het logboek
  - starten bij inloggen (Windows: register "Run", macOS: LaunchAgent,
    Linux: ~/.config/autostart)
  - snelkoppeling in het menu (Linux: .desktop, Windows: Startmenu)
  - meldingen als het venster verborgen is
  - maar één app tegelijk: een tweede start toont het venster van de eerste
"""

import json
import logging
import logging.handlers
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import threading

from acties import os_naam

APP_NAAM = "StreamDeck"
APP_ID = "nl.streamdeck.app"
EEN_INSTANTIE_POORT = 47613          # alleen op 127.0.0.1
_WIN_GEEN_VENSTER = 0x08000000

log = logging.getLogger("streamdeck")


# ---------------------------------------------------------------------------
# Gebouwde app (PyInstaller) of gewoon Python-script?
# ---------------------------------------------------------------------------
def is_bevroren():
    """True als dit de gebouwde app is (StreamDeck.exe / StreamDeck.app / ...)."""
    return bool(getattr(sys, "frozen", False))


def bronmap():
    """Map met de meegeleverde bestanden (pictogrammen)."""
    if is_bevroren():
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def pictogram(ext):
    return os.path.join(bronmap(), "pictogram", f"streamdeck.{ext}")


# ---------------------------------------------------------------------------
# Opslag
# ---------------------------------------------------------------------------
def opslagmap():
    n = os_naam()
    if n == "win":
        basis = os.environ.get("APPDATA") or os.path.expanduser("~")
        pad = os.path.join(basis, APP_NAAM)
    elif n == "mac":
        pad = os.path.expanduser(f"~/Library/Application Support/{APP_NAAM}")
    else:
        basis = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        pad = os.path.join(basis, "streamdeck")
    os.makedirs(pad, exist_ok=True)
    return pad


def _instellingen_pad():
    return os.path.join(opslagmap(), "instellingen.json")


def laad_instellingen():
    try:
        with open(_instellingen_pad(), encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def bewaar_instellingen(data):
    tmp = _instellingen_pad() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, _instellingen_pad())


def computer_identiteit():
    """(id, naam) van deze computer. De ID is willekeurig, wordt één keer
    gemaakt en bewaard: zo herkent de streamdeck deze computer ook als de
    naam verandert of de app verhuist naar een andere map."""
    import re
    import uuid
    data = laad_instellingen()
    cid = data.get("computer_id")
    if not (isinstance(cid, str) and re.fullmatch(r"[0-9a-f]{16}", cid)):
        cid = uuid.uuid4().hex[:16]
        data["computer_id"] = cid
        try:
            bewaar_instellingen(data)
        except OSError:
            pass
    naam = data.get("computer_naam") or socket.gethostname().split(".")[0] or "Computer"
    return cid, naam


def stel_logboek_in():
    """Logboek in de opslagmap: als de app verborgen draait is dat de enige
    plek waar je ziet waarom een actie niet lukte."""
    pad = os.path.join(opslagmap(), "streamdeck.log")
    h = logging.handlers.RotatingFileHandler(pad, maxBytes=256_000, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)
    return pad


# ---------------------------------------------------------------------------
# Startcommando
# ---------------------------------------------------------------------------
def python_zonder_console():
    """Op Windows pythonw.exe (geen zwart consolevenster), elders gewoon Python."""
    exe = sys.executable
    if os_naam() == "win":
        kandidaat = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(kandidaat):
            return kandidaat
    return exe


def start_commando(script, verborgen):
    if is_bevroren():
        cmd = [sys.executable]               # de gebouwde app start zichzelf
    else:
        cmd = [python_zonder_console(), os.path.abspath(script)]
    if verborgen:
        cmd.append("--verborgen")
    return cmd


def snelkoppeling_sleutel(script):
    """Verandert als de snelkoppeling opnieuw gemaakt moet worden (andere
    map, gebouwde app i.p.v. script, nieuwe versie van de snelkoppeling)."""
    return "v2|" + subprocess.list2cmdline(start_commando(script, verborgen=False))


def _desktop_exec(cmd):
    """Exec-regel volgens de Desktop Entry-specificatie."""
    uit = []
    for arg in cmd:
        arg = arg.replace("%", "%%")
        if any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
            arg = '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'
        uit.append(arg)
    return " ".join(uit)


def _linux_pictogram():
    """Pictogram naar de standaard pictogrammenmap kopiëren (blijft werken als
    de app-map later verplaatst wordt)."""
    basis = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    doel = os.path.join(basis, "icons", "hicolor", "256x256", "apps", "streamdeck.png")
    try:
        os.makedirs(os.path.dirname(doel), exist_ok=True)
        shutil.copyfile(pictogram("png"), doel)
        return doel
    except OSError:
        return "input-keyboard"


def _desktop_bestand(cmd, extra=""):
    return ("[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_NAAM}\n"
            "Comment=Instellingen en acties voor de StreamDeck\n"
            f"Exec={_desktop_exec(cmd)}\n"
            f"Icon={_linux_pictogram()}\n"
            "Terminal=false\n"
            "Categories=Utility;\n"
            # Koppelt het venster aan dit menu-item (pictogram in de taakbalk).
            # Tk maakt van className "StreamDeck" de vensterklasse "Streamdeck".
            "StartupWMClass=Streamdeck\n"
            f"{extra}")


# ---------------------------------------------------------------------------
# Starten bij inloggen
# ---------------------------------------------------------------------------
def _linux_autostart_pad():
    basis = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(basis, "autostart", "streamdeck.desktop")


def _mac_agent_pad():
    return os.path.expanduser(f"~/Library/LaunchAgents/{APP_ID}.plist")


def autostart_aan():
    n = os_naam()
    if n == "linux":
        return os.path.exists(_linux_autostart_pad())
    if n == "mac":
        return os.path.exists(_mac_agent_pad())
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            winreg.QueryValueEx(k, APP_NAAM)
            return True
    except OSError:
        return False


def zet_autostart(aan, script):
    """Aan: start (verborgen) bij inloggen met de huidige Python en dit script."""
    cmd = start_commando(script, verborgen=True)
    n = os_naam()
    if n == "linux":
        pad = _linux_autostart_pad()
        if aan:
            os.makedirs(os.path.dirname(pad), exist_ok=True)
            with open(pad, "w", encoding="utf-8") as f:
                f.write(_desktop_bestand(cmd, "X-GNOME-Autostart-enabled=true\n"))
        elif os.path.exists(pad):
            os.remove(pad)
    elif n == "mac":
        pad = _mac_agent_pad()
        if aan:
            os.makedirs(os.path.dirname(pad), exist_ok=True)
            with open(pad, "wb") as f:
                plistlib.dump({"Label": APP_ID, "ProgramArguments": cmd,
                               "RunAtLoad": True, "ProcessType": "Interactive"}, f)
        elif os.path.exists(pad):
            os.remove(pad)
    else:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            if aan:
                winreg.SetValueEx(k, APP_NAAM, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
            else:
                try:
                    winreg.DeleteValue(k, APP_NAAM)
                except FileNotFoundError:
                    pass


MAC_WRAPPER_MERK = "streamdeck-starter"


def _mac_starter(cmd):
    """~/Applications/StreamDeck.app die het Python-script start, zodat de app
    in Launchpad, Spotlight en de map Programma's staat. Een gebouwde
    StreamDeck.app (bouw_app.py) op die plek wordt nooit overschreven."""
    app = os.path.expanduser("~/Applications/StreamDeck.app")
    merk = os.path.join(app, "Contents", "Resources", MAC_WRAPPER_MERK)
    if os.path.exists(app) and not os.path.exists(merk):
        return app
    if os.path.exists(app):
        shutil.rmtree(app)
    macos = os.path.join(app, "Contents", "MacOS")
    bronnen = os.path.join(app, "Contents", "Resources")
    os.makedirs(macos)
    os.makedirs(bronnen)
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump({"CFBundleName": APP_NAAM, "CFBundleDisplayName": APP_NAAM,
                       "CFBundleIdentifier": "nl.streamdeck.starter",
                       "CFBundleExecutable": APP_NAAM, "CFBundleIconFile": "streamdeck.icns",
                       "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0",
                       "NSHighResolutionCapable": True}, f)
    starter = os.path.join(macos, APP_NAAM)
    import shlex
    with open(starter, "w") as f:
        f.write("#!/bin/sh\nexec " + " ".join(shlex.quote(c) for c in cmd) + ' "$@"\n')
    os.chmod(starter, 0o755)
    shutil.copyfile(pictogram("icns"), os.path.join(bronnen, "streamdeck.icns"))
    open(merk, "w").close()
    return app


def maak_snelkoppeling(script):
    """Zet de app tussen de gewone programma's: app-menu (Linux), Startmenu
    (Windows) of de map Programma's (macOS). Opnieuw starten via die weg
    toont ook het venster van een al (verborgen) draaiende app."""
    cmd = start_commando(script, verborgen=False)
    n = os_naam()
    if n == "mac":
        if is_bevroren():
            return None                      # de gebouwde .app ís het programma al
        return _mac_starter(cmd)
    if n == "linux":
        basis = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        pad = os.path.join(basis, "applications", "streamdeck.desktop")
        os.makedirs(os.path.dirname(pad), exist_ok=True)
        with open(pad, "w", encoding="utf-8") as f:
            f.write(_desktop_bestand(cmd))
        return pad
    if n == "win":
        programmas = os.path.join(os.environ.get("APPDATA", ""),
                                  r"Microsoft\Windows\Start Menu\Programs")
        lnk = os.path.join(programmas, f"{APP_NAAM}.lnk")
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:SD_LNK);"
              "$s.TargetPath=$env:SD_EXE;$s.Arguments=$env:SD_ARGS;"
              "$s.WorkingDirectory=$env:SD_MAP;$s.IconLocation=$env:SD_ICO;"
              "$s.Description='StreamDeck';$s.Save()")
        env = dict(os.environ, SD_LNK=lnk, SD_EXE=cmd[0],
                   SD_ARGS=subprocess.list2cmdline(cmd[1:]),
                   SD_MAP=os.path.dirname(cmd[-1] if len(cmd) > 1 else cmd[0]),
                   SD_ICO=pictogram("ico") + ",0")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       env=env, capture_output=True, timeout=30, creationflags=_WIN_GEEN_VENSTER)
        return lnk
    return None


def installeer(script):
    """Na het installeren van de gebouwde app (bouw_app.py): menu-item en
    starten-bij-inloggen naar deze versie laten wijzen, zonder venster."""
    data = laad_instellingen()
    if not data.get("eerste_start_gedaan") or autostart_aan():
        zet_autostart(True, script)
    maak_snelkoppeling(script)
    data["eerste_start_gedaan"] = True
    data["snelkoppeling"] = snelkoppeling_sleutel(script)
    bewaar_instellingen(data)


def deinstalleer():
    """Menu-item en starten bij inloggen weghalen (het verwijderprogramma
    ruimt de app zelf op). Tegels en instellingen blijven staan."""
    try:
        zet_autostart(False, "")
    except Exception:
        pass
    n = os_naam()
    paden = []
    if n == "linux":
        basis = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        paden = [os.path.join(basis, "applications", "streamdeck.desktop"),
                 os.path.join(basis, "icons", "hicolor", "256x256", "apps", "streamdeck.png")]
    elif n == "win":
        paden = [os.path.join(os.environ.get("APPDATA", ""),
                              r"Microsoft\Windows\Start Menu\Programs", f"{APP_NAAM}.lnk")]
    for pad in paden:
        try:
            os.remove(pad)
        except OSError:
            pass
    data = laad_instellingen()
    data.pop("snelkoppeling", None)
    try:
        bewaar_instellingen(data)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Venster
# ---------------------------------------------------------------------------
def donkere_titelbalk(venster):
    """Windows 10/11: donkere titelbalk bij het donkere thema. (macOS en Linux
    volgen de titelbalk van het systeem.)"""
    if os_naam() != "win":
        return
    try:
        import ctypes
        venster.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(venster.winfo_id())
        aan = ctypes.c_int(1)
        for attribuut in (20, 19):           # DWMWA_USE_IMMERSIVE_DARK_MODE (nieuw, oud)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribuut, ctypes.byref(aan), ctypes.sizeof(aan)) == 0:
                break
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Meldingen (alleen gebruikt als het venster verborgen is)
# ---------------------------------------------------------------------------
def toon_melding(titel, tekst):
    try:
        n = os_naam()
        if n == "linux" and shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", APP_NAAM, titel, tekst],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif n == "mac":
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.Popen(["osascript", "-e",
                              f'display notification "{esc(tekst)}" with title "{esc(titel)}"'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Windows: geen eenvoudige ingebouwde manier zonder extra pakketten;
        # de fout staat in het logboek en in de statusregel.
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Eén app tegelijk
# ---------------------------------------------------------------------------
class EenInstantie:
    """Luistert op 127.0.0.1. Een tweede start stuurt "TOON" en stopt; de
    eerste toont dan zijn venster. Zo kan de app verborgen draaien en open je
    hem gewoon opnieuw via het menu/Startmenu."""

    def __init__(self, bij_toon, bij_stop=None):
        self.bij_toon = bij_toon
        self.bij_stop = bij_stop             # "STOP": netjes afsluiten (bij een update)
        self.sok = None

    def probeer_eerste(self):
        """True: wij zijn de eerste (en luisteren nu). False: er draait er al één."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os_naam() == "win":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", EEN_INSTANTIE_POORT))
            s.listen(4)
        except OSError:
            s.close()
            return not self._is_streamdeck_app()   # poort bezet door iets anders: gewoon starten
        self.sok = s
        threading.Thread(target=self._luister, daemon=True).start()
        return True

    @staticmethod
    def _is_streamdeck_app():
        try:
            with socket.create_connection(("127.0.0.1", EEN_INSTANTIE_POORT), timeout=1) as c:
                c.settimeout(1)
                return c.recv(32).startswith(b"STREAMDECK")
        except OSError:
            return False

    @staticmethod
    def vraag_stoppen():
        """Vraag de draaiende app om af te sluiten (gebruikt bij installeren)."""
        try:
            with socket.create_connection(("127.0.0.1", EEN_INSTANTIE_POORT), timeout=2) as c:
                c.settimeout(2)
                if c.recv(32).startswith(b"STREAMDECK"):
                    c.sendall(b"STOP\n")
                    return True
        except OSError:
            pass
        return False

    @staticmethod
    def vraag_tonen():
        """Vraag de draaiende app zijn venster te tonen."""
        try:
            with socket.create_connection(("127.0.0.1", EEN_INSTANTIE_POORT), timeout=2) as c:
                c.settimeout(2)
                if c.recv(32).startswith(b"STREAMDECK"):
                    c.sendall(b"TOON\n")
                    return True
        except OSError:
            pass
        return False

    def _luister(self):
        while True:
            try:
                c, _ = self.sok.accept()
            except OSError:
                return
            try:
                c.settimeout(2)
                c.sendall(b"STREAMDECK\n")
                data = b""
                while not data.endswith(b"\n"):
                    stuk = c.recv(64)
                    if not stuk:
                        break
                    data += stuk
                if data.strip() == b"TOON":
                    self.bij_toon()
                elif data.strip() == b"STOP" and self.bij_stop:
                    self.bij_stop()
                # Wachten tot de andere kant sluit: dan blijft de TIME_WAIT bij
                # hém en kan deze poort na een herstart meteen weer gebruikt worden.
                c.recv(1)
            except OSError:
                pass
            finally:
                c.close()

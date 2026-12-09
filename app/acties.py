#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
App-acties: dingen die de streamdeck zelf niet kan en die de app op de
computer uitvoert. De firmware stuurt "RUN:<tegel>:<actie>" zodra zo'n tegel
ingedrukt wordt.

  mic            microfoon (standaard-invoerapparaat) dempen / weer aanzetten
  open:<doel>    programma, bestand, map of website openen, bijv.
                   open:firefox            (naam van een programma)
                   open:Spotify            (macOS: app-naam; Linux: ook .desktop-naam)
                   open:https://example.org
                   open:C:\\Pad\\naar\\programma.exe --met argumenten
                   open:~/Documenten

Toetsen en mediatoetsen (volume, volgend nummer, ...) doet de streamdeck zelf
als USB-toetsenbord; daar komt deze module niet aan te pas.

Werkt op Windows, macOS en Linux. Alleen de standaardbibliotheek is nodig;
op Windows maakt `pycaw` het dempen sneller (anders via PowerShell).
"""

import base64
import configparser
import glob
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys

log = logging.getLogger("streamdeck.acties")

# "schema:" aan het begin = URL/URI (https:, spotify:, ms-settings:, ...), maar
# niet een Windows-schijfletter als "C:".
_URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:")

_WIN_GEEN_VENSTER = 0x08000000      # CREATE_NO_WINDOW
_WIN_LOSGEKOPPELD = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


class ActieFout(RuntimeError):
    """Actie kon niet uitgevoerd worden (met een uitleg voor de gebruiker)."""


def os_naam():
    """'win', 'mac' of 'linux' — zo meldt de app zich ook bij de firmware."""
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "mac"
    return "linux"


def is_app_actie(actie):
    a = actie.strip().lower()
    return a == "mic" or a.startswith("open:")


def voer_uit(actie, opslagmap=None):
    """Voer een app-actie uit. Geeft een korte beschrijving terug voor de
    statusregel; gooit ActieFout als het niet lukt."""
    a = actie.strip()
    if a.lower() == "mic":
        gedempt = wissel_microfoon(opslagmap)
        return "microfoon gedempt" if gedempt else "microfoon aan"
    if a.lower().startswith("open:"):
        doel = a[5:].strip()
        if not doel:
            raise ActieFout("open: zonder programma of adres")
        open_doel(doel)
        return f"geopend: {doel}"
    raise ActieFout(f"onbekende app-actie: {actie!r}")


# ---------------------------------------------------------------------------
# Hulpjes
# ---------------------------------------------------------------------------
def _draai(cmd, timeout=8):
    """Kort commando uitvoeren en wachten; Engelse uitvoer voor het parsen."""
    kwargs = {}
    if os_naam() == "win":
        kwargs["creationflags"] = _WIN_GEEN_VENSTER
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          env=dict(os.environ, LC_ALL="C", LANG="C"), **kwargs)


def start_hulpproces(cmd, **kwargs):
    """Langlopend hulpproces (pactl subscribe, dbus-monitor, parec, osascript)
    dat met de app mee stopt, ook als de app crasht of hard gestopt wordt.

    Op macOS/Linux draait het via een mini-wachter: `sh` start het proces en
    leest de stdin-pijp van de app; gaat die dicht (app weg of stop_hulpproces),
    dan stopt de wachter het proces. Kost niets zolang alles draait."""
    if os.name != "posix":
        kwargs.setdefault("stdin", subprocess.DEVNULL)
        return subprocess.Popen(cmd, **kwargs)
    wachter = ('"$@" </dev/null & kind=$!; exec >&- 2>&-; '
               'cat >/dev/null; kill "$kind" 2>/dev/null')
    kwargs["stdin"] = subprocess.PIPE
    return subprocess.Popen(["sh", "-c", wachter, "sh", *cmd], **kwargs)


def stop_hulpproces(proc):
    """Stop een proces uit start_hulpproces (pijp dicht -> wachter stopt het)."""
    if proc is None:
        return
    try:
        if proc.stdin:
            proc.stdin.close()
        else:
            proc.terminate()
        proc.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass


def _start(cmd):
    """Programma starten en loslaten: het blijft draaien als de app stopt."""
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
    if os_naam() == "win":
        kwargs["creationflags"] = _WIN_LOSGEKOPPELD
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


# ---------------------------------------------------------------------------
# Microfoon dempen
# ---------------------------------------------------------------------------
def wissel_microfoon(opslagmap=None):
    """Dempen aan/uit wisselen. Geeft True terug als de microfoon nu gedempt is."""
    n = os_naam()
    if n == "linux":
        gedempt = _mic_linux()
    elif n == "mac":
        gedempt = _mic_mac(opslagmap)
    else:
        gedempt = _mic_windows()
    _laatst_bekend["mic"] = gedempt
    return gedempt


def _mic_linux():
    # PipeWire (huidige distributies), dan PulseAudio, dan kale ALSA.
    if shutil.which("wpctl"):
        r = _draai(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"])
        if r.returncode == 0:
            st = _draai(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"])
            return "MUTED" in st.stdout
    if shutil.which("pactl"):
        r = _draai(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"])
        if r.returncode == 0:
            st = _draai(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"])
            return "yes" in st.stdout.lower()
    if shutil.which("amixer"):
        r = _draai(["amixer", "set", "Capture", "toggle"])
        if r.returncode == 0:
            return "[off]" in r.stdout
    raise ActieFout("Kan de microfoon niet dempen: wpctl, pactl en amixer ontbreken.")


def _mic_mac(opslagmap):
    # macOS heeft geen "dempen" voor de invoer; het invoervolume op 0 zetten
    # is wat o.a. Control Center-hulpjes ook doen. Het oude volume bewaren we
    # om het daarna terug te zetten.
    bewaar = os.path.join(opslagmap or os.path.expanduser("~"), "mic_volume.txt")
    r = _draai(["osascript", "-e", "input volume of (get volume settings)"])
    huidig = r.stdout.strip()
    if r.returncode != 0 or not huidig.isdigit():
        raise ActieFout("macOS geeft geen microfoonvolume (heeft dit invoerapparaat "
                        "geen volumeregeling?).")
    if int(huidig) > 0:
        try:
            with open(bewaar, "w") as f:
                f.write(huidig)
        except OSError:
            pass
        _draai(["osascript", "-e", "set volume input volume 0"])
        return True
    vorig = 75
    try:
        with open(bewaar) as f:
            vorig = max(1, min(100, int(f.read().strip())))
    except (OSError, ValueError):
        pass
    _draai(["osascript", "-e", f"set volume input volume {vorig}"])
    return False


def _mic_windows():
    try:
        return _mic_windows_pycaw()
    except ImportError:
        pass
    except Exception as e:                      # pycaw-versieverschillen e.d.
        log.warning("pycaw lukte niet (%s); probeer PowerShell", e)
    return _mic_windows_powershell()


def _mic_windows_pycaw():
    from ctypes import POINTER, cast
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    try:
        comtypes.CoInitialize()                 # COM per thread; dubbel is onschadelijk
    except OSError:
        pass
    apparaat = AudioUtilities.GetMicrophone()
    if apparaat is None:
        raise ActieFout("Geen microfoon gevonden.")
    # Nieuwere pycaw geeft een wrapper met .EndpointVolume, oudere een IMMDevice.
    volume = getattr(apparaat, "EndpointVolume", None)
    if volume is None:
        interface = apparaat.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = cast(interface, POINTER(IAudioEndpointVolume))
    nieuw = not bool(volume.GetMute())
    volume.SetMute(nieuw, None)
    return nieuw


# Core Audio via PowerShell (geen extra Python-pakketten nodig). Dempt het
# standaard-opnameapparaat én het standaard-communicatieapparaat (Teams,
# Discord e.d. gebruiken vaak dat laatste).
_PS_MIC = r"""
$code = @'
using System;
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
  int f(); int g(); int h(); int i();
  int SetMasterVolumeLevelScalar(float fLevel, Guid ctx);
  int j();
  int GetMasterVolumeLevelScalar(out float pfLevel);
  int k(); int l(); int m(); int n();
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid ctx);
  int GetMute(out bool pbMute);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {
  int Activate(ref Guid id, int clsCtx, IntPtr activationParams, out IAudioEndpointVolume aev);
}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
  int f();
  int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint);
}
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
public static class SdMic {
  static IAudioEndpointVolume Vol(int role) {
    var e = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
    IMMDevice dev;
    Marshal.ThrowExceptionForHR(e.GetDefaultAudioEndpoint(1, role, out dev));
    IAudioEndpointVolume v;
    Guid iid = typeof(IAudioEndpointVolume).GUID;
    Marshal.ThrowExceptionForHR(dev.Activate(ref iid, 23, IntPtr.Zero, out v));
    return v;
  }
  public static bool Toggle() {
    var v = Vol(0);
    bool m;
    Marshal.ThrowExceptionForHR(v.GetMute(out m));
    bool nieuw = !m;
    Marshal.ThrowExceptionForHR(v.SetMute(nieuw, Guid.Empty));
    try { Marshal.ThrowExceptionForHR(Vol(2).SetMute(nieuw, Guid.Empty)); } catch { }
    return nieuw;
  }
}
'@
Add-Type -TypeDefinition $code
[SdMic]::Toggle()
"""


def _mic_windows_powershell():
    gecodeerd = base64.b64encode(_PS_MIC.encode("utf-16-le")).decode("ascii")
    r = _draai(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", gecodeerd], timeout=20)
    uit = r.stdout.strip().splitlines()
    if r.returncode != 0 or not uit or uit[-1].strip() not in ("True", "False"):
        raise ActieFout(f"Microfoon dempen via PowerShell mislukt: {(r.stderr or r.stdout).strip()[:300]}")
    return uit[-1].strip() == "True"


# ---------------------------------------------------------------------------
# Status uitlezen: staan microfoon / speakers gedempt? (voor de streep op de
# tegel, ook als je via het toetsenbord of een ander programma dempt)
# ---------------------------------------------------------------------------
_laatst_bekend = {"mic": None, "speaker": None}


def lees_status(welke=("mic", "speaker")):
    """{"mic": True/False/None, "speaker": ...}; True = gedempt, None = onbekend."""
    uit = {}
    n = os_naam()
    try:
        if n == "linux":
            uit = _status_linux(welke)
        elif n == "mac":
            uit = _status_mac()
        else:
            uit = _status_windows(welke)
    except Exception as e:
        log.debug("status lezen mislukt: %s", e)
    for k in welke:
        if uit.get(k) is None:
            uit[k] = _laatst_bekend.get(k)     # bijv. Windows zonder pycaw
    return uit


def _status_linux(welke):
    uit = {}
    doelen = {"mic": ("@DEFAULT_AUDIO_SOURCE@", "@DEFAULT_SOURCE@", "get-source-mute"),
              "speaker": ("@DEFAULT_AUDIO_SINK@", "@DEFAULT_SINK@", "get-sink-mute")}
    for k in welke:
        wp, pa, pa_cmd = doelen[k]
        if shutil.which("wpctl"):
            r = _draai(["wpctl", "get-volume", wp], timeout=3)
            if r.returncode == 0 and "Volume" in r.stdout:
                uit[k] = "MUTED" in r.stdout
                continue
        if shutil.which("pactl"):
            r = _draai(["pactl", pa_cmd, pa], timeout=3)
            if r.returncode == 0:
                uit[k] = "yes" in r.stdout.lower()
    return uit


def _status_mac():
    # "output volume:50, input volume:0, alert volume:100, output muted:false"
    r = _draai(["osascript", "-e", "get volume settings"], timeout=5)
    uit = {}
    m = re.search(r"input volume:(\d+)", r.stdout)
    if m:
        uit["mic"] = int(m.group(1)) == 0            # onze "demping" = invoervolume 0
    m = re.search(r"output muted:(true|false)", r.stdout)
    if m:
        uit["speaker"] = m.group(1) == "true"
    return uit


_win_cache = {}                     # soort -> (volume-interface, tijdstip); per thread
_WIN_CACHE_SECONDEN = 15            # zo vaak opnieuw het standaardapparaat opzoeken


def _status_windows(welke):
    try:
        import comtypes
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except ImportError:
        return {}
    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    import time
    uit = {}
    for k in welke:
        # Het apparaat opzoeken kost een paar ms; GetMute() zelf bijna niets.
        # Daarom het volume-object even bewaren (en af en toe vernieuwen, voor
        # als je een ander standaardapparaat kiest).
        volume, sinds = _win_cache.get(k, (None, 0.0))
        if volume is None or time.monotonic() - sinds > _WIN_CACHE_SECONDEN:
            apparaat = AudioUtilities.GetMicrophone() if k == "mic" else AudioUtilities.GetSpeakers()
            if apparaat is None:
                _win_cache.pop(k, None)
                continue
            volume = getattr(apparaat, "EndpointVolume", None)
            if volume is None:
                interface = apparaat.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))
            _win_cache[k] = (volume, time.monotonic())
        try:
            uit[k] = bool(volume.GetMute())
        except Exception:
            _win_cache.pop(k, None)          # apparaat weg: volgende keer opnieuw zoeken
    return uit


# macOS: één JavaScript-proces dat elke seconde de volume-instellingen bekijkt
# en alleen bij een verandering een regel schrijft (console.log -> stderr).
# Veel zuiniger dan elke seconde een nieuw osascript starten.
_JXA_STATUS = r"""
var app = Application.currentApplication();
app.includeStandardAdditions = true;
var vorige = "";
while (true) {
  var v = app.getVolumeSettings();
  var s = String(v.inputVolume) + "," + String(v.outputMuted);
  if (s !== vorige) { console.log(s); vorige = s; }
  delay(1);
}
"""


class StatusLuisteraar:
    """Meldt (via bij_wijziging()) dat microfoon- of geluiddemping misschien
    veranderd is, zonder zelf te pollen:
      Linux: `pactl subscribe` (PipeWire en PulseAudio) — echte gebeurtenissen
      macOS: één klein JavaScript-proces dat alleen bij een verandering iets zegt
      Windows: geen (daar is uitlezen via pycaw zo goedkoop dat pollen prima is)
    actief=False betekent: geen luisteraar, dus de aanroeper moet zelf pollen."""

    def __init__(self, bij_wijziging):
        import threading
        import time
        self.gestart = time.monotonic()
        self.actief = False
        self._proc = None
        n = os_naam()
        if n == "linux" and shutil.which("pactl"):
            cmd = ["pactl", "subscribe"]
            # Alleen geluidsapparaten en de server (ander standaardapparaat),
            # niet de 'client'-meldingen die elk los commando veroorzaakt.
            relevant = re.compile(r" on (sink|source|server)\b").search
        elif n == "mac":
            cmd = ["osascript", "-l", "JavaScript", "-e", _JXA_STATUS]
            relevant = lambda regel: True    # noqa: E731
        else:
            return
        try:
            self._proc = start_hulpproces(cmd, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, text=True, bufsize=1,
                                          env=dict(os.environ, LC_ALL="C", LANG="C"))
        except OSError:
            return
        self.actief = True
        threading.Thread(target=self._lees, args=(relevant, bij_wijziging), daemon=True).start()

    def _lees(self, relevant, bij_wijziging):
        try:
            for regel in self._proc.stdout:
                if relevant(regel):
                    bij_wijziging()
        except (OSError, ValueError):
            pass
        self.actief = False                  # proces gestopt: aanroeper valt terug op pollen
        stop_hulpproces(self._proc)
        bij_wijziging()

    def stop(self):
        stop_hulpproces(self._proc)


# ---------------------------------------------------------------------------
# Programma / bestand / website openen
# ---------------------------------------------------------------------------
def open_doel(doel):
    pad = os.path.expandvars(os.path.expanduser(doel.strip().strip('"')))
    n = os_naam()
    if n == "win":
        _open_windows(doel, pad)
    elif n == "mac":
        _open_mac(doel, pad)
    else:
        _open_linux(doel, pad)


def _open_windows(doel, pad):
    # Bestaand pad of URL/URI: laat Windows het zelf afhandelen (zoals dubbelklikken).
    if os.path.exists(pad):
        os.startfile(pad)
        return
    if _URI.match(doel):
        os.startfile(doel)
        return
    # "programma" of "programma argumenten" / "\"C:\met spaties\x.exe\" --arg".
    # os.startfile vindt ook namen uit "App Paths" (firefox, chrome, msedge, ...).
    delen = [d.strip('"') for d in shlex.split(doel, posix=False)]
    prog = os.path.expandvars(delen[0])
    try:
        if len(delen) > 1:
            os.startfile(prog, arguments=subprocess.list2cmdline(delen[1:]))
        else:
            os.startfile(prog)
        return
    except OSError as e:
        log.info("startfile(%r) lukte niet (%s); probeer 'start'", prog, e)
    # Laatste poging: 'start' van cmd zoekt ook in PATH.
    r = subprocess.run(f'start "" {doel}', shell=True, capture_output=True, text=True,
                       creationflags=_WIN_GEEN_VENSTER)
    if r.returncode != 0:
        raise ActieFout(f"'{doel}' niet gevonden. Gebruik het volledige pad naar het "
                        "programma (knop 'Bladeren…').")


def _open_mac(doel, pad):
    if os.path.exists(pad):
        _start(["open", pad])                  # ook .app-bundels, mappen en bestanden
        return
    if _URI.match(doel):
        _start(["open", doel])
        return
    naam = doel[:-4] if doel.lower().endswith(".app") else doel
    r = _draai(["open", "-a", naam])           # app-naam: "Spotify", "Safari", ...
    if r.returncode == 0:
        return
    delen = shlex.split(doel)
    if delen and shutil.which(delen[0]):
        _start(delen)
        return
    raise ActieFout(f"Geen app of programma '{doel}' gevonden.")


def _open_linux(doel, pad):
    if os.path.isfile(pad) and os.access(pad, os.X_OK):
        _start([pad])
        return
    if os.path.exists(pad) or _URI.match(doel):
        _start(["xdg-open", pad if os.path.exists(pad) else doel])
        return
    try:
        delen = shlex.split(doel)
    except ValueError:
        delen = doel.split()
    if delen and shutil.which(delen[0]):
        _start(delen)
        return
    # Geen commando in PATH: zoek een programma uit het menu (.desktop), zo
    # werken ook Flatpak/Snap-apps als "open:spotify" of "open:Firefox".
    desktop = zoek_desktop_bestand(doel)
    if desktop:
        _start_desktop(desktop)
        return
    raise ActieFout(f"Geen programma '{doel}' gevonden (niet in PATH en niet in het menu).")


def _desktop_mappen():
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    mappen = [data_home] + data_dirs + [
        "/var/lib/flatpak/exports/share",
        os.path.expanduser("~/.local/share/flatpak/exports/share"),
    ]
    uit = []
    for m in mappen:
        p = os.path.join(m, "applications")
        if os.path.isdir(p) and p not in uit:
            uit.append(p)
    if os.path.isdir("/var/lib/snapd/desktop/applications"):
        uit.append("/var/lib/snapd/desktop/applications")
    return uit


def _lees_desktop(pad):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(pad, encoding="utf-8")
        return cp["Desktop Entry"] if cp.has_section("Desktop Entry") else None
    except (configparser.Error, UnicodeDecodeError, OSError):
        return None


def zoek_desktop_bestand(naam):
    """Beste .desktop-bestand bij een naam ("spotify", "Firefox",
    "org.gnome.Calculator.desktop"); None als er niets past."""
    gezocht = naam.strip().lower()
    if gezocht.endswith(".desktop"):
        gezocht = gezocht[:-8]
    kandidaten = []
    for map_ in _desktop_mappen():
        for pad in glob.glob(os.path.join(map_, "**", "*.desktop"), recursive=True):
            stam = os.path.basename(pad)[:-8].lower()
            delen = re.split(r"[.\-_]", stam)
            rang = None
            if stam == gezocht:
                rang = 0
            else:
                info = _lees_desktop(pad)
                if info is None or info.get("Hidden", "").lower() == "true":
                    continue
                if info.get("Type", "Application") != "Application":
                    continue
                titel = info.get("Name", "").lower()
                if titel == gezocht:
                    rang = 1
                elif gezocht in delen:
                    rang = 2                    # com.spotify.Client, firefox-esr
                elif titel.startswith(gezocht):
                    rang = 3
                if rang is not None and info.get("NoDisplay", "").lower() == "true":
                    rang += 10                  # verborgen items alleen als laatste
            if rang is not None:
                kandidaten.append((rang, pad))
    kandidaten.sort()
    return kandidaten[0][1] if kandidaten else None


def _start_desktop(pad):
    # gtk-launch regelt alles netjes (D-Bus-activatie, omgeving), maar wil een
    # ID uit een standaardmap; anders zelf de Exec-regel uitvoeren.
    if shutil.which("gtk-launch"):
        _start(["gtk-launch", os.path.basename(pad)])
        return
    info = _lees_desktop(pad)
    exec_regel = info.get("Exec", "") if info is not None else ""
    if not exec_regel:
        raise ActieFout(f"{pad} heeft geen Exec-regel.")
    # Veldcodes (%u, %F, ...) weghalen; %% is een letterlijk procentteken.
    delen = [d for d in shlex.split(exec_regel) if not re.fullmatch(r"%[fFuUdDnNickvm]", d)]
    _start([d.replace("%%", "%") for d in delen])


if __name__ == "__main__":
    # Zelftest zonder bijwerkingen.
    assert is_app_actie("mic") and is_app_actie(" Open:firefox") and not is_app_actie("ctrl+c")
    assert _URI.match("https://x") and _URI.match("spotify:") and not _URI.match("C:\\x")
    print("os:", os_naam())
    if os_naam() == "linux":
        for n in ("firefox", "spotify", "konsole", "dolphin"):
            print(f"  .desktop voor {n!r}: {zoek_desktop_bestand(n)}")
    print("ACTIES SELFTEST OK")

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Activiteit en volume voor de strook op de streamdeck:

    [mic] [speaker] 60%   Titel / Artiest   [hoes]

  - Pictogram rood = er is activiteit, grijs = niet.
      Linux/Windows: er klinkt echt iets (je praat, er speelt muziek).
      macOS: het apparaat is in gebruik (live geluid meten kan daar niet
      zonder extra software; "in gebruik" is het oranje-puntje-signaal).
  - Het getal = de volumestand van de speakers; rode streep = geluid uit.

Zuinig en privacyvriendelijk: er wordt alleen gemeten als er iets te meten
valt.
  - Speakers: alleen zolang dat apparaat echt iets afspeelt.
  - Microfoon: alleen zolang een ánder programma die microfoon gebruikt
    (bellen, opnemen). De app gaat dus nooit uit zichzelf meeluisteren.
Er gaat alleen iets naar de streamdeck als een pictogram van kleur wisselt of
het volume verandert.

Per OS:
  Linux    PipeWire/PulseAudio: `pactl subscribe` meldt veranderingen; `parec`
           neemt pas op (8 kHz mono) als er iets klinkt of gebeld wordt.
  Windows  Niveaumeter en volume van Windows zelf (pycaw), zonder op te nemen.
  macOS    CoreAudio rechtstreeks (geen hulpprogramma's): "in gebruik",
           volume en dempen, één keer per seconde.
"""

import array
import ctypes
import ctypes.util
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time

from acties import os_naam, start_hulpproces, stop_hulpproces

log = logging.getLogger("streamdeck.niveau")
EIGEN_NAAM = "StreamDeck-niveau"      # zo herkennen we onze eigen opnamestromen
STANDAARD_MIC = "standaard-mic"
STANDAARD_SPK = "standaard-spk"
MIC, SPK = 0, 1


def ondersteund():
    """(ja/nee, reden)"""
    n = os_naam()
    if n == "linux":
        if shutil.which("parec") and shutil.which("pactl"):
            return True, ""
        return False, "parec/pactl are missing (package pulseaudio-utils)."
    if n == "win":
        try:
            import pycaw  # noqa: F401
            return True, ""
        except ImportError:
            return False, "This needs pycaw (included in the installed app)."
    return True, ""


def naar_procent(piek):
    """Piek 0..1 -> 0..100 op een dB-schaal (-50 dB = 0, 0 dB = 100)."""
    if piek <= 0.00316:
        return 0
    return max(0, min(100, round((20 * math.log10(piek) + 50) * 2)))


# ---------------------------------------------------------------------------
# Apparaten
# ---------------------------------------------------------------------------
def lijst_apparaten():
    """[(id, naam, soort)] met soort "mic" of "spk"; de standaardapparaten eerst."""
    uit = [(STANDAARD_MIC, "Default microphone", "mic"),
           (STANDAARD_SPK, "Default speakers", "spk")]
    try:
        n = os_naam()
        if n == "linux":
            uit += _linux_apparaten()
        elif n == "win":
            uit += _windows_apparaten()
    except Exception as e:
        log.debug("apparaten opvragen mislukt: %s", e)
    return uit


def _pactl(*args):
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5,
                       env=dict(os.environ, LC_ALL="C", LANG="C"))
    return r.stdout if r.returncode == 0 else ""


def _blokken(tekst, kop):
    return [b for b in re.split(rf"^(?={kop} #\d+)", tekst, flags=re.M) if b.startswith(kop)]


def _linux_apparaten():
    uit = []
    for kop, soort, lijst in (("Sink", "spk", "sinks"), ("Source", "mic", "sources")):
        for b in _blokken(_pactl("list", lijst), kop):
            naam = re.search(r"^\s*Name: (.+)$", b, re.M)
            omschrijving = re.search(r"^\s*Description: (.+)$", b, re.M)
            if not naam or naam.group(1).endswith(".monitor"):
                continue
            uit.append((naam.group(1).strip(),
                        (omschrijving.group(1) if omschrijving else naam.group(1)).strip(), soort))
    return uit


def _windows_apparaten():
    from pycaw.pycaw import AudioUtilities
    from pycaw.constants import DEVICE_STATE, EDataFlow
    import comtypes
    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    uit = []
    opsommer = AudioUtilities.GetDeviceEnumerator()
    for stroom, soort in ((EDataFlow.eRender.value, "spk"), (EDataFlow.eCapture.value, "mic")):
        verzameling = opsommer.EnumAudioEndpoints(stroom, DEVICE_STATE.ACTIVE.value)
        for i in range(verzameling.GetCount()):
            apparaat = AudioUtilities.CreateDevice(verzameling.Item(i))
            uit.append((apparaat.id, apparaat.FriendlyName, soort))
    return uit


# ---------------------------------------------------------------------------
# De meter
# ---------------------------------------------------------------------------
class NiveauMeter:
    """banden = [(apparaat_id, "mic") of None, (apparaat_id, "spk") of None].
    bij_activiteit(mic, spk): 100 = actief (rood), 0 = stil, -1 = niet gemeten
    (grijs). bij_volume(procent, gedempt). Beide alleen bij een verandering."""

    DREMPEL = 20               # % op de dB-schaal (~ -40 dB): daaronder telt als stil
    # Zo lang blijft een pictogram rood na het laatste geluid (mic, spk). Langer
    # dan één meting (0,5 s), zodat het tussen twee metingen niet knippert.
    VASTHOUDEN = (1.0, 1.5)

    def __init__(self, banden, bij_activiteit, bij_volume=None):
        self.banden = list(banden)
        self.bij_activiteit = bij_activiteit
        self.bij_volume = bij_volume
        self._stop = threading.Event()
        self._wek = threading.Event()
        self._meet = [False, False]          # neemt deze band nu op?
        self._in_gebruik = [None, None]      # direct gemeld (macOS): True/False
        self._laatst_hard = [0.0, 0.0]       # laatste moment met geluid boven de drempel
        self._gestuurd = None
        self._volume = None
        self._bron = None

    # ---- door de bron aangeroepen ----
    def meting(self, band, piek):
        if naar_procent(piek) >= self.DREMPEL:
            stil_was = time.monotonic() - self._laatst_hard[band] > self.VASTHOUDEN[band]
            self._laatst_hard[band] = time.monotonic()
            if stil_was:
                self._wek.set()              # wordt actief: meteen rood maken

    def zet_actief(self, band, meet):
        if self._meet[band] != meet:
            self._meet[band] = meet
            self._wek.set()

    def zet_in_gebruik(self, band, in_gebruik):
        if self._in_gebruik[band] != in_gebruik:
            self._in_gebruik[band] = in_gebruik
            self._wek.set()

    def zet_volume(self, procent, gedempt):
        waarde = (None if procent is None else int(round(procent)), bool(gedempt))
        if waarde != self._volume and self.bij_volume:
            self._volume = waarde
            try:
                self.bij_volume(-1 if waarde[0] is None else waarde[0], waarde[1])
            except Exception as e:
                log.debug("volume sturen mislukt: %s", e)

    # ---- beheer ----
    def start(self):
        n = os_naam()
        if n == "linux":
            self._bron = _LinuxBron(self)
        elif n == "win":
            self._bron = _WindowsBron(self)
        else:
            self._bron = _MacBron(self)
        threading.Thread(target=self._zendlus, daemon=True).start()
        return True

    def stop(self):
        self._stop.set()
        self._wek.set()
        if self._bron:
            self._bron.stop()

    def _toestand(self, nu):
        uit, wakker_om = [], None
        for b in (MIC, SPK):
            if self.banden[b] is None:
                uit.append(-1)
            elif self._in_gebruik[b] is not None:
                uit.append(100 if self._in_gebruik[b] else 0)
            elif not self._meet[b]:
                uit.append(-1)
            else:
                over = self._laatst_hard[b] + self.VASTHOUDEN[b] - nu
                if over > 0:
                    uit.append(100)
                    wakker_om = over if wakker_om is None else min(wakker_om, over)
                else:
                    uit.append(0)
        return tuple(uit), wakker_om

    def _zendlus(self):
        """Slaapt tot er iets verandert; geen vaste tik. Alleen versturen als
        een pictogram echt van kleur wisselt."""
        while not self._stop.is_set():
            waarden, wakker_om = self._toestand(time.monotonic())
            if waarden != self._gestuurd:
                self._gestuurd = waarden
                try:
                    self.bij_activiteit(*waarden)
                except Exception as e:
                    log.debug("activiteit sturen mislukt: %s", e)
            self._wek.wait(None if wakker_om is None else wakker_om + 0.02)
            self._wek.clear()


# ---------------------------------------------------------------------------
# Linux: PipeWire / PulseAudio
# ---------------------------------------------------------------------------
class _Band:
    def __init__(self, apparaat, soort):
        self.apparaat = apparaat     # id uit lijst_apparaten()
        self.soort = soort           # "mic" / "spk"
        self.proc = None
        self.gestart = 0.0
        self.laatst_geluid = 0.0
        self.stilte = _LinuxBron.STILTE
        self.nacontrole_om = None
        self.opname = None           # naam waarop parec nu opneemt


class _LinuxBron:
    """Speakers: opnemen zodra dat apparaat echt speelt (staat RUNNING). Een
    stroom die wel open staat maar niets stuurt (bijv. speech-dispatcher)
    houdt het apparaat niet wakker en telt dus niet mee. Terwijl wij opnemen
    houdt dat het apparaat RUNNING; daarom stoppen we na STILTE seconden
    zonder geluid en kijken we dan of het in rust gaat (blijft het RUNNING,
    dan speelt er echt iets zachts: verder met meer geduld).
    Microfoon: opnemen zolang een ander programma die microfoon gebruikt.
    Volume: alleen opnieuw lezen als pactl een verandering meldt."""

    RATE = 8000
    BLOK = 8000                     # 0,5 s mono s16 bij 8 kHz: 2 metingen per seconde
    STILTE = 5.0
    LANGE_STILTE = 30.0
    NACONTROLE = 1.5

    def __init__(self, meter):
        self.meter = meter
        self._stop = threading.Event()
        self._herzien = threading.Event()
        self._banden = [_Band(*b) if b else None for b in meter.banden]
        self._sub = None
        try:
            self._sub = start_hulpproces(["pactl", "subscribe"],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         text=True, bufsize=1,
                                         env=dict(os.environ, LC_ALL="C", LANG="C"))
            threading.Thread(target=self._luister, daemon=True).start()
        except OSError as e:
            log.warning("pactl subscribe lukt niet: %s", e)
        self._herzien.set()
        threading.Thread(target=self._beheer, daemon=True).start()

    def _luister(self):
        relevant = re.compile(r" on (sink|sink-input|source|source-output|server)\b").search
        try:
            for regel in self._sub.stdout:
                if relevant(regel):
                    self._herzien.set()
        except (OSError, ValueError):
            pass

    def _volgende_controle(self):
        nu = time.monotonic()
        momenten = []
        for band in self._banden:
            if band is None:
                continue
            if band.nacontrole_om is not None:
                momenten.append(band.nacontrole_om - nu)
            if band.soort == "spk" and band.proc is not None:
                momenten.append(band.laatst_geluid + band.stilte - nu)
        if not self._sub:
            momenten.append(5.0)
        return max(0.05, min(momenten)) if momenten else None

    def _beheer(self):
        vorige_lijst = 0.0
        while not self._stop.is_set():
            gemeld = self._herzien.wait(self._volgende_controle())
            if self._stop.is_set():
                return
            if gemeld:
                time.sleep(0.25)            # meldingen die vlak na elkaar komen samen nemen
                self._herzien.clear()
            nu = time.monotonic()
            gestopt = False
            for i, band in enumerate(self._banden):
                if band and band.soort == "spk" and band.proc is not None \
                        and nu - band.laatst_geluid >= band.stilte:
                    self._stop_parec(i)
                    band.nacontrole_om = nu + self.NACONTROLE
                    gestopt = True
            if gestopt:
                continue
            nacontrole_nu = any(b and b.nacontrole_om is not None and nu >= b.nacontrole_om
                                for b in self._banden)
            if not gemeld and not nacontrole_nu:
                continue
            if nu - vorige_lijst < 0.3:
                time.sleep(0.3 - (nu - vorige_lijst))
            vorige_lijst = time.monotonic()
            try:
                toestand = self._toestand()
            except Exception as e:
                log.debug("pactl mislukt: %s", e)
                continue
            for i, band in enumerate(self._banden):
                if band:
                    self._werk_band_bij(i, band, toestand)

    @staticmethod
    def _toestand():
        standaard_spk = _pactl("get-default-sink").strip()
        standaard_mic = _pactl("get-default-source").strip()
        spelend = set()
        for regel in _pactl("list", "short", "sinks").splitlines():
            delen = regel.split("\t")
            if len(delen) >= 5 and delen[-1].strip() == "RUNNING":
                spelend.add(delen[1])
        bron_naam = {}
        for regel in _pactl("list", "short", "sources").splitlines():
            delen = regel.split("\t")
            if len(delen) > 1:
                bron_naam[delen[0]] = delen[1]
        in_gebruik = set()
        for b in _blokken(_pactl("list", "source-outputs"), "Source Output"):
            if "Corked: no" not in b or f'application.name = "{EIGEN_NAAM}"' in b:
                continue
            m = re.search(r"^\s*Source: (\d+)", b, re.M)
            naam = bron_naam.get(m.group(1)) if m else None
            if naam and not naam.endswith(".monitor"):
                in_gebruik.add(naam)
        return {"spk": standaard_spk, "mic": standaard_mic, "spelend": spelend,
                "in_gebruik": in_gebruik}

    def _werk_band_bij(self, i, band, t):
        if band.soort == "spk":
            naam = t["spk"] if band.apparaat == STANDAARD_SPK else band.apparaat
            opname = f"{naam}.monitor"
            # Volumestand en dempen van deze speaker (alleen na een melding).
            vol = re.search(r"(\d+)%", _pactl("get-sink-volume", naam))
            stil = "yes" in _pactl("get-sink-mute", naam).lower()
            self.meter.zet_volume(int(vol.group(1)) if vol else None, stil)
        else:
            naam = t["mic"] if band.apparaat == STANDAARD_MIC else band.apparaat
            opname = naam
        if band.opname is not None and band.opname != opname:
            self._stop_parec(i)             # ander standaardapparaat gekozen: opnieuw beginnen
        nu = time.monotonic()
        if band.soort == "spk":
            speelt = naam in t["spelend"]
            if band.nacontrole_om is not None:
                if nu < band.nacontrole_om:
                    return
                band.nacontrole_om = None
                band.stilte = self.LANGE_STILTE if speelt else self.STILTE
            aan = speelt
        else:
            aan = naam in t["in_gebruik"]
        self._zet(i, band, aan, opname)

    def _zet(self, i, band, aan, opname):
        loopt = band.proc is not None and band.proc.poll() is None
        if aan and not loopt:
            try:
                proc = start_hulpproces(
                    ["parec", f"--device={opname}", f"--rate={self.RATE}", "--channels=1",
                     "--format=s16le", "--latency-msec=500",
                     f"--property=application.name={EIGEN_NAAM}",
                     "--property=media.role=production"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                log.warning("parec starten mislukt: %s", e)
                return
            band.proc, band.opname = proc, opname
            band.gestart = band.laatst_geluid = time.monotonic()
            threading.Thread(target=self._lees, args=(i, band, proc), daemon=True).start()
            self.meter.zet_actief(i, True)
        elif not aan and loopt:
            self._stop_parec(i)

    def _lees(self, i, band, proc):
        try:
            while True:
                data = proc.stdout.read(self.BLOK)
                if not data:
                    break
                stuk = array.array("h")
                stuk.frombytes(data[:len(data) - len(data) % 2])
                if stuk:
                    piek = max(max(stuk), -min(stuk)) / 32768.0
                    if piek > 0.00316:
                        band.laatst_geluid = time.monotonic()
                    self.meter.meting(i, piek)
        except (OSError, ValueError):
            pass
        stop_hulpproces(proc)
        if band.proc is proc:
            band.proc, band.opname = None, None
            self.meter.zet_actief(i, False)
            if not self._stop.is_set() and time.monotonic() - band.gestart > 2.0:
                self._herzien.set()

    def _stop_parec(self, i):
        band = self._banden[i]
        if band is None:
            return
        proc, band.proc, band.opname = band.proc, None, None
        self.meter.zet_actief(i, False)
        stop_hulpproces(proc)

    def stop(self):
        self._stop.set()
        self._herzien.set()
        for i in (MIC, SPK):
            self._stop_parec(i)
        stop_hulpproces(self._sub)


# ---------------------------------------------------------------------------
# Windows: niveaumeter en volume van Windows zelf (geen opname nodig)
# ---------------------------------------------------------------------------
class _WindowsBron:
    VERNIEUW = 15.0                 # (standaard)apparaat opnieuw opzoeken

    def __init__(self, meter):
        self.meter = meter
        self._stop = threading.Event()
        threading.Thread(target=self._lus, daemon=True).start()

    @staticmethod
    def _apparaat(apparaat_id):
        from pycaw.pycaw import AudioUtilities
        if apparaat_id == STANDAARD_MIC:
            apparaat = AudioUtilities.GetMicrophone()
        elif apparaat_id == STANDAARD_SPK:
            apparaat = AudioUtilities.GetSpeakers()
        else:
            apparaat = AudioUtilities.GetDeviceEnumerator().GetDevice(apparaat_id)
        return getattr(apparaat, "_dev", apparaat) if apparaat is not None else None

    @staticmethod
    def _interface(imm, soort):
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        iface = imm.Activate(soort._iid_, CLSCTX_ALL, None)
        return cast(iface, POINTER(soort))

    def _lus(self):
        try:
            import comtypes
            from pycaw.pycaw import IAudioEndpointVolume, IAudioMeterInformation
            comtypes.CoInitialize()
        except Exception as e:
            log.warning("Windows-niveaumeter niet beschikbaar: %s", e)
            return
        meters, volume, sinds, laatst_geluid = [None, None], None, 0.0, 0.0
        while not self._stop.is_set():
            nu = time.monotonic()
            if nu - sinds > self.VERNIEUW:
                sinds = nu
                volume = None
                for i, band in enumerate(self.meter.banden):
                    meters[i] = None
                    if band:
                        try:
                            imm = self._apparaat(band[0])
                            meters[i] = self._interface(imm, IAudioMeterInformation)
                            if i == SPK:
                                volume = self._interface(imm, IAudioEndpointVolume)
                        except Exception as e:
                            log.debug("meter %s: %s", band, e)
                    self.meter.zet_actief(i, meters[i] is not None)
            for i in (MIC, SPK):
                if meters[i] is None:
                    continue
                try:
                    piek = float(meters[i].GetPeakValue())
                except Exception:
                    meters[i], sinds = None, 0.0
                    continue
                if piek > 0.003:
                    laatst_geluid = nu
                self.meter.meting(i, piek)
            if volume is not None:
                try:
                    self.meter.zet_volume(volume.GetMasterVolumeLevelScalar() * 100,
                                          bool(volume.GetMute()))
                except Exception:
                    volume, sinds = None, 0.0
            # Twee keer per seconde is genoeg voor rood/grijs; rustiger als het stil is.
            self._stop.wait(0.5 if nu - laatst_geluid < 2.0 else 1.0)

    def stop(self):
        self._stop.set()


# ---------------------------------------------------------------------------
# macOS: CoreAudio rechtstreeks (in gebruik, volume, dempen)
# ---------------------------------------------------------------------------
def _vier(code):
    return struct.unpack(">I", code.encode("ascii"))[0]


class _AdresCA(ctypes.Structure):
    _fields_ = [("mSelector", ctypes.c_uint32), ("mScope", ctypes.c_uint32),
                ("mElement", ctypes.c_uint32)]


class _CoreAudio:
    SYSTEEM = 1
    GLOBAAL, UITVOER, INVOER = _vier("glob"), _vier("outp"), _vier("inpt")
    STANDAARD_UIT, STANDAARD_IN = _vier("dOut"), _vier("dIn ")
    IN_GEBRUIK = _vier("gone")          # kAudioDevicePropertyDeviceIsRunningSomewhere
    VOLUME, DEMPEN = _vier("volm"), _vier("mute")

    def __init__(self):
        pad = ctypes.util.find_library("CoreAudio") or \
            "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
        self.lib = ctypes.CDLL(pad)
        f = self.lib.AudioObjectGetPropertyData
        f.restype = ctypes.c_int32
        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(_AdresCA), ctypes.c_uint32,
                      ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        self.lees_ruw = f

    def _lees(self, obj, selector, scope, element, ctype):
        adres = _AdresCA(selector, scope, element)
        waarde = ctype()
        grootte = ctypes.c_uint32(ctypes.sizeof(waarde))
        if self.lees_ruw(obj, ctypes.byref(adres), 0, None, ctypes.byref(grootte),
                         ctypes.byref(waarde)) != 0:
            return None
        return waarde.value

    def standaard(self, invoer):
        return self._lees(self.SYSTEEM, self.STANDAARD_IN if invoer else self.STANDAARD_UIT,
                          self.GLOBAAL, 0, ctypes.c_uint32)

    def in_gebruik(self, apparaat):
        w = self._lees(apparaat, self.IN_GEBRUIK, self.GLOBAAL, 0, ctypes.c_uint32)
        return None if w is None else bool(w)

    def volume(self, apparaat):
        """(procent of None, gedempt) van een uitvoerapparaat."""
        v = self._lees(apparaat, self.VOLUME, self.UITVOER, 0, ctypes.c_float)
        if v is None:                    # geen hoofdregelaar: gemiddelde van links/rechts
            kanalen = [self._lees(apparaat, self.VOLUME, self.UITVOER, k, ctypes.c_float)
                       for k in (1, 2)]
            kanalen = [k for k in kanalen if k is not None]
            v = sum(kanalen) / len(kanalen) if kanalen else None
        stil = self._lees(apparaat, self.DEMPEN, self.UITVOER, 0, ctypes.c_uint32)
        return (None if v is None else v * 100), bool(stil)


def coreaudio_beschikbaar():
    if os_naam() != "mac":
        return False
    try:
        ca = _CoreAudio()
        return ca.standaard(False) is not None
    except OSError:
        return False


class _MacBron:
    """Eén keer per seconde een paar CoreAudio-aanroepen binnen de app zelf:
    geen hulpprogramma's, bijna geen CPU. Alleen de standaardapparaten."""
    INTERVAL = 1.0

    def __init__(self, meter):
        self.meter = meter
        self._stop = threading.Event()
        try:
            self.ca = _CoreAudio()
        except OSError as e:
            log.warning("CoreAudio niet beschikbaar: %s", e)
            self.ca = None
            return
        threading.Thread(target=self._lus, daemon=True).start()

    def _lus(self):
        while not self._stop.is_set():
            try:
                if self.meter.banden[MIC]:
                    mic = self.ca.standaard(True)
                    self.meter.zet_in_gebruik(MIC, bool(mic) and bool(self.ca.in_gebruik(mic)))
                if self.meter.banden[SPK]:
                    spk = self.ca.standaard(False)
                    if spk:
                        self.meter.zet_in_gebruik(SPK, bool(self.ca.in_gebruik(spk)))
                        self.meter.zet_volume(*self.ca.volume(spk))
            except Exception as e:
                log.debug("CoreAudio lezen mislukt: %s", e)
            self._stop.wait(self.INTERVAL)

    def stop(self):
        self._stop.set()


if __name__ == "__main__":
    print("ondersteund:", ondersteund())
    for a in lijst_apparaten():
        print("  ", a)
    assert naar_procent(0) == 0 and naar_procent(1.0) == 100 and 0 < naar_procent(0.05) < 100
    assert _vier("gone") == 0x676F6E65
    print("NIVEAU SELFTEST OK")

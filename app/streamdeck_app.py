#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
StreamDeck-app voor de ESP32-S3 streamdeck (Windows, macOS en Linux).

Wat de app doet:
  - verbindt automatisch met de streamdeck zodra die aan deze computer hangt
    (ook na een KVM-wissel of als de kabel er later in gaat)
  - voert app-acties uit als je op zo'n tegel tikt: microfoon dempen en
    programma's/websites openen
  - per tegel instellen: label, actie, plaatje of emoji
  - draait verborgen op de achtergrond; start bij inloggen

Toetscombinaties en mediatoetsen (volume, volgend nummer, ...) doet de
streamdeck zelf als USB-toetsenbord: die werken ook zonder deze app.

Gebruik:
    python streamdeck_app.py               # app openen (of het venster van de al draaiende app tonen)
    python streamdeck_app.py --verborgen   # starten zonder venster (zo start hij bij inloggen)
    python streamdeck_app.py --selftest    # zelftests zonder hardware
    StreamDeck --stop / --deinstalleer     # voor de installatieprogramma's
    python bouw_app.py                     # als gewoon programma bouwen en installeren
"""

import base64
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

HIER = os.path.dirname(os.path.abspath(__file__))
if HIER not in sys.path:
    sys.path.insert(0, HIER)


def _herstel_omgeving():
    """De gebouwde app (PyInstaller, Linux) zet LD_LIBRARY_PATH op zijn eigen
    meegeleverde bibliotheken. Programma's die de app start (busctl, pactl,
    xdg-open, programma's van een tegel) moeten die van het systeem gebruiken,
    anders weigeren ze (bijv. busctl: 'OPENSSL_3.4.0 not found'). De app zelf
    merkt hier niets van: de lader heeft het pad bij het starten al gelezen."""
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        oud = os.environ.get("LD_LIBRARY_PATH_ORIG")
        if oud is not None:
            os.environ["LD_LIBRARY_PATH"] = oud
        else:
            os.environ.pop("LD_LIBRARY_PATH", None)


_herstel_omgeving()

from sdlink import (StreamDeckLink, vind_poorten, poort_vingerafdruk,  # noqa: E402
                    VerbindingWeg, MAX_LABEL, MAX_ACTIE)
from image_tools import (maak_tegelbgr, maak_emoji_bgr, maak_emoji_beeld, png_bytes,  # noqa: E402
                         heeft_pillow, normaliseer_emoji, beeld_naar_bgr, kleur_uit_hoes,
                         BeeldFout, GEEN_PILLOW)
import acties   # noqa: E402
import systeem  # noqa: E402
try:
    import pictogrammen   # noqa: E402  (vereist Pillow)
except ImportError:
    pictogrammen = None
import niveau  # noqa: E402
import nuspeelt  # noqa: E402
import tegelopslag  # noqa: E402
import versie  # noqa: E402
import bijwerken  # noqa: E402

SCRIPT = os.path.abspath(__file__)
log = logging.getLogger("streamdeck.app")

# Standaardkleuren van de tegels: zelfde lijst als TEGEL_KLEuren in src/config.h.
TEGEL_KLEUREN = ("#3b6fd6", "#c2493f", "#3a9a63", "#c98a2b",
                 "#7d55c7", "#2f9aa0", "#b0567a", "#5b6b84", "#4b5563")
# Te kiezen in het tegelvenster: de standaardkleuren plus een paar extra.
KLEURKEUZE = TEGEL_KLEUREN + ("#1f2329", "#d9a521", "#d1d5db")


def is_licht(kleur):
    """'#rrggbb' -> True als er donkere tekst op moet (zelfde grens als de firmware)."""
    r, g, b = (int(kleur[k:k + 2], 16) for k in (1, 3, 5))
    return (r * 299 + g * 587 + b * 114) / 1000 > 160

# (code voor de firmware, keuzetekst, kort label op de tegel)
MEDIA = [
    ("volup", "Volume up", "Volume +"),
    ("voldown", "Volume down", "Volume -"),
    ("mute", "Mute speakers", "Mute"),
    ("playpause", "Play / pause", "Play/Pause"),
    ("next", "Next track", "Next"),
    ("prev", "Previous track", "Previous"),
    ("stop", "Stop", "Stop"),
    ("ff", "Fast forward", "Forward"),
    ("rew", "Rewind", "Rewind"),
]
# Tegels met een aan/uit-status: de streamdeck tekent een rode streep als het
# geluid of de microfoon van deze computer gedempt is.
STATUS_SOORT = {"mic": "mic", "mute": "speaker"}
MEDIA_ALIASSEN = {"play": "playpause", "pause": "playpause", "previous": "prev"}
MEDIA_CODES = {code for code, _, _ in MEDIA}

SOORTEN = [
    ("geen", "Nothing"),
    ("toetsen", "Keyboard shortcut"),
    ("media", "Volume / media"),
    ("mic", "Mute microphone"),
    ("open", "Open an app or website"),
]

SNELLE_EMOJI = ("🎤 🔇 🔊 🔉 🔈 ⏯️ ⏭️ ⏮️ 🎵 🎧 "
                "🌐 📁 💬 📧 📅 🎮 📷 🎬 💻 🖥️ "
                "⌨️ 🔒 ⚙️ 💡 ⭐ ✅ ❌ 🔥 ☕ 🚀").split()


def soort_van(actie):
    """Actietekst -> (soort, waarde) voor de editor."""
    a = actie.strip()
    laag = a.lower()
    if not a:
        return "geen", ""
    if laag == "mic":
        return "mic", ""
    if laag.startswith("open:"):
        return "open", a[5:].strip()
    code = MEDIA_ALIASSEN.get(laag, laag)
    if code in MEDIA_CODES:
        return "media", code
    return "toetsen", a


def _programmanaam(doel):
    # Zelf splitsen op / én \: een Windows-pad moet ook op een Mac/Linux-pc
    # (andere kant van de KVM) netjes kort getoond worden.
    naam = re.split(r"[\\/]", doel.strip().strip('"').rstrip("/\\"))[-1] or doel
    for ext in (".exe", ".app", ".desktop", ".lnk", ".bat", ".sh"):
        if naam.lower().endswith(ext):
            naam = naam[:-len(ext)]
    if "://" in doel:
        naam = doel.split("://", 1)[1].split("/", 1)[0]
    return naam


def beschrijf(actie):
    """Korte omschrijving voor op de tegel in de app."""
    soort, waarde = soort_van(actie)
    if soort == "geen":
        return ""
    if soort == "media":
        return next(kort for code, _, kort in MEDIA if code == waarde)
    if soort == "mic":
        return "Microphone"
    if soort == "open":
        return "Open " + _programmanaam(waarde)
    return waarde


def _kap(tekst, max_bytes):
    while len(tekst.encode("utf-8")) > max_bytes:
        tekst = tekst[:-1]
    return tekst


# ---------------------------------------------------------------------------
# Achtergrondwerk
# ---------------------------------------------------------------------------
class AutoVerbinder:
    """Zoekt de streamdeck, verbindt, meldt zich aan en merkt het wegvallen
    (kabel eruit, KVM naar een andere computer). Daarna gewoon opnieuw zoeken.
    Draait in een eigen thread; terugroepfuncties komen ook uit die thread."""

    def __init__(self, bij_actie, bij_verbonden, bij_verbroken, bij_status,
                 computer_id=None, computer_naam=None, bij_druk=None, bij_event=None,
                 opslag=None):
        self.opslag = opslag                 # lokale kopie van de tegels (of None)
        self.bij_druk = bij_druk
        self.bij_event = bij_event
        self.computer_id = computer_id
        self.computer_naam = computer_naam
        self.bij_actie = bij_actie
        self.bij_verbonden = bij_verbonden
        self.bij_verbroken = bij_verbroken
        self.bij_status = bij_status
        self.link = None
        self._stop = threading.Event()
        self._pauze = threading.Event()      # tijdens het flashen: poort niet aanraken
        self._wek = threading.Event()        # gezet door de leesdraad als de poort wegvalt
        self._laatste_status = None
        self._thread = threading.Thread(target=self._lus, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wek.set()
        if self.link:
            self.link.sluit()

    def pauzeer(self, wacht=15.0):
        """Verbinding loslaten en niet opnieuw verbinden tot hervat()."""
        self._pauze.set()
        self._wek.set()
        tot = time.monotonic() + wacht
        while self.link is not None and time.monotonic() < tot:
            time.sleep(0.05)
        time.sleep(0.3)                      # het OS de poort laten vrijgeven

    def hervat(self):
        self._pauze.clear()
        self._wek.set()

    def _status(self, tekst):
        if tekst != self._laatste_status:
            self._laatste_status = tekst
            self.bij_status(tekst)

    def _probeer(self, poort):
        link = None
        try:
            link = StreamDeckLink(poort, bij_actie=self.bij_actie, bij_druk=self.bij_druk,
                                  bij_weg=self._wek.set, bij_event=self.bij_event)
            link.begroet(pogingen=2, timeout=1.5)
            if link.versie >= FIRMWARE_LICHT:
                link.licht(False)            # donker tot alles geladen is
            # Eigen profiel van deze computer (nieuw = kopie van Standaard)
            link.profiel, link.profiel_status = link.meld_aan(
                acties.os_naam(), self.computer_id, self.computer_naam)
            return link, None
        except Exception as e:
            if link:
                link.sluit()
            return None, e

    @staticmethod
    def _poort_bestaat(poort):
        # Windows: COM-poorten zijn geen paden; daar merkt de leesdraad het
        # wegvallen (lezen geeft dan een fout).
        return os.path.exists(poort) if os.name == "posix" else True

    # Zonder streamdeck: elke halve seconde een goedkope blik op de lijst met
    # seriële poorten (0,01 ms); de volledige zoektocht (~4 ms) alleen als die
    # lijst verandert, na een mislukte poging, of als vangnet af en toe.
    ZOEK_INTERVAL = 0.5
    VANGNET_SCAN = 30.0
    OPNIEUW_PROBEREN = 3.0
    # Met streamdeck: de leesdraad wekt ons zodra de poort wegvalt; dit is
    # alleen een vangnet.
    CONTROLE_INTERVAL = 5.0

    def _lus(self):
        vorige_afdruk = object()             # forceert de eerste volledige zoektocht
        volgende_scan = 0.0
        while not self._stop.is_set():
            if self._pauze.is_set():
                if self.link is not None:
                    oud, self.link = self.link, None
                    oud.sluit()
                    self.bij_verbroken()
                self._status("Updating the streamdeck…")
                self._wek.wait(0.5)
                self._wek.clear()
                vorige_afdruk = object()     # na het hervatten meteen zoeken
                volgende_scan = 0.0
                continue
            if self.link is None:
                afdruk = poort_vingerafdruk()
                nu = time.monotonic()
                if afdruk is None or afdruk != vorige_afdruk or nu >= volgende_scan:
                    vorige_afdruk = afdruk
                    volgende_scan = nu + self.VANGNET_SCAN
                    if self._zoek_en_verbind():
                        continue
                    if self.link is None and self._laatste_poging_mislukt:
                        volgende_scan = nu + self.OPNIEUW_PROBEREN
                self._stop.wait(self.ZOEK_INTERVAL)
            else:
                self._wek.wait(self.CONTROLE_INTERVAL)
                self._wek.clear()
                if self._stop.is_set():
                    break
                if self._pauze.is_set():
                    continue
                if self.link.weg or not self._poort_bestaat(self.link.poort):
                    oud, self.link = self.link, None
                    oud.sluit()
                    log.info("verbinding met %s weg", oud.poort)
                    self.bij_verbroken()
                    vorige_afdruk = object()   # meteen opnieuw kijken
                    volgende_scan = 0.0

    _laatste_poging_mislukt = False

    def _zoek_en_verbind(self):
        """True als er nu een verbinding is."""
        self._laatste_poging_mislukt = False
        poorten = vind_poorten()
        if not poorten:
            self._status("Waiting for the streamdeck…")
            return False
        link, fout = None, None
        for poort in poorten:
            link, fout = self._probeer(poort)
            if link:
                break
        if link and not self._stop.is_set() and self.opslag is not None:
            # Eigen tegels op dit deck zetten (of, eerste keer, van dit deck
            # overnemen) vóór de app als verbonden telt.
            try:
                link.sync_melding = tegelopslag.synchroniseer(link, self.opslag, self._status)
            except Exception as e:
                log.warning("tegels gelijktrekken mislukt: %s", e)
                link.sync_melding = None
            if link.weg:
                link.sluit()
                self._laatste_poging_mislukt = True
                return False
        if link and not self._stop.is_set():
            self._wek.clear()
            self.link = link
            self._laatste_status = None
            log.info("verbonden met %s (firmware %s)", link.poort, link.versie)
            self.bij_verbonden(link)
            return True
        if link:
            link.sluit()
        self._laatste_poging_mislukt = True
        self._status(f"Streamdeck found, but could not connect: {fout}")
        return False


FIRMWARE_LICHT = 10      # vanaf deze firmware: LICHT-commando


class LichtAan:
    """Zet de backlight van de streamdeck aan zodra alles erop staat: het
    profiel, de strook, de rode strepen en het eerste nummer. Zo zie je het
    scherm nooit half opbouwen. Wacht nooit langer dan MAX_WACHT seconden."""

    MAX_WACHT = 2.5

    def __init__(self, link):
        self.link = link
        self._start = time.monotonic()
        self._nodig = {"ui"}
        self._gedaan = set()
        self._slot = threading.Lock()
        self._klaar = threading.Event()
        threading.Thread(target=self._lus, daemon=True).start()

    def nodig(self, *wat):
        with self._slot:
            self._nodig.update(wat)
            self._kijk()

    def gedaan(self, wat):
        with self._slot:
            self._gedaan.add(wat)
            self._kijk()

    def _kijk(self):
        if self._nodig <= self._gedaan:
            self._klaar.set()

    def _lus(self):
        if not self._klaar.wait(self.MAX_WACHT):
            log.info("licht aan na %.1fs zonder %s", self.MAX_WACHT,
                     ", ".join(sorted(self._nodig - self._gedaan)))
        time.sleep(0.05)                     # laatste tekenwerk op de streamdeck afwachten
        if not self.link.weg:
            try:
                self.link.licht(True)
                log.info("scherm aan, %.2fs na verbinden", time.monotonic() - self._start)
            except Exception as e:
                log.debug("licht aanzetten mislukt: %s", e)


class ActieUitvoerder:
    """Voert app-acties één voor één uit in een eigen thread, zodat een trage
    actie (bijv. PowerShell op Windows) de rest van de app niet ophoudt."""

    def __init__(self, bij_klaar):
        self.bij_klaar = bij_klaar
        self.wachtrij = queue.Queue()
        threading.Thread(target=self._lus, daemon=True).start()

    def voeg_toe(self, tegel, actie):
        self.wachtrij.put((tegel, actie))

    def _lus(self):
        opslag = systeem.opslagmap()
        while True:
            tegel, actie = self.wachtrij.get()
            try:
                tekst = acties.voer_uit(actie, opslag)
                log.info("tegel %s: %s -> %s", tegel, actie, tekst)
                self.bij_klaar(tegel, actie, tekst, None)
            except Exception as e:
                log.warning("tegel %s: %s mislukt: %s", tegel, actie, e)
                self.bij_klaar(tegel, actie, None, e)


class StatusBewaker:
    """Houdt de rode streep op microfoon- en geluidtegels gelijk aan de echte
    status van deze computer, ook als je dempt via het toetsenbord, de
    taakbalk of een ander programma.

    Zuinig: zonder streamdeck of zonder zulke tegels slaapt hij helemaal.
    Anders wacht hij op meldingen van het systeem (StatusLuisteraar: Linux en
    macOS) en kijkt hij alleen bij een verandering; waar dat niet kan
    (Windows: uitlezen kost daar bijna niets) kijkt hij elke seconde."""

    POLL_INTERVAL = 1.0          # alleen zonder luisteraar
    VANGNET_INTERVAL = 60.0      # met luisteraar: af en toe toch even kijken
    LUISTERAAR_HERSTART = 30.0   # luisteraar gestopt? na zoveel seconden opnieuw

    def __init__(self, app):
        self.app = app
        self._nu = threading.Event()
        self._verzonden = {}
        self._luisteraar = None
        threading.Thread(target=self._lus, daemon=True).start()

    def nu(self):
        self._nu.set()

    def na_druk(self, _tegel=None):
        # De computer heeft even nodig om een mediatoets te verwerken.
        for vertraging in (0.25, 0.8):
            threading.Timer(vertraging, self.nu).start()

    def reset(self):
        """Na (opnieuw) verbinden, profiel wisselen of opslaan: alles opnieuw
        sturen (de streamdeck vergeet de status dan)."""
        self._verzonden = {}
        self.nu()

    def _nodig(self):
        """(link, tegels, {tegel: soort}) of None als er niets bij te houden is."""
        link = self.app.verbinding
        if link is None or link.weg or link.versie < 4:
            return None
        tegels = list(self.app.tegels)
        soorten = {i: STATUS_SOORT.get(a.strip().lower()) for i, (_, a) in enumerate(tegels)}
        soorten = {i: s for i, s in soorten.items() if s}
        return (link, tegels, soorten) if soorten else None

    def _stop_luisteraar(self):
        if self._luisteraar is not None:
            self._luisteraar.stop()
            self._luisteraar = None

    def stop(self):
        """Bij afsluiten: hulpproces van de statusluisteraar stoppen."""
        self._stop_luisteraar()

    def _lus(self):
        while True:
            werk = self._nodig()
            if werk is None:
                self._stop_luisteraar()
                self._nu.wait()              # slapen tot verbinden/opslaan ons wekt
                self._nu.clear()
                continue
            l = self._luisteraar
            if l is None or (not l.actief and time.monotonic() - l.gestart > self.LUISTERAAR_HERSTART):
                self._stop_luisteraar()
                self._luisteraar = acties.StatusLuisteraar(self.nu)
            if not self.app.upload_bezig:
                self._lees_en_stuur(*werk)
                self.app.licht_klaar("status")
            interval = self.VANGNET_INTERVAL if self._luisteraar.actief else self.POLL_INTERVAL
            self._nu.wait(interval)
            self._nu.clear()
            time.sleep(0.05)                 # meldingen die vlak na elkaar komen samen nemen

    def _lees_en_stuur(self, link, tegels, soorten):
        status = acties.lees_status(tuple(set(soorten.values())))
        verzonden = self._verzonden
        for i, soort in soorten.items():
            if status.get(soort) is None:
                continue
            waarde = bool(status[soort])
            sleutel = (id(link), i)
            if verzonden.get(sleutel) == (tegels[i][1], waarde):
                continue
            try:
                link.zet_staat(i, waarde)
                verzonden[sleutel] = (tegels[i][1], waarde)
            except Exception as e:
                log.debug("status naar tegel %s mislukt: %s", i, e)
                break


# ---------------------------------------------------------------------------
# Venster
# ---------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self, verborgen=False):
        # className = WM_CLASS: koppelt het venster aan het menu-item
        # (StartupWMClass), zodat de taakbalk het eigen pictogram toont.
        super().__init__(className="StreamDeck")
        self.title("StreamDeck")
        self.resizable(False, False)
        try:
            self._pictogram = tk.PhotoImage(file=systeem.pictogram("png"))
            self.iconphoto(True, self._pictogram)       # venster, taakbalk, macOS-Dock
        except tk.TclError:
            pass
        if os.name == "nt":
            try:
                self.iconbitmap(default=systeem.pictogram("ico"))
            except tk.TclError:
                pass

        self.computer_id, self.computer_naam = systeem.computer_identiteit()
        self.instellingen = systeem.laad_instellingen()
        self.instellingen.pop("github_token", None)     # bestond even (privé-repo)
        # Eigen tegels lokaal: elk deck dat aansluit krijgt deze set.
        self.opslag = tegelopslag.TegelOpslag(systeem.opslagmap()) if self.computer_id else None
        self.verbinding = None
        self._licht = None            # zet de backlight aan als alles geladen is
        self._updatevenster = None
        self.update_bezig = False
        self.eigen_profiel = 0        # profiel van deze computer op de streamdeck
        self.bewerkt_profiel = 0      # profiel dat nu getoond/bewerkt wordt
        self._profielen = []          # [(nummer, weergavenaam)]
        self.upload_bezig = False
        self.zichtbaar = not verborgen
        self._editor = None
        self.balk_actief = False                 # niveaubalk aan: tegels bovenaan op de streamdeck
        # Standaard tot de streamdeck via GEO zijn echte raster doorgeeft.
        self.geometrie = (480, 320, 112, 112)   # schermB, schermH, tegelB, tegelH
        self.kolommen, self.rijen, self.afstand = 4, 2, 6
        self.tegels = [("", "") for _ in range(self.aantal)]  # (label, actie)
        self.beelden_aan = [False] * self.aantal
        self.beeld_data = [None] * self.aantal   # BGR-pixels per tegel (voor het voorbeeld)
        self.kleuren = [None] * self.aantal      # eigen kleur per tegel (0xRRGGBB) of None
        self._fotos = []                         # Tk vergeet plaatjes zonder referentie
        # Strook (mic + speakers + wat er speelt) onder de tegels op de streamdeck;
        # per computer aan/uit, want het geluid is per computer.
        self._meter = None
        self._nuspeelt = None
        self._nuspeelt_tijdelijk = False      # alleen gestart voor de Spotify-modus
        self._spotify = False                 # Spotify-modus staat open op de streamdeck
        self._grootmaat = 160
        self._hoesmaat = 0

        # Andere threads mogen Tk niet aanraken: zij zetten functies in deze
        # wachtrij en de hoofdthread voert ze uit.
        self._ui = queue.Queue()

        self._pas_thema_toe()
        self._bouw_venster()
        self._toon_lokale_tegels()

        self.protocol("WM_DELETE_WINDOW", self.verberg)
        if sys.platform == "darwin":
            # Klik op het Dock-icoon toont het verborgen venster weer.
            self.createcommand("::tk::mac::ReopenApplication", self.toon)
        if verborgen:
            self.withdraw()

        self.uitvoerder = ActieUitvoerder(
            bij_klaar=lambda *a: self.op_ui(lambda: self._actie_klaar(*a)))
        self.bewaker = StatusBewaker(self)
        self.verbinder = AutoVerbinder(
            computer_id=self.computer_id, computer_naam=self.computer_naam,
            opslag=self.opslag,
            bij_druk=self.bewaker.na_druk,
            bij_event=lambda regel: self.op_ui(lambda: self._deck_event(regel)),
            bij_actie=self.uitvoerder.voeg_toe,
            bij_verbonden=lambda link: self.op_ui(lambda: self._verbonden(link)),
            bij_verbroken=lambda: self.op_ui(self._verbroken),
            bij_status=lambda t: self.op_ui(lambda: self._zet_verbindingsstatus(t, False)))
        # Wekker voor de UI-wachtrij: op macOS/Linux een pijp die Tk zelf in de
        # gaten houdt, zodat de hoofdthread alleen wakker wordt als er werk is.
        # Windows kent dat niet; daar kijken we op een rustig tempo.
        self._wek_pijp = None
        if os.name == "posix":
            try:
                r, w = os.pipe()
                os.set_blocking(r, False)
                os.set_blocking(w, False)
                self.tk.createfilehandler(r, tk.READABLE, lambda *_: self._verwerk_ui(herhaal=False))
                self._wek_pijp = (r, w)
            except Exception as e:
                log.info("geen UI-wekker (%s); val terug op kijken", e)
        self.after(100, self._verwerk_ui)

    # ------------------------------------------------------- thread-veilig --
    def op_ui(self, functie):
        self._ui.put(functie)
        if self._wek_pijp:
            try:
                os.write(self._wek_pijp[1], b"!")
            except OSError:
                pass                         # pijp vol: er staat al een wekker klaar

    def _ui_interval(self):
        if self._wek_pijp:
            return 2000                      # alleen vangnet; de pijp wekt ons
        return 100 if self.zichtbaar else 500

    def _verwerk_ui(self, herhaal=True):
        if self._wek_pijp:
            try:
                while os.read(self._wek_pijp[0], 512):
                    pass
            except OSError:
                pass
        try:
            while True:
                functie = self._ui.get_nowait()
                try:
                    functie()
                except Exception:
                    log.exception("fout in UI-taak")
        except queue.Empty:
            pass
        if herhaal:
            self.after(self._ui_interval(), self._verwerk_ui)

    # ------------------------------------------------------------------ UI --
    RAND = 14                 # rand van het "apparaat" rond het scherm in het voorbeeld
    KLEUR_TEKST = "#e6e8ec"
    KLEUR_ZACHT = "#9aa1ad"
    KLEUR_ACCENT = "#4c9aff"
    KLEUR_GOED = "#4ade80"
    KLEUR_LET = "#fbbf24"
    KLEUR_FOUT = "#f87171"

    def _pas_thema_toe(self):
        """Donker thema (sv-ttk: Windows 11-stijl), passend bij de streamdeck zelf."""
        stijl = ttk.Style(self)
        try:
            import sv_ttk
            sv_ttk.set_theme("dark", self)
        except Exception as e:                # zonder sv-ttk: gewone ttk, ook goed
            log.info("thema niet geladen: %s", e)
        self.KLEUR_ACHTERGROND = stijl.lookup("TFrame", "background") or "#1c1c1c"
        self.configure(bg=self.KLEUR_ACHTERGROND)
        import tkinter.font as tkfont
        namen = set(tkfont.names(self))
        self.LETTER_TITEL = ("SunValleySubtitleFont" if "SunValleySubtitleFont" in namen
                             else ("TkDefaultFont", 15, "bold"))
        self.LETTER_KLEIN = ("SunValleyCaptionFont" if "SunValleyCaptionFont" in namen
                             else ("TkDefaultFont", 9))
        # Letters voor het voorbeeld van het deck (breedtes worden gemeten).
        basis = tkfont.nametofont("TkDefaultFont", root=self)
        self._f_tegel = basis.copy()
        self._f_tegel.configure(size=-13)
        self._f_vol = basis.copy()
        self._f_vol.configure(size=-14, weight="bold")
        self._f_titel = basis.copy()
        self._f_titel.configure(size=-14)
        self._f_artiest = basis.copy()
        self._f_artiest.configure(size=-12)
        stijl.configure("Titel.TLabel", font=self.LETTER_TITEL)
        stijl.configure("Zacht.TLabel", foreground=self.KLEUR_ZACHT)
        stijl.configure("Klein.TLabel", foreground=self.KLEUR_ZACHT, font=self.LETTER_KLEIN)
        stijl.configure("Let.TLabel", foreground=self.KLEUR_LET)
        stijl.configure("Fout.TLabel", foreground=self.KLEUR_FOUT)
        stijl.configure("Verbonden.TLabel", foreground=self.KLEUR_GOED)
        stijl.configure("Wachten.TLabel", foreground=self.KLEUR_LET)
        systeem.donkere_titelbalk(self)

    def _stijl(self, naam, anders):
        """Stijl `naam` als het thema hem kent (bijv. Switch.TCheckbutton), anders `anders`."""
        try:
            ttk.Style(self).layout(naam)
            return naam
        except tk.TclError:
            return anders

    def _nieuw_venster(self, titel, ouder=None):
        """Dialoogvenster in de stijl van de app; geeft (venster, binnenkant)."""
        d = tk.Toplevel(ouder or self)
        d.title(titel)
        d.transient(ouder or self)
        d.resizable(False, False)
        d.configure(bg=self.KLEUR_ACHTERGROND)
        f = ttk.Frame(d, padding=(18, 16))
        f.pack(fill=tk.BOTH, expand=True)
        systeem.donkere_titelbalk(d)
        return d, f

    def _bouw_venster(self):
        sb, sh = self.geometrie[0], self.geometrie[1]
        breedte = sb + 2 * self.RAND
        hoofd = ttk.Frame(self, padding=(20, 16, 20, 14))
        hoofd.pack(fill=tk.BOTH, expand=True)
        self._hoofd = hoofd

        # Kop: pictogram, naam en de verbinding
        kop = ttk.Frame(hoofd)
        kop.pack(fill=tk.X)
        try:
            self._kop_icoon = tk.PhotoImage(file=systeem.pictogram("png")).subsample(8, 8)
            ttk.Label(kop, image=self._kop_icoon).pack(side=tk.LEFT, padx=(0, 10))
        except tk.TclError:
            pass
        ttk.Label(kop, text="StreamDeck", style="Titel.TLabel").pack(side=tk.LEFT)
        self.verbindingslabel = ttk.Label(kop, text="○  Not connected",
                                          style="Wachten.TLabel", foreground=self.KLEUR_LET)
        self.verbindingslabel.pack(side=tk.RIGHT)

        # Welke set tegels
        rij = ttk.Frame(hoofd)
        rij.pack(fill=tk.X, pady=(16, 8))
        self._profielrij = rij
        ttk.Label(rij, text="Tiles of", style="Zacht.TLabel", foreground=self.KLEUR_ZACHT).pack(side=tk.LEFT, padx=(0, 10))
        self.profiel_var = tk.StringVar()
        # Smal beginnen en meegroeien: het voorbeeld bepaalt de vensterbreedte.
        self.profiel_keuze = ttk.Combobox(rij, textvariable=self.profiel_var, state="disabled",
                                          width=10)
        self.profiel_keuze.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.profiel_keuze.bind("<<ComboboxSelected>>", lambda e: self._kies_profiel())
        self.profiel_weg_knop = ttk.Button(rij, text="Verwijderen", state=tk.DISABLED,
                                           command=self._verwijder_profiel)
        # alleen in beeld als de getoonde set van een andere computer is (zie
        # _werk_profieluitleg_bij)
        self.profiel_uitleg = ttk.Label(hoofd, text="", style="Let.TLabel", foreground=self.KLEUR_LET, wraplength=breedte,
                                        justify=tk.LEFT)

        # Het deck zelf, zoals het eruitziet
        self.canvas = tk.Canvas(hoofd, width=breedte, height=sh + 2 * self.RAND,
                                bg=self.KLEUR_ACHTERGROND, highlightthickness=0)
        self.canvas.pack(pady=(4, 0))
        self.HINT = "Click a tile to set it up."
        self.hint = ttk.Label(hoofd, text=self.HINT, style="Klein.TLabel", foreground=self.KLEUR_ZACHT)
        self.hint.pack(pady=(8, 14))

        # Instellingen
        kaart = ttk.Frame(hoofd, style=self._stijl("Card.TFrame", "TFrame"), padding=(16, 10))
        kaart.pack(fill=tk.X)
        kaart.columnconfigure(0, weight=1)
        schakelaar = self._stijl("Switch.TCheckbutton", "TCheckbutton")
        self.autostart_var = tk.BooleanVar(value=self._autostart_nu())
        ttk.Checkbutton(kaart, text="Start at login", variable=self.autostart_var,
                        command=self._wissel_autostart, style=schakelaar).grid(
            row=0, column=0, sticky=tk.W, pady=5)
        self.niveau_var = tk.BooleanVar(value=bool(self.instellingen.get("niveaubalk")))
        kan, _ = niveau.ondersteund()
        ttk.Checkbutton(kaart, text="Strip below the tiles",
                        variable=self.niveau_var, command=self._wissel_niveaubalk,
                        style=schakelaar, state=tk.NORMAL if kan else tk.DISABLED).grid(
            row=1, column=0, sticky=tk.W, pady=5)
        ttk.Button(kaart, text="Settings…", command=self._niveaubalk_instellen,
                   state=tk.NORMAL if kan else tk.DISABLED).grid(row=1, column=1, sticky=tk.E)

        # Knoppen
        voet = ttk.Frame(hoofd)
        voet.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(voet, text="Calibrate", command=self.kalibreer).pack(side=tk.LEFT)
        ttk.Button(voet, text="Updates", command=self.updates).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(voet, text="Quit", command=self.afsluiten).pack(side=tk.RIGHT)
        self.statusLabel = ttk.Label(hoofd, text="", style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=breedte,
                                     justify=tk.LEFT)
        self.statusLabel.pack(fill=tk.X, pady=(12, 0))
        self.teken_tegels()

    def _status(self, tekst, fout=False):
        self.statusLabel.config(text=tekst, style="Fout.TLabel" if fout else "Klein.TLabel",
                                foreground=self.KLEUR_FOUT if fout else self.KLEUR_ZACHT)

    def _zet_verbindingsstatus(self, tekst, verbonden):
        """Header: just connected or not. Details (waiting, errors) go to the status line."""
        self.verbindingslabel.config(text="●  Connected" if verbonden else "○  Not connected",
                                     foreground=self.KLEUR_GOED if verbonden else self.KLEUR_LET)
        if not verbonden and tekst:
            self._status(tekst, fout="could not" in tekst)

    # ------------------------------------------------------ tonen/verbergen --
    def toon(self):
        self.zichtbaar = True
        self.deiconify()
        self.lift()
        try:
            self.attributes("-topmost", True)
            self.after(300, lambda: self.attributes("-topmost", False))
            self.focus_force()
        except tk.TclError:
            pass

    def verberg(self):
        if not self.instellingen.get("verberg_uitleg_gezien"):
            if sys.platform == "darwin":
                weer = "click the app icon in the Dock"
            elif os.name == "nt":
                weer = "start 'StreamDeck' again from the Start menu"
            else:
                weer = "start 'StreamDeck' again from the app menu"
            messagebox.showinfo(
                "StreamDeck keeps running",
                "The app keeps running in the background so microphone and app tiles "
                f"keep working.\n\nTo get the window back: {weer}.\n"
                "To stop it completely: click 'Quit'.", parent=self)
            self.instellingen["verberg_uitleg_gezien"] = True
            self._bewaar_instellingen()
        if self._editor is not None and self._editor.winfo_exists():
            self._editor.destroy()
        self._terug_naar_eigen_profiel()
        self.zichtbaar = False
        self.withdraw()

    def afsluiten(self):
        self._terug_naar_eigen_profiel()
        self._stop_niveaubalk()
        self.bewaker.stop()
        self.verbinder.stop()
        self.destroy()

    # ----------------------------------------------------------- niveaubalk --
    def _wissel_niveaubalk(self):
        self.instellingen["niveaubalk"] = bool(self.niveau_var.get())
        self._bewaar_instellingen()
        self._pas_niveaubalk_toe(melden=True)

    def _niveau_banden(self):
        """[(apparaat_id, "mic") of None, (apparaat_id, "spk") of None] uit de
        instellingen. Standaard de standaardmicrofoon en -speakers. Een apparaat
        dat er niet (meer) is, wordt het standaardapparaat."""
        # Oude instellingen (twee vrije balken) omzetten: eerste mic, eerste speaker.
        if "strook_mic" not in self.instellingen and "niveau_boven" in self.instellingen:
            oud = [self.instellingen.get("niveau_boven"), self.instellingen.get("niveau_onder")]
            for soort, sleutel in (("mic", "strook_mic"), ("spk", "strook_spk")):
                self.instellingen[sleutel] = next(
                    ({"id": k["id"]} for k in oud if k and k.get("soort") == soort), None)
        bekend = {a_id for a_id, _, _ in niveau.lijst_apparaten()}
        banden = []
        for sleutel, soort, standaard in (("strook_mic", "mic", niveau.STANDAARD_MIC),
                                          ("strook_spk", "spk", niveau.STANDAARD_SPK)):
            keuze = self.instellingen.get(sleutel, {"id": standaard})
            if not keuze:
                banden.append(None)
                continue
            a_id = keuze.get("id") if keuze.get("id") in bekend else standaard
            banden.append((a_id, soort))
        if acties.os_naam() == "mac" and not niveau.coreaudio_beschikbaar():
            banden[0] = None                 # zonder CoreAudio geen mic-activiteit op macOS
        if not any(banden):
            banden = [(niveau.STANDAARD_MIC, "mic"), (niveau.STANDAARD_SPK, "spk")]
        return banden

    def _stop_niveaubalk(self):
        for naam in ("_meter", "_nuspeelt"):
            ding = getattr(self, naam, None)
            if ding is not None:
                ding.stop()
                setattr(self, naam, None)
        self._spotify = False
        self._nuspeelt_tijdelijk = False

    def _maak_nuspeelt(self, link):
        ns = nuspeelt.NuSpeelt(
            bij_nummer=lambda info, link=link: self._stuur_nummer(link, info),
            bij_positie=lambda *stand, link=link: self._stuur_positie(link, *stand))
        ns.start()
        return ns

    # ------------------------------------------------------------ Spotify --
    def _deck_event(self, regel):
        """Melding van de streamdeck (UI-thread): Spotify-modus aan/uit of
        verspringen op de tijdlijn. Alleen in de Spotify-modus wordt er extra
        werk gedaan (positie bijhouden, grote hoes); daarbuiten niets."""
        link = self.verbinding
        if link is None:
            return
        if regel.startswith("MODUS:1"):
            delen = regel.split(":")
            self._grootmaat = int(delen[2]) if len(delen) > 2 and delen[2].isdigit() else 160
            self._spotify = True
            if self._nuspeelt is None:
                # 'Wat er nu speelt' staat uit: alleen zolang de Spotify-modus open is.
                self._nuspeelt = self._maak_nuspeelt(link)
                self._nuspeelt_tijdelijk = True
            self._nuspeelt.zet_spotify(True)
            log.info("Spotify-modus aan")
        elif regel.startswith("MODUS:0"):
            self._spotify = False
            if self._nuspeelt is not None:
                if self._nuspeelt_tijdelijk:
                    self._nuspeelt.stop()
                    self._nuspeelt = None
                    self._nuspeelt_tijdelijk = False
                    threading.Thread(target=lambda: (link.stuur_titel("", ""), link.hoes_weg()),
                                     daemon=True).start()
                else:
                    self._nuspeelt.zet_spotify(False)   # normale strook: opnieuw sturen
            log.info("Spotify-modus uit")
        elif regel.startswith("SPRING:") and self._nuspeelt is not None:
            try:
                ms = int(regel.split(":")[1])
            except (IndexError, ValueError):
                return
            ns = self._nuspeelt
            threading.Thread(target=lambda: ns.spring(ms), daemon=True).start()

    def _stuur_positie(self, link, pos_ms, duur_ms, speelt, live=False):
        if self._spotify and not link.weg and link is self.verbinding:
            link.stuur_pos(pos_ms, duur_ms, speelt, live)

    def _pas_niveaubalk_toe(self, melden=False, opnieuw=False):
        """Strook (pictogrammen, volume, titel, hoes) laten kloppen met het
        vinkje, de keuzes en de verbinding. opnieuw=True: keuzes gewijzigd."""
        gewenst = bool(self.niveau_var.get())
        link = self.verbinding
        verbonden = link is not None and not link.weg
        if opnieuw and self._meter is not None:
            self._stop_niveaubalk()
        if gewenst and verbonden and self._meter is None:
            kan, reden = niveau.ondersteund()
            if not kan:
                self._status(f"Strip: {reden}", fout=True)
                return
            if link.versie < 7:
                self._status("Strip: the firmware on the streamdeck is too old.", fout=True)
                return
            banden = self._niveau_banden()
            soorten = ("M" if banden[0] else "-") + ("S" if banden[1] else "-")
            try:
                hoesmaat = link.zet_balk(True, soorten)
            except Exception as e:
                self._fout("Strip", e)
                return
            if hoesmaat is None:
                self._status("Strip: there is no room on the screen (the tiles fill it).",
                             fout=True)
                return
            self._hoesmaat = hoesmaat
            self._meter = niveau.NiveauMeter(banden, bij_activiteit=link.stuur_activiteit,
                                             bij_volume=link.stuur_volume)
            self._meter.start()
            if self.instellingen.get("albumhoes", True):
                self._nuspeelt = self._maak_nuspeelt(link)
            self.balk_actief = True
            self.teken_tegels()
            if melden:
                self._status("Strip on: microphone and speakers turn red when active, with "
                             "the volume and what is playing next to them.")
        elif (not gewenst or not verbonden) and self._meter is not None:
            self._stop_niveaubalk()
            if verbonden and not gewenst:
                try:
                    link.zet_balk(False)
                except Exception as e:
                    log.debug("strook uitzetten mislukt: %s", e)
            if melden:
                self._status("Strip off.")
        if not (gewenst and verbonden) and self.balk_actief:
            self.balk_actief = False
            self.teken_tegels()

    @staticmethod
    def _vierkant(beeld, maat):
        from PIL import Image
        beeld = beeld.convert("RGB")
        kant = min(beeld.size)                        # vierkant uitsnijden (midden)
        links, boven = (beeld.width - kant) // 2, (beeld.height - kant) // 2
        beeld = beeld.crop((links, boven, links + kant, boven + kant))
        return beeld.resize((maat, maat), getattr(Image, "Resampling", Image).LANCZOS)

    def _stuur_nummer(self, link, info):
        """Vanuit de 'nu speelt'-thread: titel, artiest en hoes versturen.
        Spotify-modus: ook kleur, positie en de grote hoes (en geen kleine)."""
        if link.weg or link is not self.verbinding:
            return
        try:
            if self._spotify:
                if info is None:
                    link.stuur_titel("", "")
                    link.stuur_pos(0, 0, False)
                    return
                link.stuur_titel(info["titel"], info["artiest"])
                beeld = info.get("beeld") if heeft_pillow() else None
                link.stuur_kleur(*(kleur_uit_hoes(beeld) if beeld is not None else (40, 40, 48)))
                if info.get("stand"):
                    link.stuur_pos(*info["stand"])
                if not self._spotify:
                    return
                if beeld is not None:
                    link.upload_groot(beeld_naar_bgr(self._vierkant(beeld, self._grootmaat)))
                else:
                    link.groot_weg()        # de oude hoes blijft anders staan
                return
            if info is None:
                link.stuur_titel("", "")
                link.hoes_weg()
                return
            link.stuur_titel(info["titel"], info["artiest"])
            beeld = info.get("beeld")
            if beeld is None or not self._hoesmaat or not heeft_pillow():
                link.hoes_weg()
                return
            link.upload_hoes(beeld_naar_bgr(self._vierkant(beeld, self._hoesmaat)))
        except Exception as e:
            log.info("nummer versturen mislukt: %s", e)
        finally:
            self.licht_klaar("nummer")

    def _niveaubalk_instellen(self):
        """Kies welke microfoon en welke speakers de strook volgt (of niets)."""
        apparaten = niveau.lijst_apparaten()
        mac = acties.os_naam() == "mac"
        d, f = self._nieuw_venster("Strip settings")
        keuzes = []
        for rij, (sleutel, soort, label, standaard) in enumerate((
                ("strook_mic", "mic", "Microphone", niveau.STANDAARD_MIC),
                ("strook_spk", "spk", "Speakers", niveau.STANDAARD_SPK))):
            opties = [(a_id, naam) for a_id, naam, s in apparaten if s == soort]
            if mac:
                opties = [o for o in opties if o[0] == standaard]
            teksten = ["None"] + [naam for _, naam in opties]
            huidig = self.instellingen.get(sleutel, {"id": standaard})
            index = 0
            if huidig:
                index = next((k + 1 for k, (a_id, _) in enumerate(opties)
                              if a_id == huidig.get("id")), 1)
            var = tk.StringVar(value=teksten[index])
            ttk.Label(f, text=label).grid(row=rij, column=0, sticky=tk.W, pady=4)
            ttk.Combobox(f, textvariable=var, values=teksten, state="readonly", width=42).grid(
                row=rij, column=1, sticky=tk.EW, padx=(6, 0), pady=4)
            keuzes.append((sleutel, var, teksten, opties))
        hoes_var = tk.BooleanVar(value=self.instellingen.get("albumhoes", True))
        ttk.Checkbutton(f, text="Show what is playing (title, artist and album art)",
                        variable=hoes_var).grid(row=2, column=0, columnspan=2, sticky=tk.W,
                                                pady=(8, 0))
        if mac:
            uitleg = ("On macOS the icons turn red while the device is in use. Title and "
                      "album art work with Spotify.")
        else:
            uitleg = ("Choose at least one. An icon turns red when there is sound (talking, "
                      "music). 'Default' follows your system setting.")
        ttk.Label(f, text=uitleg, style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=420, justify=tk.LEFT).grid(
            row=3, column=0, columnspan=2, sticky=tk.W, pady=(10, 12))

        def opslaan():
            gekozen = []
            for sleutel, var, teksten, opties in keuzes:
                k = teksten.index(var.get())
                gekozen.append((sleutel, None if k == 0 else {"id": opties[k - 1][0]}))
            if not any(w for _, w in gekozen):
                messagebox.showerror("Strip", "Choose a microphone or speakers.", parent=d)
                return
            for sleutel, waarde in gekozen:
                self.instellingen[sleutel] = waarde
            self.instellingen["albumhoes"] = bool(hoes_var.get())
            self._bewaar_instellingen()
            d.destroy()
            self._pas_niveaubalk_toe(opnieuw=True)
            self._status("Strip settings saved.")

        knoppen = ttk.Frame(f)
        knoppen.grid(row=4, column=0, columnspan=2, sticky=tk.E)
        ttk.Button(knoppen, text="Cancel", command=d.destroy).pack(side=tk.RIGHT)
        ttk.Button(knoppen, text="Save", command=opslaan,
                   style=self._stijl("Accent.TButton", "TButton")).pack(side=tk.RIGHT, padx=(0, 8))

    # ------------------------------------------------------------ autostart --
    def _bewaar_instellingen(self):
        try:
            systeem.bewaar_instellingen(self.instellingen)
        except OSError as e:
            log.warning("instellingen opslaan mislukt: %s", e)

    @staticmethod
    def _autostart_nu():
        try:
            return systeem.autostart_aan()
        except Exception:
            return False

    def _wissel_autostart(self):
        aan = self.autostart_var.get()
        try:
            systeem.zet_autostart(aan, SCRIPT)
        except Exception as e:
            self.autostart_var.set(not aan)
            messagebox.showerror("Start at login", f"Could not change this: {e}", parent=self)
            return
        self._status("Starts at login from now on." if aan else "No longer starts at login.")

    def eerste_start(self):
        """Eerste keer op deze computer: starten bij inloggen aanzetten en een
        menu-item maken. Daarna alleen het pad bijwerken als de map verplaatst is."""
        if not self.instellingen.get("eerste_start_gedaan"):
            try:
                systeem.zet_autostart(True, SCRIPT)
                self.autostart_var.set(True)
            except Exception as e:
                log.warning("autostart aanzetten mislukt: %s", e)
            self.instellingen["eerste_start_gedaan"] = True
            self._bewaar_instellingen()
            self._status("The app now starts automatically at login (you can turn this "
                         "off below).")
        elif self._autostart_nu():
            try:
                systeem.zet_autostart(True, SCRIPT)
            except Exception as e:
                log.warning("autostart bijwerken mislukt: %s", e)
        # Menu-item/Startmenu/Programma's: (opnieuw) maken als het er nog niet
        # is of naar een oude plek/versie wijst.
        sleutel = systeem.snelkoppeling_sleutel(SCRIPT)
        if self.instellingen.get("snelkoppeling") != sleutel:
            try:
                systeem.maak_snelkoppeling(SCRIPT)
                self.instellingen["snelkoppeling"] = sleutel
                self._bewaar_instellingen()
            except Exception as e:
                log.warning("snelkoppeling maken mislukt: %s", e)

    # ---------------------------------------------------------- verbinding --
    def licht_klaar(self, wat):
        """Vanuit elke thread: dit deel staat op de streamdeck."""
        licht = self._licht
        if licht is not None:
            licht.gedaan(wat)

    def _verbonden(self, link):
        self.verbinding = link
        self._licht = LichtAan(link) if link.versie >= FIRMWARE_LICHT else None
        self.eigen_profiel = self.bewerkt_profiel = getattr(link, "profiel", 0)
        self._zet_verbindingsstatus("Connected", True)
        self._pas_niveaubalk_toe()
        self._ververs_profielen()
        self.HERLAAD_DATA()
        if self._licht is not None:
            if self.bewaker._nodig() is not None:
                self._licht.nodig("status")          # rode strepen eerst goed
            if self._nuspeelt is not None:
                self._licht.nodig("nummer")          # titel en hoes eerst erop
            self._licht.gedaan("ui")
        status = getattr(link, "profiel_status", "")
        if status == "NIEUW":
            self._status(f"This computer ({self.computer_naam}) now has its own set of tiles, "
                         "copied from Default.")
        elif status == "VOL":
            self._status("There are already 5 computers with their own tiles, so this computer "
                         "uses Default. Remove an old computer under 'Tiles of'.", fout=True)
        melding = getattr(link, "sync_melding", None)
        if melding:
            self._status(melding)
        if link.versie < 2:
            self._status("The firmware on the streamdeck is old: volume, media, microphone and "
                         "app tiles only work after updating it.",
                         fout=True)

    def _verbroken(self):
        self.verbinding = None
        self.bewaker.nu()                    # stopt de statusluisteraar
        self._pas_niveaubalk_toe()           # meten stoppen (de streamdeck wist de balken zelf)
        self._profielen = []
        self.profiel_keuze.config(values=[], state="disabled")
        self.profiel_var.set("")
        self.profiel_weg_knop.config(state=tk.DISABLED)
        self.profiel_uitleg.config(text="")
        self._zet_verbindingsstatus("Waiting for the streamdeck…", False)
        self._toon_lokale_tegels()

    def _fout(self, titel, e, ouder=None):
        """Weggevallen verbinding: alleen melden, de app verbindt vanzelf opnieuw.
        Andere fouten: melding (als het venster zichtbaar is)."""
        if isinstance(e, VerbindingWeg) or (self.verbinding and self.verbinding.weg):
            self._status("The connection to the streamdeck was lost; the app reconnects "
                         "as soon as it is back.", fout=True)
            return
        log.warning("%s: %s", titel, e)
        self._status(f"{titel}: {e}", fout=True)
        if self.zichtbaar:
            messagebox.showerror(titel, str(e), parent=ouder or self)

    # ------------------------------------------------------------ profielen --
    def _profielnaam(self, nummer, naam):
        if nummer == self.eigen_profiel and nummer != 0:
            return f"This computer ({naam})"
        if nummer == 0:
            if self.eigen_profiel == 0:
                return "Default (this computer and computers without the app)"
            return "Default (computers without the app)"
        return f"{naam} (other computer)"

    def _ververs_profielen(self):
        if not self.verbinding or self.verbinding.versie < 3:
            self.profiel_keuze.config(values=[], state="disabled")
            self.profiel_var.set("Default" if self.verbinding else "")
            return
        try:
            lijst = self.verbinding.profielen()
        except Exception as e:
            self._fout("Could not load the computers", e)
            return
        # Eigen computer bovenaan, dan Standaard, dan de andere computers.
        lijst.sort(key=lambda p: (p[0] != self.eigen_profiel, p[0] != 0, p[0]))
        self._profielen = [(n, self._profielnaam(n, naam)) for n, naam, _ in lijst]
        for n, _, actief in lijst:
            if actief:
                self.bewerkt_profiel = n
        self.profiel_keuze.config(values=[w for _, w in self._profielen], state="readonly")
        self.profiel_var.set(next((w for n, w in self._profielen if n == self.bewerkt_profiel), ""))
        self._werk_profieluitleg_bij()

    def _werk_profieluitleg_bij(self):
        anders = self.bewerkt_profiel != self.eigen_profiel
        kan_weg = self.bewerkt_profiel not in (0, self.eigen_profiel)
        self.profiel_weg_knop.config(state=tk.NORMAL if kan_weg else tk.DISABLED)
        if kan_weg:
            self.profiel_weg_knop.pack(side=tk.LEFT, padx=(8, 0))
        else:
            self.profiel_weg_knop.pack_forget()
        if anders:
            naam = next((w for n, w in self._profielen if n == self.bewerkt_profiel), "")
            self.profiel_uitleg.config(
                text=f"You are editing: {naam}. The streamdeck shows these tiles while this "
                     "window is open. If that computer has the app itself, it puts its own "
                     "tiles back when it connects.")
            self.profiel_uitleg.pack(after=self._profielrij, fill=tk.X, pady=(0, 8))
        else:
            self.profiel_uitleg.config(text="")
            self.profiel_uitleg.pack_forget()

    def _kies_profiel(self):
        nummer = next((n for n, w in self._profielen if w == self.profiel_var.get()), None)
        if nummer is None or not self.verbinding or nummer == self.bewerkt_profiel:
            return
        if self.upload_bezig:
            messagebox.showinfo("Please wait", "An upload is still running.", parent=self)
            self.profiel_var.set(next(w for n, w in self._profielen if n == self.bewerkt_profiel))
            return
        try:
            self.verbinding.kies_profiel(nummer)
        except Exception as e:
            self._fout("Could not switch", e)
            return
        self.bewerkt_profiel = nummer
        if self._editor is not None and self._editor.winfo_exists():
            self._editor.destroy()
        self._werk_profieluitleg_bij()
        self.HERLAAD_DATA()

    def _terug_naar_eigen_profiel(self):
        if self.verbinding and self.bewerkt_profiel != self.eigen_profiel and not self.upload_bezig:
            try:
                self.verbinding.kies_profiel(self.eigen_profiel)
                self.bewerkt_profiel = self.eigen_profiel
                self._ververs_profielen()
                self.HERLAAD_DATA()
            except Exception as e:
                log.warning("terug naar eigen profiel mislukt: %s", e)

    def _verwijder_profiel(self):
        nummer = self.bewerkt_profiel
        if not self.verbinding or nummer in (0, self.eigen_profiel):
            return
        naam = next((w for n, w in self._profielen if n == nummer), "this computer")
        if not messagebox.askyesno(
                "Remove computer",
                f"Remove the tiles and images of {naam} from the streamdeck?\n\n"
                "If that computer starts the app again later, it gets a fresh copy of "
                "Default.", parent=self):
            return
        try:
            self.verbinding.verwijder_profiel(nummer)
            self.verbinding.kies_profiel(self.eigen_profiel)
        except Exception as e:
            self._fout("Could not remove", e)
            return
        self.bewerkt_profiel = self.eigen_profiel
        self._ververs_profielen()
        self.HERLAAD_DATA()
        self._status(f"{naam} removed.")

    def _bewaar_lokaal(self, wijziging):
        """Een wijziging aan de eigen tegels ook in de lokale kopie zetten
        (niet bij Standaard of de tegels van een andere computer)."""
        if (self.opslag is None or not self.verbinding or self.eigen_profiel == 0
                or self.bewerkt_profiel != self.eigen_profiel):
            return
        try:
            if self.opslag.bestaat:
                wijziging(self.opslag)
            else:
                # Eerste wijziging: de hele set van dit deck bewaren (de
                # wijziging staat er al op).
                self.opslag.neem_over(self.verbinding, self.aantal)
        except Exception as e:
            log.warning("lokaal bewaren mislukt: %s", e)
            self._status(f"Saved on the streamdeck, but not on this computer: {e}", fout=True)

    def HERLAAD_DATA(self):
        if not self.verbinding or self.upload_bezig:
            return
        try:
            sb, sh, tb, th, kol, rij, afstand = self.verbinding.geometrie()
            self.geometrie = (sb, sh, tb, th)
            self.kolommen, self.rijen, self.afstand = kol, rij, afstand
            self.tegels = [("", "") for _ in range(self.aantal)]
            self.beelden_aan = [False] * self.aantal
            self.beeld_data = [None] * self.aantal
            self.kleuren = [None] * self.aantal
            if self.verbinding.versie >= tegelopslag.FIRMWARE_KLEUR:
                for k, kleur in self.verbinding.tegelkleuren().items():
                    if k < self.aantal:
                        self.kleuren[k] = kleur
            self.canvas.config(width=sb + 2 * self.RAND, height=sh + 2 * self.RAND)
            tegels = self.verbinding.lijst()
            for i in range(self.aantal):
                if i in tegels:
                    self.tegels[i] = tegels[i]
                self.beelden_aan[i] = self.verbinding.beeld_bestaat(i)
            self._laad_voorbeeldplaatjes(tb)
            self.teken_tegels()
            self.bewaker.reset()
        except Exception as e:
            self._fout("Could not load the tiles", e)

    def _toon_lokale_tegels(self):
        """Without a streamdeck: show this computer's own tiles from the local copy."""
        if self.opslag is None or not self.opslag.bestaat:
            return
        tb = self.geometrie[2]
        for i in range(self.aantal):
            self.tegels[i] = self.opslag.tegel(i)
            self.beelden_aan[i] = i in self.opslag.beelden
            self.beeld_data[i] = self.opslag.beeld(i, tb) if self.beelden_aan[i] else None
            self.kleuren[i] = self.opslag.kleur(i)
        self.teken_tegels()

    def _laad_voorbeeldplaatjes(self, maat):
        """Plaatjes voor het voorbeeld: van de eigen tegels uit de lokale kopie
        (geen verkeer), van andere sets van de streamdeck zelf (firmware 9+)."""
        eigen = (self.opslag is not None and self.opslag.bestaat and self.eigen_profiel != 0
                 and self.bewerkt_profiel == self.eigen_profiel)
        for i in range(self.aantal):
            if not self.beelden_aan[i]:
                continue
            try:
                if eigen:
                    self.beeld_data[i] = self.opslag.beeld(i, maat)
                elif self.verbinding.versie >= tegelopslag.FIRMWARE_TERUGLEZEN:
                    self.beeld_data[i] = self.verbinding.lees_beeld(i)
            except Exception as e:
                log.debug("voorbeeldplaatje %s: %s", i, e)

    def _actie_klaar(self, tegel, actie, tekst, fout):
        self.bewaker.nu()                    # bijv. microfoon net gedempt: streep meteen goed
        if fout is None:
            self._status(f"Tile {tegel + 1}: {tekst}")
            return
        self._status(f"Tile {tegel + 1}: {fout}", fout=True)
        systeem.toon_melding("StreamDeck", f"Tile {tegel + 1}: {fout}")

    # ------------------------------------------------------------- updates --
    def updates(self):
        """Venster om de app en de firmware van de streamdeck bij te werken
        vanuit de releases op GitHub."""
        if self._updatevenster is not None and self._updatevenster.winfo_exists():
            self._updatevenster.lift()
            return
        d, f = self._nieuw_venster("Updates")
        self._updatevenster = d
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Updates", style="Titel.TLabel").grid(row=0, column=0, columnspan=2,
                                                              sticky=tk.W, pady=(0, 10))
        for rij, tekst in ((1, "App on this computer"), (2, "Streamdeck firmware"),
                           (3, "Latest version")):
            ttk.Label(f, text=tekst, style="Zacht.TLabel", foreground=self.KLEUR_ZACHT).grid(row=rij, column=0, sticky=tk.W,
                                                                pady=2, padx=(0, 16))
        ttk.Label(f, text=f"version {versie.APP_VERSIE}").grid(row=1, column=1, sticky=tk.W)
        fw_label = ttk.Label(f)
        fw_label.grid(row=2, column=1, sticky=tk.W)
        nieuw_label = ttk.Label(f, text="checking…")
        nieuw_label.grid(row=3, column=1, sticky=tk.W)

        app_var = tk.BooleanVar(value=False)
        fw_var = tk.BooleanVar(value=False)
        app_vink = ttk.Checkbutton(f, text="Update the app", variable=app_var, state=tk.DISABLED)
        app_vink.grid(row=4, column=0, columnspan=2, sticky=tk.W, pady=(14, 0))
        fw_vink = ttk.Checkbutton(f, text="Update the streamdeck firmware",
                                  variable=fw_var, state=tk.DISABLED)
        fw_vink.grid(row=5, column=0, columnspan=2, sticky=tk.W, pady=(4, 0))

        voortgang = ttk.Label(f, text="", style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=380, justify=tk.LEFT)
        voortgang.grid(row=6, column=0, columnspan=2, sticky=tk.W, pady=(12, 0))
        knoppen = ttk.Frame(f)
        knoppen.grid(row=7, column=0, columnspan=2, sticky=tk.EW, pady=(16, 0))
        zoek_knop = ttk.Button(knoppen, text="Check again")
        zoek_knop.pack(side=tk.LEFT)
        ttk.Button(knoppen, text="Close", command=d.destroy).pack(side=tk.RIGHT)
        werk_knop = ttk.Button(knoppen, text="Update", state=tk.DISABLED,
                               style=self._stijl("Accent.TButton", "TButton"))
        werk_knop.pack(side=tk.RIGHT, padx=(0, 8))
        gevonden = {}

        def werk_knop_bij(*_):
            aan = gevonden and (app_var.get() or fw_var.get()) and not self.update_bezig
            werk_knop.config(state=tk.NORMAL if aan else tk.DISABLED)
        app_var.trace_add("write", werk_knop_bij)
        fw_var.trace_add("write", werk_knop_bij)

        def zet(label, tekst, fout=False):
            if d.winfo_exists():
                kleur = (self.KLEUR_FOUT if fout else
                         self.KLEUR_ZACHT if label is voortgang else self.KLEUR_TEKST)
                label.config(text=tekst, foreground=kleur)

        def ververs_firmware():
            link = self.verbinding
            zet(fw_label, f"version {link.versie}" if link else "not connected")

        def token():
            return None                       # openbare repo: geen aanmelding nodig

        def toon(rel):
            gevonden.clear()
            gevonden.update(rel)
            ververs_firmware()
            zet(nieuw_label, f"{rel['tag']}: app {rel['app']}, firmware {rel['firmware']}")
            link = self.verbinding
            heeft_app = bijwerken.app_asset_naam() in rel["assets"]
            if not bijwerken.kan_app_bijwerken():
                app_vink.config(text="Update the app (only the installed app; from source: "
                                     "git pull)", state=tk.DISABLED)
                app_var.set(False)
            elif not heeft_app:
                app_vink.config(text="Update the app (not in this release for this system)",
                                state=tk.DISABLED)
                app_var.set(False)
            else:
                nieuwer = rel["app"] > versie.APP_VERSIE
                app_vink.config(text="Update the app" + ("" if nieuwer else " (reinstall)"),
                                state=tk.NORMAL)
                app_var.set(nieuwer)
            if link is None or bijwerken.ASSET_FIRMWARE not in rel["assets"]:
                fw_vink.config(text="Update the firmware (connect the streamdeck)",
                               state=tk.DISABLED)
                fw_var.set(False)
            else:
                nieuwer = rel["firmware"] > link.versie
                fw_vink.config(text="Update the streamdeck firmware"
                                    + ("" if nieuwer else " (flash again)"), state=tk.NORMAL)
                fw_var.set(nieuwer)
            werk_knop_bij()
            if app_var.get() or fw_var.get():
                zet(voortgang, "A new version is available. Click Update.")
            else:
                zet(voortgang, "Everything is up to date.")

        def zoek():
            zoek_knop.config(state=tk.DISABLED)
            zet(voortgang, "Checking GitHub…")
            t = token()

            def draai():
                try:
                    rel = bijwerken.zoek_release(t)
                except Exception as e:
                    log.info("updates zoeken: %s", e)
                    self.op_ui(lambda e=e: (zet(voortgang, str(e), fout=True),
                                            d.winfo_exists() and zoek_knop.config(state=tk.NORMAL)))
                    return
                self.op_ui(lambda: (toon(rel), d.winfo_exists() and zoek_knop.config(
                    state=tk.NORMAL)))
            threading.Thread(target=draai, daemon=True).start()

        def bijwerk():
            if not gevonden or not (app_var.get() or fw_var.get()):
                return
            if fw_var.get() and (self.verbinding is None or self.upload_bezig):
                messagebox.showinfo("Update", "The streamdeck is not connected, or an upload "
                                    "is still running.", parent=d)
                return
            for knop in (zoek_knop, werk_knop, app_vink, fw_vink):
                knop.config(state=tk.DISABLED)
            self.update_bezig = True
            self._voer_update_uit(dict(gevonden), app_var.get(), fw_var.get(), token(),
                                  lambda tekst, fout=False: zet(voortgang, tekst, fout),
                                  ververs_firmware)

        zoek_knop.config(command=zoek)
        werk_knop.config(command=bijwerk)
        ververs_firmware()
        zoek()

    def _voer_update_uit(self, rel, app, firmware, token, melden, na_firmware):
        """In een eigen thread: firmware flashen en/of de app vervangen."""
        def stap(tekst, fout=False):
            self.op_ui(lambda: (melden(tekst, fout), self._status(tekst, fout=fout)))

        def wacht_op_firmware(nummer, seconden):
            tot = time.monotonic() + seconden
            while time.monotonic() < tot:
                link = self.verbinding
                if link is not None and not link.weg and link.versie >= nummer:
                    return True
                time.sleep(0.3)
            return False

        def draai():
            import tempfile
            werkmap = tempfile.mkdtemp(prefix="streamdeck-update-")
            try:
                if firmware:
                    pad = bijwerken.download(
                        rel["assets"][bijwerken.ASSET_FIRMWARE], token,
                        os.path.join(werkmap, "firmware.bin"),
                        lambda pct: stap(f"Downloading firmware… {pct}%"))
                    link = self.verbinding
                    if link is None:
                        raise bijwerken.UpdateFout("The streamdeck is no longer connected.")
                    poort = link.poort
                    stap("Flashing firmware, do not unplug…")
                    self.verbinder.pauzeer()
                    try:
                        bootpoort = bijwerken.flash_firmware(
                            poort, pad, lambda pct: stap(f"Flashing firmware, do not unplug… "
                                                         f"{pct}%"))
                    finally:
                        self.verbinder.hervat()
                    stap("Waiting for the streamdeck to restart…")
                    if not wacht_op_firmware(rel["firmware"], 20):
                        log.info("streamdeck niet terug na flashen; herstart via de bootloader")
                        self.verbinder.pauzeer()
                        try:
                            bijwerken.herstart_via_bootloader(bootpoort)
                        except bijwerken.UpdateFout as e:
                            log.info("herstart: %s", e)
                        finally:
                            self.verbinder.hervat()
                        if not wacht_op_firmware(rel["firmware"], 20):
                            raise bijwerken.UpdateFout(
                                "The firmware is installed, but the streamdeck does not "
                                "respond. Unplug it and plug it back in.")
                    log.info("firmware bijgewerkt naar %s", rel["firmware"])
                    self.op_ui(na_firmware)
                    stap(f"Firmware {rel['firmware']} is on the streamdeck.")
                if app:
                    naam = bijwerken.app_asset_naam()
                    archief = bijwerken.download(
                        rel["assets"][naam], token, os.path.join(werkmap, naam),
                        lambda pct: stap(f"Downloading the app… {pct}%"))
                    stap("Unpacking the app…")
                    nieuw = bijwerken.pak_uit(archief)
                    stap("Restarting the app…")
                    log.info("app bijwerken naar %s", rel["app"])

                    def omwisselen():
                        bijwerken.start_omwisselen(nieuw)
                        self.afsluiten()
                    self.op_ui(omwisselen)
            except Exception as e:
                log.warning("bijwerken mislukt: %s", e)
                stap(f"Update failed: {e}", fout=True)
            finally:
                import shutil
                shutil.rmtree(werkmap, ignore_errors=True)
                self.update_bezig = False

        threading.Thread(target=draai, daemon=True).start()

    def kalibreer(self):
        if not self.verbinding:
            messagebox.showinfo("Not connected", "The streamdeck is not connected to this "
                                                 "computer.", parent=self)
            return
        if self.upload_bezig:
            messagebox.showinfo("Please wait", "An upload is still running.", parent=self)
            return
        try:
            self.verbinding.kalibreer()
        except Exception as e:
            self._fout("Could not calibrate", e)
            return
        messagebox.showinfo("Calibration", "The streamdeck now shows the calibration "
                                           "screen.\nTap the marked points.", parent=self)

    # -------------------------------------------------------------- tegels --
    @property
    def aantal(self):
        return self.kolommen * self.rijen

    def _tegel_pos(self, i):
        """Linkerbovenhoek van tegel i — zelfde berekening als de firmware
        (vierkante tegels, raster gecentreerd op het scherm)."""
        sb, sh, tb, th = self.geometrie
        rasterB = self.kolommen * tb + (self.kolommen - 1) * self.afstand
        rasterH = self.rijen * th + (self.rijen - 1) * self.afstand
        x0 = (sb - rasterB) // 2
        # Niveaubalk aan: op de streamdeck staan de tegels bovenaan (marge =
        # afstand), met de balken en de hoes eronder.
        y0 = self.afstand if self.balk_actief else (sh - rasterH) // 2
        return (x0 + (i % self.kolommen) * (tb + self.afstand),
                y0 + (i // self.kolommen) * (th + self.afstand))

    @staticmethod
    def _afgerond(c, x0, y0, x1, y1, r, **kw):
        """Rechthoek met ronde hoeken op een canvas."""
        punten = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
                  x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return c.create_polygon(punten, smooth=True, **kw)

    def _tegel_foto(self, i, maat):
        """Image of tile i for the preview, or None."""
        foto = self._foto_van(self.beeld_data[i] if i < len(self.beeld_data) else None, maat)
        if foto is not None:
            self._fotos.append(foto)
        return foto

    def tegelkleur(self, i):
        """Kleur van tegel i als '#rrggbb': eigen keuze of de standaardkleur."""
        eigen = self.kleuren[i] if i < len(self.kleuren) else None
        return f"#{eigen:06x}" if eigen is not None else TEGEL_KLEUREN[i % len(TEGEL_KLEUREN)]

    def _tegel_hover(self, i, aan):
        c = self.canvas
        c.itemconfig(f"rand{i}", outline=self.KLEUR_ACCENT if aan else "")
        c.config(cursor="hand2" if aan else "")
        if aan:
            label, actie = self.tegels[i]
            wat = beschrijf(actie) or "nothing set up yet"
            self.hint.config(text=f"Tile {i + 1}: {wat}")
        else:
            self.hint.config(text=self.HINT)

    @staticmethod
    def _teken_mic(c, x, y, kleur):
        """Microfoon zoals de streamdeck hem tekent (midden op x, y)."""
        c.create_oval(x - 5, y - 12, x + 5, y - 2, fill=kleur, outline="")
        c.create_rectangle(x - 5, y - 7, x + 5, y + 1, fill=kleur, outline="")
        c.create_oval(x - 5, y - 4, x + 5, y + 6, fill=kleur, outline="")
        c.create_arc(x - 9, y - 7, x + 9, y + 9, start=180, extent=180, style=tk.ARC,
                     outline=kleur, width=2)
        c.create_line(x, y + 9, x, y + 13, fill=kleur, width=2)
        c.create_line(x - 5, y + 13, x + 5, y + 13, fill=kleur, width=2)

    @staticmethod
    def _teken_speaker(c, x, y, kleur):
        """Luidspreker met twee geluidsgolven (midden op x, y)."""
        c.create_polygon(x - 12, y - 4, x - 6, y - 4, x + 1, y - 10, x + 1, y + 10,
                         x - 6, y + 4, x - 12, y + 4, fill=kleur, outline="")
        for r in (6, 11):
            c.create_arc(x + 2 - r, y - r, x + 2 + r, y + r, start=-45, extent=90,
                         style=tk.ARC, outline=kleur, width=2)

    def teken_tegels(self):
        """Voorbeeld van de streamdeck: zelfde raster, kleuren en plaatjes als op
        het scherm zelf, in een donkere rand zoals het apparaat."""
        c = self.canvas
        c.delete("all")
        self._fotos = []
        sb, sh, tb, th = self.geometrie
        R = self.RAND
        self._afgerond(c, 1, 1, sb + 2 * R - 1, sh + 2 * R - 1, 18,
                       fill="#0d0f13", outline="#2c323c", width=1)
        c.create_rectangle(R, R, R + sb, R + sh, fill="#000000", outline="")

        past = self._past

        for i in range(self.aantal):
            x, y = self._tegel_pos(i)
            x, y = x + R, y + R
            tag = f"tile{i}"
            label, actie = self.tegels[i]
            foto = self._tegel_foto(i, tb) if self.beelden_aan[i] else None
            if foto is not None:
                c.create_image(x, y, image=foto, anchor=tk.NW, tags=(tag,))
            else:
                kleur = "#15181d" if self.beelden_aan[i] else self.tegelkleur(i)
                c.create_rectangle(x, y, x + tb, y + th, fill=kleur, outline="", tags=(tag,))
                toon = past(label if label else str(i + 1), self._f_tegel, tb - 10)
                c.create_text(x + tb / 2, y + th / 2, text=toon,
                              fill="#111111" if is_licht(kleur) else "white",
                              font=self._f_tegel, tags=(tag,))
                if self.beelden_aan[i]:      # plaatje dat (nog) niet te tonen is
                    c.create_text(x + tb / 2, y + th - 14, text="image", fill=self.KLEUR_ZACHT,
                                  font=self._f_artiest, tags=(tag,))
            c.create_rectangle(x - 3, y - 3, x + tb + 3, y + th + 3, outline="", width=2,
                               tags=(tag, f"rand{i}"))
            # Klik op élk onderdeel van de tegel opent het instelvenster.
            c.tag_bind(tag, "<Button-1>", lambda e, i=i: self.bewerk_tegel(i))
            c.tag_bind(tag, "<Enter>", lambda e, i=i: self._tegel_hover(i, True))
            c.tag_bind(tag, "<Leave>", lambda e, i=i: self._tegel_hover(i, False))

        if self.balk_actief:
            # Voorbeeld van de strook: [mic] [speaker] 60%  titel/artiest  [hoes]
            rasterH = self.rijen * th + (self.rijen - 1) * self.afstand
            sy = R + self.afstand + rasterH + self.afstand
            hoogte = R + sh - self.afstand - sy
            midden = sy + hoogte / 2
            x = R + self._tegel_pos(0)[0]
            x_rechts = R + self._tegel_pos(self.kolommen - 1)[0] + tb
            hoes = min(hoogte, 96)
            self._teken_mic(c, x + 12, midden, "#8a919e")
            self._teken_speaker(c, x + 46, midden, "#8a919e")
            x += 66
            c.create_text(x, midden, text="60%", anchor=tk.W, fill="#cfd6e4", font=self._f_vol)
            x += self._f_vol.measure("100%") + 14
            ruimte = x_rechts - hoes - 10 - x
            c.create_text(x, midden - 10, text=past("Song title", self._f_titel, ruimte),
                          anchor=tk.W, fill="#cfd6e4", font=self._f_titel)
            c.create_text(x, midden + 11, text=past("Artist", self._f_artiest, ruimte),
                          anchor=tk.W, fill="#7a8190", font=self._f_artiest)
            c.create_rectangle(x_rechts - hoes, sy, x_rechts, sy + hoes, fill="#22252b",
                               outline="")
            c.create_text(x_rechts - hoes / 2, sy + hoes / 2, text="♪", fill="#5a6170",
                          font=("TkDefaultFont", -22))

    # ----------------------------------------------------------- instellen --
    def bewerk_tegel(self, i):
        """Tile editor. Name, action, image and color are all previewed here
        and only sent to the streamdeck on Save."""
        if not self.verbinding:
            messagebox.showinfo("Not connected",
                                "The streamdeck is not connected to this computer (or the KVM "
                                "is switched to another computer).", parent=self)
            return
        if self._editor is not None and self._editor.winfo_exists():
            self._editor.destroy()

        venster, frame = self._nieuw_venster(f"Tile {i + 1}")
        self._editor = venster
        tb = self.geometrie[2]

        label, actie = self.tegels[i]
        soort, waarde = soort_van(actie)
        kan_kleur = self.verbinding.versie >= tegelopslag.FIRMWARE_KLEUR
        # What the tile will look like (changed by the controls below).
        beeld = {"aan": self.beelden_aan[i],
                 "bgr": self.beeld_data[i] if i < len(self.beeld_data) else None,
                 "veranderd": False}
        gekozen_kleur = {"waarde": self.kleuren[i] if i < len(self.kleuren) else None}

        # --- Top: preview on the left, name and action on the right
        boven = ttk.Frame(frame)
        boven.grid(row=0, column=0, columnspan=2, sticky=tk.EW)
        boven.columnconfigure(1, weight=1)
        voorbeeld = tk.Canvas(boven, width=tb, height=tb, bg="#000000", highlightthickness=1,
                              highlightbackground="#2c323c")
        voorbeeld.grid(row=0, column=0, rowspan=3, sticky=tk.NW, padx=(0, 16))
        velden = ttk.Frame(boven)
        velden.grid(row=0, column=1, sticky=tk.NSEW)
        velden.columnconfigure(1, weight=1)

        ttk.Label(velden, text="Name").grid(row=0, column=0, sticky=tk.W, padx=(0, 12))
        label_var = tk.StringVar(value=label)
        ttk.Entry(velden, textvariable=label_var, width=30).grid(row=0, column=1, sticky=tk.EW,
                                                                 pady=4)
        ttk.Label(velden, text="Action").grid(row=1, column=0, sticky=tk.W, padx=(0, 12))
        soort_namen = [naam for _, naam in SOORTEN]
        soort_var = tk.StringVar(value=dict(SOORTEN)[soort])
        ttk.Combobox(velden, textvariable=soort_var, values=soort_namen, state="readonly",
                     width=28).grid(row=1, column=1, sticky=tk.EW, pady=4)

        # Add an icon on save by default, unless the tile already has an image.
        pictogram_var = tk.BooleanVar(value=not self.beelden_aan[i])
        toets_var = tk.StringVar(value=waarde if soort == "toetsen" else "")
        media_var = tk.StringVar(value=next((n for c, n, _ in MEDIA if c == waarde), MEDIA[0][1]))
        open_var = tk.StringVar(value=waarde if soort == "open" else "")

        detail = ttk.Frame(velden)
        detail.grid(row=2, column=0, columnspan=2, sticky=tk.EW, pady=(4, 0))
        detail.columnconfigure(0, weight=1)

        def teken_voorbeeld(*_):
            c = voorbeeld
            c.delete("all")
            if beeld["aan"]:
                foto = self._foto_van(beeld["bgr"], tb)
                if foto is not None:
                    c._foto = foto                          # Tk forgets unreferenced images
                    c.create_image(0, 0, image=foto, anchor=tk.NW)
                    return
                c.create_rectangle(0, 0, tb, tb, fill="#15181d", outline="")
                c.create_text(tb / 2, tb / 2, text="image", fill=self.KLEUR_ZACHT,
                              font=self._f_artiest)
                return
            k = gekozen_kleur["waarde"]
            kleur = f"#{k:06x}" if k is not None else TEGEL_KLEUREN[i % len(TEGEL_KLEUREN)]
            c.create_rectangle(0, 0, tb, tb, fill=kleur, outline="")
            tekst = label_var.get().replace(":", " ").strip() or str(i + 1)
            c.create_text(tb / 2, tb / 2, text=self._past(tekst, self._f_tegel, tb - 10),
                          fill="#111111" if is_licht(kleur) else "white", font=self._f_tegel)

        def zet_beeld(bgr):
            beeld.update(aan=bgr is not None, bgr=bgr, veranderd=True)
            if bgr is not None:
                pictogram_var.set(False)            # the chosen image wins
            werk_beeldrij_bij()
            teken_voorbeeld()

        def gekozen_soort():
            return next(code for code, naam in SOORTEN if naam == soort_var.get())

        def uitleg(tekst, rij):
            ttk.Label(detail, text=tekst, style="Klein.TLabel", foreground=self.KLEUR_ZACHT,
                      justify=tk.LEFT, wraplength=400).grid(row=rij, column=0, columnspan=2,
                                                            sticky=tk.W, pady=(6, 0))

        def bouw_detail(*_):
            for kind in detail.winfo_children():
                kind.destroy()
            s = gekozen_soort()
            if s == "toetsen":
                ttk.Entry(detail, textvariable=toets_var).grid(row=0, column=0, columnspan=2,
                                                               sticky=tk.EW)
                uitleg("For example ctrl+c, alt+tab or f5. 'mod' is Ctrl on Windows and "
                       "Linux and Cmd on a Mac, so mod+c copies everywhere.", 1)
            elif s == "media":
                ttk.Combobox(detail, textvariable=media_var, values=[n for _, n, _ in MEDIA],
                             state="readonly").grid(row=0, column=0, columnspan=2, sticky=tk.EW)
                uitleg("Works without this app too. Volume keeps changing while you hold "
                       "the tile.", 1)
            elif s == "mic":
                uitleg("Mutes the microphone of this computer. A red line shows when it "
                       "is muted.", 0)
            elif s == "open":
                ttk.Entry(detail, textvariable=open_var).grid(row=0, column=0, sticky=tk.EW)
                ttk.Button(detail, text="Browse…",
                           command=lambda: self._kies_programma(open_var, venster)).grid(
                    row=0, column=1, padx=(4, 0))
                uitleg("An app, folder or website, for example spotify or "
                       "https://youtube.com.", 1)
            proberen_knop.config(state=tk.NORMAL if s in ("mic", "open") else tk.DISABLED)
            werk_beeldrij_bij()

        def bouw_actie():
            s = gekozen_soort()
            if s == "geen":
                return ""
            if s == "toetsen":
                tekst = toets_var.get().strip()
                if not tekst:
                    raise ValueError("Enter a key combination, for example ctrl+c.")
                return tekst
            if s == "media":
                return next(c for c, n, _ in MEDIA if n == media_var.get())
            if s == "mic":
                return "mic"
            doel = open_var.get().strip()
            if not doel:
                raise ValueError("Enter an app, folder or website.")
            return "open:" + doel

        def label_suggestie(nieuwe_actie):
            s, w = soort_van(nieuwe_actie)
            if s == "media":
                return next(kort for c, _, kort in MEDIA if c == w)
            if s == "mic":
                return "Microphone"
            if s == "open":
                return _programmanaam(w)
            return w

        # --- Image
        ttk.Label(frame, text="Image").grid(row=1, column=0, sticky=tk.NW, padx=(0, 12),
                                            pady=(16, 0))
        beeldrij = ttk.Frame(frame)
        beeldrij.grid(row=1, column=1, sticky=tk.W, pady=(14, 0))

        def kies_plaatje():
            bgr = self._lees_plaatje(venster)
            if bgr is not None:
                zet_beeld(bgr)

        def kies_pictogram():
            try:
                nieuwe_actie = bouw_actie()
            except ValueError as e:
                messagebox.showerror("Icon", str(e), parent=venster)
                return
            bgr = self._maak_pictogram(nieuwe_actie, venster)
            if bgr is not None:
                zet_beeld(bgr)

        ttk.Button(beeldrij, text="Choose image…", command=kies_plaatje).pack(side=tk.LEFT)
        ttk.Button(beeldrij, text="Emoji…",
                   command=lambda: self.kies_emoji(i, venster, zet_beeld)).pack(
            side=tk.LEFT, padx=(6, 0))
        pictogram_knop = ttk.Button(beeldrij, text="Icon", command=kies_pictogram)
        pictogram_knop.pack(side=tk.LEFT, padx=(6, 0))
        wis_knop = ttk.Button(beeldrij, text="Remove", command=lambda: zet_beeld(None))
        wis_knop.pack(side=tk.LEFT, padx=(6, 0))
        beeld_uitleg = ttk.Label(frame, style="Klein.TLabel", foreground=self.KLEUR_ZACHT)
        beeld_uitleg.grid(row=2, column=1, sticky=tk.W, pady=(4, 0))
        pictogram_vink = ttk.Checkbutton(frame, variable=pictogram_var,
                                         text="Add a matching icon when saving")

        def werk_beeldrij_bij():
            met_pictogram = (gekozen_soort() in ("media", "mic", "open")
                             and pictogrammen is not None)
            pictogram_knop.config(state=tk.NORMAL if met_pictogram else tk.DISABLED)
            wis_knop.config(state=tk.NORMAL if beeld["aan"] else tk.DISABLED)
            beeld_uitleg.config(text="The image replaces the name and color." if beeld["aan"]
                                else "No image: the tile shows its name on the color below.")
            if met_pictogram and not beeld["aan"]:
                pictogram_vink.grid(row=3, column=1, sticky=tk.W, pady=(6, 0))
            else:
                pictogram_vink.grid_remove()

        # --- Color
        ttk.Label(frame, text="Color").grid(row=4, column=0, sticky=tk.NW, padx=(0, 12),
                                            pady=(16, 0))
        kleurrij = ttk.Frame(frame)
        kleurrij.grid(row=4, column=1, sticky=tk.W, pady=(16, 0))
        stalen = ttk.Frame(kleurrij)
        stalen.grid(row=0, column=0, sticky=tk.W)
        kleur_uitleg = ttk.Label(kleurrij, style="Klein.TLabel", foreground=self.KLEUR_ZACHT)
        kleur_uitleg.grid(row=1, column=0, sticky=tk.W, pady=(4, 0))
        staal_lijst = []

        def toon_keuze():
            k = gekozen_kleur["waarde"]
            for staal, hexwaarde in staal_lijst:
                gekozen = k is not None and int(hexwaarde[1:], 16) == k
                staal.config(highlightbackground=self.KLEUR_TEKST if gekozen
                             else self.KLEUR_ACHTERGROND)
            if not kan_kleur:
                kleur_uitleg.config(text="Update the firmware (Updates) to choose a color.")
            elif k is None:
                kleur_uitleg.config(text="Default color")
            else:
                kleur_uitleg.config(text=f"#{k:06X}")
            teken_voorbeeld()

        def kies(k):
            if kan_kleur:
                gekozen_kleur["waarde"] = k
                toon_keuze()

        def eigen_kleur():
            from tkinter import colorchooser
            k = gekozen_kleur["waarde"]
            begin = f"#{k:06x}" if k is not None else TEGEL_KLEUREN[i % len(TEGEL_KLEUREN)]
            _, hexwaarde = colorchooser.askcolor(color=begin, parent=venster,
                                                 title=f"Color of tile {i + 1}")
            if hexwaarde:
                kies(int(hexwaarde[1:], 16))

        for k, hexwaarde in enumerate(KLEURKEUZE):
            staal = tk.Frame(stalen, width=22, height=22, bg=hexwaarde, highlightthickness=2,
                             highlightbackground=self.KLEUR_ACHTERGROND,
                             cursor="hand2" if kan_kleur else "")
            staal.grid(row=0, column=k, padx=(0, 4))
            staal.bind("<Button-1>", lambda e, h=hexwaarde: kies(int(h[1:], 16)))
            staal_lijst.append((staal, hexwaarde))
        ttk.Button(stalen, text="Custom…", command=eigen_kleur,
                   state=tk.NORMAL if kan_kleur else tk.DISABLED).grid(
            row=0, column=len(KLEURKEUZE), padx=(6, 4))
        ttk.Button(stalen, text="Default", command=lambda: kies(None),
                   state=tk.NORMAL if kan_kleur else tk.DISABLED).grid(
            row=0, column=len(KLEURKEUZE) + 1)

        # --- Buttons
        def opslaan():
            if not self.verbinding:
                messagebox.showinfo("Not connected",
                                    "The streamdeck is not connected to this computer.",
                                    parent=venster)
                return
            if self.upload_bezig:
                messagebox.showinfo("Please wait", "An upload is still running.", parent=venster)
                return
            try:
                nieuwe_actie = bouw_actie()
            except ValueError as e:
                messagebox.showerror("Save", str(e), parent=venster)
                return
            nieuw_label = label_var.get().replace(":", " ").strip()
            if not nieuw_label and nieuwe_actie:
                nieuw_label = label_suggestie(nieuwe_actie).replace(":", " ")
            nieuw_label = _kap(nieuw_label, MAX_LABEL)
            nieuwe_kleur = gekozen_kleur["waarde"]
            kleur_anders = kan_kleur and nieuwe_kleur != self.kleuren[i]
            try:
                self.verbinding.zetsel(i, nieuw_label, nieuwe_actie)
                if kleur_anders:
                    self.verbinding.zet_tegelkleur(i, nieuwe_kleur)
            except ValueError as e:
                messagebox.showerror("Could not save", str(e), parent=venster)
                return
            except Exception as e:
                self._fout("Could not save", e, venster)
                return
            # Only update locally after the firmware answered "OK SET".
            self.tegels[i] = (nieuw_label, nieuwe_actie)
            self._bewaar_lokaal(lambda o: o.zet_tegel(i, nieuw_label, nieuwe_actie))
            if kleur_anders:
                self.kleuren[i] = nieuwe_kleur
                self._bewaar_lokaal(lambda o: o.zet_kleur(i, nieuwe_kleur))
            self.teken_tegels()
            self._status(f"Tile {i + 1} saved.")
            self.bewaker.reset()
            venster.destroy()
            # The image last: an upload takes a moment and runs in the background.
            if beeld["veranderd"]:
                if beeld["aan"] and beeld["bgr"] is not None:
                    self._upload(i, beeld["bgr"], "image")
                elif not beeld["aan"] and self.beelden_aan[i]:
                    self.wis_beeld(i)
            elif (pictogram_var.get() and not beeld["aan"] and pictogrammen is not None
                    and gekozen_soort() in ("media", "mic", "open")):
                bgr = self._maak_pictogram(nieuwe_actie, None, stil=True)
                if bgr is not None:
                    self._upload(i, bgr, "icon")

        def proberen():
            try:
                nieuwe_actie = bouw_actie()
            except ValueError as e:
                messagebox.showerror("Test", str(e), parent=venster)
                return
            self._status(f"Tile {i + 1}: testing…")
            self.uitvoerder.voeg_toe(i, nieuwe_actie)

        knoppen = ttk.Frame(frame)
        knoppen.grid(row=6, column=0, columnspan=2, sticky=tk.EW, pady=(20, 0))
        proberen_knop = ttk.Button(knoppen, text="Test", command=proberen)
        proberen_knop.pack(side=tk.LEFT)
        ttk.Button(knoppen, text="Cancel", command=venster.destroy).pack(side=tk.RIGHT)
        ttk.Button(knoppen, text="Save", command=opslaan,
                   style=self._stijl("Accent.TButton", "TButton")).pack(side=tk.RIGHT, padx=(0, 8))

        label_var.trace_add("write", teken_voorbeeld)
        soort_var.trace_add("write", bouw_detail)
        bouw_detail()
        toon_keuze()

    def _kies_programma(self, doel_var, ouder):
        if os.name == "nt":
            soorten = [("Programs", "*.exe *.lnk *.bat *.cmd"), ("All files", "*.*")]
        else:
            soorten = [("All files", "*")]
        start = "/Applications" if sys.platform == "darwin" else None
        pad = filedialog.askopenfilename(parent=ouder, title="Choose an app or file",
                                         filetypes=soorten, initialdir=start)
        if pad:
            doel_var.set(os.path.normpath(pad))

    # -------------------------------------------------------------- beelden --
    def _past(self, tekst, letter, breedte):
        """Shorten text (with …) until it fits in `breedte` pixels."""
        if letter.measure(tekst) <= breedte:
            return tekst
        while tekst and letter.measure(tekst + "…") > breedte:
            tekst = tekst[:-1]
        return tekst + "…"

    def _foto_van(self, data, maat):
        """BGR pixels -> Tk image (for previews), or None."""
        if not data or len(data) != maat * maat * 3 or not heeft_pillow():
            return None
        try:
            from PIL import Image, ImageTk
            b, g, r = Image.frombytes("RGB", (maat, maat), bytes(data)).split()   # BGR
            return ImageTk.PhotoImage(Image.merge("RGB", (r, g, b)), master=self)
        except Exception as e:
            log.debug("preview image: %s", e)
            return None

    def _maak_pictogram(self, actie, ouder, stil=False):
        """Icon for this action as BGR pixels, or None (with a message unless stil)."""
        if pictogrammen is None:
            if not stil:
                messagebox.showerror("Icon", GEEN_PILLOW, parent=ouder or self)
            return None
        try:
            beeld = pictogrammen.pictogram_voor_actie(actie, self.geometrie[2])
        except Exception as e:
            log.info("icon for %s: %s", actie, e)
            beeld = None
        if beeld is None:
            if not stil:
                messagebox.showinfo("Icon", "There is no icon for this action. Choose an "
                                            "emoji or an image instead.", parent=ouder or self)
            return None
        return beeld_naar_bgr(beeld)

    def _upload(self, i, bgr, wat):
        if not self.verbinding:
            messagebox.showinfo("Not connected", "The streamdeck is not connected to this "
                                                 "computer.", parent=self)
            return
        if self.upload_bezig:
            messagebox.showinfo("Please wait", "An upload is already running.", parent=self)
            return
        verbinding = self.verbinding
        self.upload_bezig = True
        self._status(f"Tile {i + 1}: uploading {wat}…")

        def klaar(fout=None, data=None):
            self.upload_bezig = False
            if fout is not None:
                self._fout("Upload failed", fout)
                return
            self.beelden_aan[i] = True
            if data is not None and i < len(self.beeld_data):
                self.beeld_data[i] = bytes(data)
            self._bewaar_lokaal(lambda o: o.zet_beeld(i, data))
            self.teken_tegels()
            self._status(f"Tile {i + 1}: {wat} is on the streamdeck.")

        def draai():
            try:
                verbinding.upload_beeld(
                    i, bgr, vordering_cb=lambda pct: self.op_ui(
                        lambda: self._status(f"Tile {i + 1}: uploading {wat}… {pct}%")))
            except Exception as e:
                self.op_ui(lambda e=e: klaar(e))
                return
            self.op_ui(lambda: klaar(None, bgr))

        threading.Thread(target=draai, daemon=True).start()

    def _lees_plaatje(self, ouder):
        """Let the user pick an image file; returns BGR pixels or None."""
        if heeft_pillow():
            soorten = [("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp"), ("All files", "*.*")]
        else:
            soorten = [("PNG images", "*.png"), ("All files", "*.*")]
        pad = filedialog.askopenfilename(parent=ouder, title="Choose an image",
                                         filetypes=soorten)
        if not pad:
            return None
        sb, sh, tb, th = self.geometrie
        try:
            return maak_tegelbgr(pad, tb, th)
        except BeeldFout as e:
            messagebox.showerror("Image", str(e), parent=ouder)
        except Exception as e:
            messagebox.showerror("Image", f"This image cannot be used: {e}", parent=ouder)
        return None

    def kies_emoji(self, i, ouder, bij_keuze):
        """Emoji picker; bij_keuze(bgr) gets the chosen emoji as a tile image."""
        if not heeft_pillow():
            messagebox.showerror("Emoji", GEEN_PILLOW, parent=ouder or self)
            return
        tb = self.geometrie[2]
        d, frame = self._nieuw_venster(f"Emoji for tile {i + 1}", ouder)
        d._plaatjes = []                     # Tk forgets unreferenced images

        def gebruik(emoji):
            emoji = normaliseer_emoji(emoji)
            try:
                bgr = maak_emoji_bgr(emoji, tb)
            except BeeldFout as e:
                messagebox.showerror("Emoji", str(e), parent=d)
                return
            d.destroy()
            bij_keuze(bgr)

        def foto(emoji, grootte):
            beeld = maak_emoji_beeld(emoji, grootte, vulling=0.9)
            ph = tk.PhotoImage(data=base64.b64encode(png_bytes(beeld)).decode("ascii"))
            d._plaatjes.append(ph)
            return ph

        ttk.Label(frame, text="Choose an emoji").grid(row=0, column=0, columnspan=10,
                                                     sticky=tk.W, pady=(0, 6))
        try:
            for k, emoji in enumerate(SNELLE_EMOJI):
                knop = tk.Button(frame, image=foto(emoji, 40), bg="#000000",
                                 activebackground="#2b2f36", relief=tk.FLAT, borderwidth=0,
                                 highlightthickness=0, cursor="hand2",
                                 command=lambda e=emoji: gebruik(e))
                knop.grid(row=1 + k // 10, column=k % 10, padx=2, pady=2)
        except BeeldFout as e:
            d.destroy()
            messagebox.showerror("Emoji", str(e), parent=ouder or self)
            return

        rij = 2 + (len(SNELLE_EMOJI) - 1) // 10
        if os.name == "nt":
            kiezer = "Windows key + ."
        elif sys.platform == "darwin":
            kiezer = "Ctrl + Cmd + Space"
        else:
            kiezer = "your desktop's emoji picker (KDE: Meta + .)"
        ttk.Label(frame, text=f"Or type or paste another emoji ({kiezer}):",
                  style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=440).grid(
            row=rij, column=0, columnspan=10, sticky=tk.W, pady=(12, 4))
        eigen_var = tk.StringVar()
        invoer = ttk.Entry(frame, textvariable=eigen_var, width=16, font=("TkDefaultFont", 14))
        invoer.grid(row=rij + 1, column=0, columnspan=5, sticky=tk.W)
        # With an (empty) image inside, width/height are pixels instead of text lines.
        leeg = tk.PhotoImage(width=48, height=48)
        d._plaatjes.append(leeg)
        voorbeeld = tk.Label(frame, bg="black", image=leeg, width=48, height=48)
        voorbeeld.grid(row=rij + 1, column=5, columnspan=2)
        ttk.Button(frame, text="Use", command=lambda: gebruik(eigen_var.get())).grid(
            row=rij + 1, column=7, columnspan=3, sticky=tk.E)
        invoer.bind("<Return>", lambda e: gebruik(eigen_var.get()))

        def ververs_voorbeeld(*_):
            tekst = normaliseer_emoji(eigen_var.get())
            if not tekst:
                voorbeeld.config(image=leeg)
                return
            try:
                voorbeeld.config(image=foto(tekst, 48))
            except Exception:
                voorbeeld.config(image=leeg)
        eigen_var.trace_add("write", ververs_voorbeeld)
        invoer.focus_set()

    def wis_beeld(self, i):
        if not self.verbinding:
            return
        if self.upload_bezig:
            messagebox.showinfo("Please wait", "An upload is still running.", parent=self)
            return
        try:
            self.verbinding.verwijder_beeld(i)
        except Exception as e:
            self._fout("Could not remove image", e)
            return
        self.beelden_aan[i] = False
        if i < len(self.beeld_data):
            self.beeld_data[i] = None
        self._bewaar_lokaal(lambda o: o.wis_beeld(i))
        self.teken_tegels()
        self._status(f"Tile {i + 1}: image removed.")


def _zelftests():
    for module_naam in ("png_decode", "image_tools", "acties", "pictogrammen", "niveau", "nuspeelt",
                        "tegelopslag", "bijwerken"):
        pad = os.path.join(HIER, module_naam + ".py")
        print(f"draai {module_naam}-zelftest…")
        if subprocess.run([sys.executable, pad]).returncode != 0:
            print(f"ZELFTEST MISLUKT: {module_naam}", file=sys.stderr)
            sys.exit(1)
    print("ALLE SELFTESTS OK")


def main():
    args = sys.argv[1:]
    if "--selftest" in args:
        _zelftests()
        return
    verborgen = "--verborgen" in args or "--hidden" in args

    if "--stop" in args or "--deinstalleer" in args:
        # Voor installatieprogramma's: een draaiende app netjes laten afsluiten
        # (laat de streamdeck los), en bij verwijderen ook menu-item en
        # starten-bij-inloggen weghalen. Tegels en instellingen blijven bewaard.
        if systeem.EenInstantie.vraag_stoppen():
            for _ in range(40):
                time.sleep(0.25)
                if not systeem.EenInstantie._is_streamdeck_app():
                    break
        if "--deinstalleer" in args:
            systeem.deinstalleer()
        return

    systeem.stel_logboek_in()
    if "--installeer" in args:
        # Aangeroepen door bouw_app.py na het installeren: alleen menu-item en
        # starten-bij-inloggen bijwerken, geen venster.
        systeem.installeer(SCRIPT)
        return
    if os.name == "nt":
        # Eigen taakbalkgroep en -pictogram i.p.v. dat van Python.
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(systeem.APP_ID)
        except Exception:
            pass
    houder = []
    een = systeem.EenInstantie(bij_toon=lambda: houder and houder[0].op_ui(houder[0].toon),
                               bij_stop=lambda: houder and houder[0].op_ui(houder[0].afsluiten))
    if not een.probeer_eerste():
        # Draait al. Bij een gewone start het venster van die app tonen; bij
        # de start bij inloggen (verborgen) niets doen.
        if not verborgen:
            systeem.EenInstantie.vraag_tonen()
        return

    log.info("app gestart (%s, verborgen=%s)", acties.os_naam(), verborgen)
    app = App(verborgen=verborgen)
    houder.append(app)
    app.eerste_start()
    app.verbinder.start()
    app.mainloop()


if __name__ == "__main__":
    main()

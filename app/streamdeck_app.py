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
    ("volup", "Volume harder", "Volume +"),
    ("voldown", "Volume zachter", "Volume -"),
    ("mute", "Geluid aan/uit (speakers)", "Geluid"),
    ("playpause", "Afspelen / pauzeren", "Play/pauze"),
    ("next", "Volgend nummer", "Volgende"),
    ("prev", "Vorig nummer", "Vorige"),
    ("stop", "Stoppen", "Stop"),
    ("ff", "Vooruitspoelen", "Spoel >>"),
    ("rew", "Terugspoelen", "Spoel <<"),
]
# Tegels met een aan/uit-status: de streamdeck tekent een rode streep als het
# geluid of de microfoon van deze computer gedempt is.
STATUS_SOORT = {"mic": "mic", "mute": "speaker"}
MEDIA_ALIASSEN = {"play": "playpause", "pause": "playpause", "previous": "prev"}
MEDIA_CODES = {code for code, _, _ in MEDIA}

SOORTEN = [
    ("geen", "Niets"),
    ("toetsen", "Toetscombinatie"),
    ("media", "Volume / muziek"),
    ("mic", "Microfoon dempen"),
    ("open", "Programma of website openen"),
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
        return "Microfoon"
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
                self._status("Streamdeck wordt bijgewerkt…")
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
            self._status("Wachten op de streamdeck…")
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
        self._status(f"Streamdeck gevonden, maar verbinden lukt niet: {fout}")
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
        self.verbindingslabel = ttk.Label(kop, text="○  Wachten op de streamdeck…",
                                          style="Wachten.TLabel", foreground=self.KLEUR_LET)
        self.verbindingslabel.pack(side=tk.RIGHT)

        # Welke set tegels
        rij = ttk.Frame(hoofd)
        rij.pack(fill=tk.X, pady=(16, 8))
        self._profielrij = rij
        ttk.Label(rij, text="Tegels van", style="Zacht.TLabel", foreground=self.KLEUR_ZACHT).pack(side=tk.LEFT, padx=(0, 10))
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
        self.HINT = "Klik op een tegel om hem in te stellen."
        self.hint = ttk.Label(hoofd, text=self.HINT, style="Klein.TLabel", foreground=self.KLEUR_ZACHT)
        self.hint.pack(pady=(8, 14))

        # Instellingen
        kaart = ttk.Frame(hoofd, style=self._stijl("Card.TFrame", "TFrame"), padding=(16, 10))
        kaart.pack(fill=tk.X)
        kaart.columnconfigure(0, weight=1)
        schakelaar = self._stijl("Switch.TCheckbutton", "TCheckbutton")
        self.autostart_var = tk.BooleanVar(value=self._autostart_nu())
        ttk.Checkbutton(kaart, text="Starten bij inloggen", variable=self.autostart_var,
                        command=self._wissel_autostart, style=schakelaar).grid(
            row=0, column=0, sticky=tk.W, pady=5)
        self.niveau_var = tk.BooleanVar(value=bool(self.instellingen.get("niveaubalk")))
        kan, _ = niveau.ondersteund()
        ttk.Checkbutton(kaart, text="Strook onder de tegels",
                        variable=self.niveau_var, command=self._wissel_niveaubalk,
                        style=schakelaar, state=tk.NORMAL if kan else tk.DISABLED).grid(
            row=1, column=0, sticky=tk.W, pady=5)
        ttk.Button(kaart, text="Instellen…", command=self._niveaubalk_instellen,
                   state=tk.NORMAL if kan else tk.DISABLED).grid(row=1, column=1, sticky=tk.E)

        # Knoppen
        voet = ttk.Frame(hoofd)
        voet.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(voet, text="Kalibreren", command=self.kalibreer).pack(side=tk.LEFT)
        ttk.Button(voet, text="Updates", command=self.updates).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(voet, text="Afsluiten", command=self.afsluiten).pack(side=tk.RIGHT)
        self.statusLabel = ttk.Label(hoofd, text="", style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=breedte,
                                     justify=tk.LEFT)
        self.statusLabel.pack(fill=tk.X, pady=(12, 0))
        self.teken_tegels()

    def _status(self, tekst, fout=False):
        self.statusLabel.config(text=tekst, style="Fout.TLabel" if fout else "Klein.TLabel",
                                foreground=self.KLEUR_FOUT if fout else self.KLEUR_ZACHT)

    def _zet_verbindingsstatus(self, tekst, verbonden):
        if verbonden:
            tekst = "Verbonden"                # de poortnaam zegt de gebruiker niets
        self.verbindingslabel.config(text=("●  " if verbonden else "○  ") + tekst,
                                     foreground=self.KLEUR_GOED if verbonden else self.KLEUR_LET)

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
                weer = "klik op het app-icoon in het Dock"
            elif os.name == "nt":
                weer = "start 'StreamDeck' opnieuw vanuit het Startmenu"
            else:
                weer = "start 'StreamDeck' opnieuw vanuit het menu"
            messagebox.showinfo(
                "StreamDeck draait door",
                "De app blijft op de achtergrond draaien, zodat microfoon- en "
                f"programmategels blijven werken.\n\nVenster terug: {weer}.\n"
                "Helemaal stoppen: knop 'Afsluiten'.", parent=self)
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
                self._status(f"Strook: {reden}", fout=True)
                return
            if link.versie < 7:
                self._status("Strook: de firmware op de streamdeck is te oud.", fout=True)
                return
            banden = self._niveau_banden()
            soorten = ("M" if banden[0] else "-") + ("S" if banden[1] else "-")
            try:
                hoesmaat = link.zet_balk(True, soorten)
            except Exception as e:
                self._fout("Strook", e)
                return
            if hoesmaat is None:
                self._status("Strook: er is geen ruimte op het scherm (raster vult alles).",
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
                self._status("Strook aan: microfoon en speakers worden rood bij activiteit; "
                             "naast de speaker de volumestand, en wat er nu speelt.")
        elif (not gewenst or not verbonden) and self._meter is not None:
            self._stop_niveaubalk()
            if verbonden and not gewenst:
                try:
                    link.zet_balk(False)
                except Exception as e:
                    log.debug("strook uitzetten mislukt: %s", e)
            if melden:
                self._status("Strook uit.")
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
        d, f = self._nieuw_venster("Strook instellen")
        keuzes = []
        for rij, (sleutel, soort, label, standaard) in enumerate((
                ("strook_mic", "mic", "Microfoon:", niveau.STANDAARD_MIC),
                ("strook_spk", "spk", "Speakers:", niveau.STANDAARD_SPK))):
            opties = [(a_id, naam) for a_id, naam, s in apparaten if s == soort]
            if mac:
                opties = [o for o in opties if o[0] == standaard]
            teksten = ["Niets"] + [naam for _, naam in opties]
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
        ttk.Checkbutton(f, text="Toon wat er nu speelt (titel, artiest en albumhoes)",
                        variable=hoes_var).grid(row=2, column=0, columnspan=2, sticky=tk.W,
                                                pady=(8, 0))
        if mac:
            uitleg = ("Op macOS worden de pictogrammen rood als het apparaat in gebruik is. "
                      "Titel en hoes werken met Spotify.")
        else:
            uitleg = ("Kies minstens één. Een pictogram wordt rood als er geluid is (praten, "
                      "muziek). 'Standaard' volgt vanzelf je systeeminstelling.")
        ttk.Label(f, text=uitleg, style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=420, justify=tk.LEFT).grid(
            row=3, column=0, columnspan=2, sticky=tk.W, pady=(10, 12))

        def opslaan():
            gekozen = []
            for sleutel, var, teksten, opties in keuzes:
                k = teksten.index(var.get())
                gekozen.append((sleutel, None if k == 0 else {"id": opties[k - 1][0]}))
            if not any(w for _, w in gekozen):
                messagebox.showerror("Strook", "Kies minstens een microfoon of speakers.", parent=d)
                return
            for sleutel, waarde in gekozen:
                self.instellingen[sleutel] = waarde
            self.instellingen["albumhoes"] = bool(hoes_var.get())
            self._bewaar_instellingen()
            d.destroy()
            self._pas_niveaubalk_toe(opnieuw=True)
            self._status("Strook-instellingen opgeslagen.")

        knoppen = ttk.Frame(f)
        knoppen.grid(row=4, column=0, columnspan=2, sticky=tk.E)
        ttk.Button(knoppen, text="Annuleren", command=d.destroy).pack(side=tk.RIGHT)
        ttk.Button(knoppen, text="Opslaan", command=opslaan,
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
            messagebox.showerror("Starten bij inloggen", f"Instellen mislukt: {e}", parent=self)
            return
        self._status("Start voortaan bij inloggen." if aan else "Start niet meer bij inloggen.")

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
            self._status("De app start voortaan automatisch bij inloggen "
                         "(uitzetten kan met het vinkje rechtsboven).")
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
        self._zet_verbindingsstatus(f"Verbonden ({link.poort})", True)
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
            self._status(f"Deze computer ({self.computer_naam}) heeft nu een eigen set tegels, "
                         "gekopieerd van Standaard.")
        elif status == "VOL":
            self._status("Er zijn al 5 computers met een eigen set tegels; deze computer gebruikt "
                         "Standaard. Verwijder een oude computer via 'Tegels van'.", fout=True)
        melding = getattr(link, "sync_melding", None)
        if melding:
            self._status(melding)
        if link.versie < 2:
            self._status("De firmware op de streamdeck is oud: volume-, muziek-, microfoon- en "
                         "programmategels werken pas na het flashen van de nieuwe firmware.",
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
        self._zet_verbindingsstatus("Niet verbonden — wachten op de streamdeck…", False)

    def _fout(self, titel, e, ouder=None):
        """Weggevallen verbinding: alleen melden, de app verbindt vanzelf opnieuw.
        Andere fouten: melding (als het venster zichtbaar is)."""
        if isinstance(e, VerbindingWeg) or (self.verbinding and self.verbinding.weg):
            self._status("De verbinding met de streamdeck viel weg; de app verbindt "
                         "vanzelf opnieuw zodra hij terug is.", fout=True)
            return
        log.warning("%s: %s", titel, e)
        self._status(f"{titel}: {e}", fout=True)
        if self.zichtbaar:
            messagebox.showerror(titel, str(e), parent=ouder or self)

    # ------------------------------------------------------------ profielen --
    def _profielnaam(self, nummer, naam):
        if nummer == self.eigen_profiel and nummer != 0:
            return f"Deze computer ({naam})"
        if nummer == 0:
            if self.eigen_profiel == 0:
                return "Standaard (deze computer en computers zonder app)"
            return "Standaard (computers zonder app)"
        return f"{naam} (andere computer)"

    def _ververs_profielen(self):
        if not self.verbinding or self.verbinding.versie < 3:
            self.profiel_keuze.config(values=[], state="disabled")
            self.profiel_var.set("Standaard" if self.verbinding else "")
            return
        try:
            lijst = self.verbinding.profielen()
        except Exception as e:
            self._fout("Profielen laden mislukt", e)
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
                text=f"Je bewerkt nu: {naam}. De streamdeck toont die tegels zolang dit "
                     "venster open is. Heeft die computer zelf de app, dan zet die bij het "
                     "verbinden zijn eigen tegels terug.")
            self.profiel_uitleg.pack(after=self._profielrij, fill=tk.X, pady=(0, 8))
        else:
            self.profiel_uitleg.config(text="")
            self.profiel_uitleg.pack_forget()

    def _kies_profiel(self):
        nummer = next((n for n, w in self._profielen if w == self.profiel_var.get()), None)
        if nummer is None or not self.verbinding or nummer == self.bewerkt_profiel:
            return
        if self.upload_bezig:
            messagebox.showinfo("Even wachten", "Er loopt nog een upload.", parent=self)
            self.profiel_var.set(next(w for n, w in self._profielen if n == self.bewerkt_profiel))
            return
        try:
            self.verbinding.kies_profiel(nummer)
        except Exception as e:
            self._fout("Wisselen mislukt", e)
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
        naam = next((w for n, w in self._profielen if n == nummer), "deze computer")
        if not messagebox.askyesno(
                "Computer verwijderen",
                f"De tegels en plaatjes van {naam} van de streamdeck verwijderen?\n\n"
                "Start die computer de app later weer, dan krijgt hij opnieuw een kopie "
                "van Standaard.", parent=self):
            return
        try:
            self.verbinding.verwijder_profiel(nummer)
            self.verbinding.kies_profiel(self.eigen_profiel)
        except Exception as e:
            self._fout("Verwijderen mislukt", e)
            return
        self.bewerkt_profiel = self.eigen_profiel
        self._ververs_profielen()
        self.HERLAAD_DATA()
        self._status(f"{naam} verwijderd.")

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
            self._status(f"Op de streamdeck gezet, maar lokaal bewaren mislukt: {e}", fout=True)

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
            self._fout("Tegels laden mislukt", e)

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
            self._status(f"Tegel {tegel + 1}: {tekst}")
            return
        self._status(f"Tegel {tegel + 1}: {fout}", fout=True)
        systeem.toon_melding("StreamDeck", f"Tegel {tegel + 1}: {fout}")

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
        for rij, tekst in ((1, "App op deze computer"), (2, "Firmware van de streamdeck"),
                           (3, "Nieuwste versie")):
            ttk.Label(f, text=tekst, style="Zacht.TLabel", foreground=self.KLEUR_ZACHT).grid(row=rij, column=0, sticky=tk.W,
                                                                pady=2, padx=(0, 16))
        ttk.Label(f, text=f"versie {versie.APP_VERSIE}").grid(row=1, column=1, sticky=tk.W)
        fw_label = ttk.Label(f)
        fw_label.grid(row=2, column=1, sticky=tk.W)
        nieuw_label = ttk.Label(f, text="zoeken…")
        nieuw_label.grid(row=3, column=1, sticky=tk.W)

        app_var = tk.BooleanVar(value=False)
        fw_var = tk.BooleanVar(value=False)
        app_vink = ttk.Checkbutton(f, text="App bijwerken", variable=app_var, state=tk.DISABLED)
        app_vink.grid(row=4, column=0, columnspan=2, sticky=tk.W, pady=(14, 0))
        fw_vink = ttk.Checkbutton(f, text="Firmware van de streamdeck bijwerken",
                                  variable=fw_var, state=tk.DISABLED)
        fw_vink.grid(row=5, column=0, columnspan=2, sticky=tk.W, pady=(4, 0))

        voortgang = ttk.Label(f, text="", style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=380, justify=tk.LEFT)
        voortgang.grid(row=6, column=0, columnspan=2, sticky=tk.W, pady=(12, 0))
        knoppen = ttk.Frame(f)
        knoppen.grid(row=7, column=0, columnspan=2, sticky=tk.EW, pady=(16, 0))
        zoek_knop = ttk.Button(knoppen, text="Opnieuw zoeken")
        zoek_knop.pack(side=tk.LEFT)
        ttk.Button(knoppen, text="Sluiten", command=d.destroy).pack(side=tk.RIGHT)
        werk_knop = ttk.Button(knoppen, text="Bijwerken", state=tk.DISABLED,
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
            zet(fw_label, f"versie {link.versie}" if link else "niet verbonden")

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
                app_vink.config(text="App bijwerken (alleen de geïnstalleerde app; zo, vanuit "
                                     "de broncode: git pull)", state=tk.DISABLED)
                app_var.set(False)
            elif not heeft_app:
                app_vink.config(text="App bijwerken (niet in deze release voor dit systeem)",
                                state=tk.DISABLED)
                app_var.set(False)
            else:
                nieuwer = rel["app"] > versie.APP_VERSIE
                app_vink.config(text="App bijwerken" + ("" if nieuwer else " (opnieuw installeren)"),
                                state=tk.NORMAL)
                app_var.set(nieuwer)
            if link is None or bijwerken.ASSET_FIRMWARE not in rel["assets"]:
                fw_vink.config(text="Firmware bijwerken (sluit de streamdeck aan)",
                               state=tk.DISABLED)
                fw_var.set(False)
            else:
                nieuwer = rel["firmware"] > link.versie
                fw_vink.config(text="Firmware van de streamdeck bijwerken"
                                    + ("" if nieuwer else " (opnieuw flashen)"), state=tk.NORMAL)
                fw_var.set(nieuwer)
            werk_knop_bij()
            if app_var.get() or fw_var.get():
                zet(voortgang, "Er is een nieuwe versie. Klik op Bijwerken.")
            else:
                zet(voortgang, "Alles is bijgewerkt.")

        def zoek():
            zoek_knop.config(state=tk.DISABLED)
            zet(voortgang, "Zoeken op GitHub…")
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
                messagebox.showinfo("Bijwerken", "De streamdeck is niet verbonden, of er loopt "
                                    "nog een upload.", parent=d)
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
                        lambda pct: stap(f"Firmware downloaden… {pct}%"))
                    link = self.verbinding
                    if link is None:
                        raise bijwerken.UpdateFout("De streamdeck is niet meer verbonden.")
                    poort = link.poort
                    stap("Firmware flashen: niet loskoppelen…")
                    self.verbinder.pauzeer()
                    try:
                        bootpoort = bijwerken.flash_firmware(
                            poort, pad, lambda pct: stap(f"Firmware flashen: niet loskoppelen… "
                                                         f"{pct}%"))
                    finally:
                        self.verbinder.hervat()
                    stap("Wachten tot de streamdeck opnieuw opstart…")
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
                                "De firmware staat erop, maar de streamdeck meldt zich niet. "
                                "Haal hem even los en steek hem weer in.")
                    log.info("firmware bijgewerkt naar %s", rel["firmware"])
                    self.op_ui(na_firmware)
                    stap(f"Firmware {rel['firmware']} staat op de streamdeck.")
                if app:
                    naam = bijwerken.app_asset_naam()
                    archief = bijwerken.download(
                        rel["assets"][naam], token, os.path.join(werkmap, naam),
                        lambda pct: stap(f"App downloaden… {pct}%"))
                    stap("App uitpakken…")
                    nieuw = bijwerken.pak_uit(archief)
                    stap("App wordt opnieuw gestart…")
                    log.info("app bijwerken naar %s", rel["app"])

                    def omwisselen():
                        bijwerken.start_omwisselen(nieuw)
                        self.afsluiten()
                    self.op_ui(omwisselen)
            except Exception as e:
                log.warning("bijwerken mislukt: %s", e)
                stap(f"Bijwerken mislukt: {e}", fout=True)
            finally:
                import shutil
                shutil.rmtree(werkmap, ignore_errors=True)
                self.update_bezig = False

        threading.Thread(target=draai, daemon=True).start()

    def kalibreer(self):
        if not self.verbinding:
            messagebox.showinfo("Niet verbonden", "De streamdeck hangt niet aan deze computer.",
                                parent=self)
            return
        if self.upload_bezig:
            messagebox.showinfo("Even wachten", "Er loopt nog een upload.", parent=self)
            return
        try:
            self.verbinding.kalibreer()
        except Exception as e:
            self._fout("Kalibreren mislukt", e)
            return
        messagebox.showinfo("Kalibratie", "De streamdeck toont nu het kalibratiescherm.\n"
                                          "Tik op de gemarkeerde punten.", parent=self)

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
        """Plaatje van tegel i voor het voorbeeld, of None."""
        data = self.beeld_data[i] if i < len(self.beeld_data) else None
        if not data or len(data) != maat * maat * 3 or not heeft_pillow():
            return None
        try:
            from PIL import Image, ImageTk
            b, g, r = Image.frombytes("RGB", (maat, maat), bytes(data)).split()   # BGR
            foto = ImageTk.PhotoImage(Image.merge("RGB", (r, g, b)), master=self)
        except Exception as e:
            log.debug("voorbeeldplaatje %s: %s", i, e)
            return None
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
            wat = beschrijf(actie) or "nog niets ingesteld"
            self.hint.config(text=f"Tegel {i + 1}: {wat}")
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

        def past(tekst, letter, breedte):
            """Tekst inkorten (met …) tot hij in `breedte` pixels past."""
            if letter.measure(tekst) <= breedte:
                return tekst
            while tekst and letter.measure(tekst + "…") > breedte:
                tekst = tekst[:-1]
            return tekst + "…"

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
                    c.create_text(x + tb / 2, y + th - 14, text="plaatje", fill=self.KLEUR_ZACHT,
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
            c.create_text(x, midden - 10, text=past("Titel van het nummer", self._f_titel, ruimte),
                          anchor=tk.W, fill="#cfd6e4", font=self._f_titel)
            c.create_text(x, midden + 11, text=past("Artiest", self._f_artiest, ruimte),
                          anchor=tk.W, fill="#7a8190", font=self._f_artiest)
            c.create_rectangle(x_rechts - hoes, sy, x_rechts, sy + hoes, fill="#22252b",
                               outline="")
            c.create_text(x_rechts - hoes / 2, sy + hoes / 2, text="♪", fill="#5a6170",
                          font=("TkDefaultFont", -22))

    # ----------------------------------------------------------- instellen --
    def bewerk_tegel(self, i):
        if not self.verbinding:
            messagebox.showinfo("Niet verbonden",
                                "De streamdeck hangt niet aan deze computer (of de KVM staat "
                                "op een andere computer).", parent=self)
            return
        if self._editor is not None and self._editor.winfo_exists():
            self._editor.destroy()

        venster, frame = self._nieuw_venster(f"Tegel {i + 1} instellen")
        self._editor = venster
        frame.columnconfigure(1, weight=1)

        label, actie = self.tegels[i]
        soort, waarde = soort_van(actie)

        ttk.Label(frame, text="Naam").grid(row=0, column=0, sticky=tk.W, padx=(0, 12))
        label_var = tk.StringVar(value=label)
        ttk.Entry(frame, textvariable=label_var, width=34).grid(row=0, column=1, sticky=tk.EW,
                                                                pady=4)

        ttk.Label(frame, text="Actie").grid(row=1, column=0, sticky=tk.W, padx=(0, 12))
        soort_namen = [naam for _, naam in SOORTEN]
        soort_var = tk.StringVar(value=dict(SOORTEN)[soort])
        ttk.Combobox(frame, textvariable=soort_var, values=soort_namen, state="readonly",
                     width=32).grid(row=1, column=1, sticky=tk.EW, pady=4)

        # Standaard een pictogram zetten, behalve als de tegel al een eigen plaatje heeft.
        pictogram_var = tk.BooleanVar(value=not self.beelden_aan[i])
        toets_var = tk.StringVar(value=waarde if soort == "toetsen" else "")
        media_var = tk.StringVar(value=next((n for c, n, _ in MEDIA if c == waarde), MEDIA[0][1]))
        open_var = tk.StringVar(value=waarde if soort == "open" else "")

        detail = ttk.Frame(frame)
        detail.grid(row=2, column=0, columnspan=2, sticky=tk.EW, pady=(4, 8))
        detail.columnconfigure(0, weight=1)

        def gekozen_soort():
            return next(code for code, naam in SOORTEN if naam == soort_var.get())

        def uitleg(tekst, rij):
            ttk.Label(detail, text=tekst, style="Klein.TLabel", foreground=self.KLEUR_ZACHT, justify=tk.LEFT,
                      wraplength=520).grid(row=rij, column=0, columnspan=2, sticky=tk.W, pady=(6, 0))

        def bouw_detail(*_):
            for kind in detail.winfo_children():
                kind.destroy()
            s = gekozen_soort()
            if s == "toetsen":
                ttk.Entry(detail, textvariable=toets_var).grid(row=0, column=0, columnspan=2,
                                                               sticky=tk.EW)
                uitleg("Bijvoorbeeld ctrl+c, alt+tab of f5. 'mod' is Ctrl op Windows en "
                       "Linux en Cmd op een Mac, dus mod+c kopieert overal.", 1)
            elif s == "media":
                ttk.Combobox(detail, textvariable=media_var, values=[n for _, n, _ in MEDIA],
                             state="readonly").grid(row=0, column=0, columnspan=2, sticky=tk.EW)
                uitleg("Werkt ook zonder deze app. Het volume blijft veranderen zolang je "
                       "de tegel vasthoudt.", 1)
            elif s == "mic":
                uitleg("Dempt de microfoon van deze computer. Een rode streep laat zien "
                       "dat hij uit staat.", 0)
            elif s == "open":
                ttk.Entry(detail, textvariable=open_var).grid(row=0, column=0, sticky=tk.EW)
                ttk.Button(detail, text="Bladeren…",
                           command=lambda: self._kies_programma(open_var, venster)).grid(
                    row=0, column=1, padx=(4, 0))
                uitleg("Een programma, map of website, bijvoorbeeld spotify of "
                       "https://youtube.com.", 1)
            proberen_knop.config(state=tk.NORMAL if s in ("mic", "open") else tk.DISABLED)
            met_pictogram = s in ("media", "mic", "open") and pictogrammen is not None
            pictogram_vink.config(state=tk.NORMAL if met_pictogram else tk.DISABLED)
            pictogram_knop.config(state=tk.NORMAL if met_pictogram else tk.DISABLED)

        def bouw_actie():
            s = gekozen_soort()
            if s == "geen":
                return ""
            if s == "toetsen":
                tekst = toets_var.get().strip()
                if not tekst:
                    raise ValueError("Vul een toetscombinatie in, bijv. ctrl+c.")
                return tekst
            if s == "media":
                return next(c for c, n, _ in MEDIA if n == media_var.get())
            if s == "mic":
                return "mic"
            doel = open_var.get().strip()
            if not doel:
                raise ValueError("Vul een programma, map of website in.")
            return "open:" + doel

        def label_suggestie(nieuwe_actie):
            s, w = soort_van(nieuwe_actie)
            if s == "media":
                return next(kort for c, _, kort in MEDIA if c == w)
            if s == "mic":
                return "Microfoon"
            if s == "open":
                return _programmanaam(w)
            return w

        def opslaan():
            if not self.verbinding:
                messagebox.showinfo("Niet verbonden", "De streamdeck hangt niet aan deze computer.",
                                    parent=venster)
                return
            if self.upload_bezig:
                messagebox.showinfo("Even wachten", "Er loopt nog een upload.", parent=venster)
                return
            try:
                nieuwe_actie = bouw_actie()
            except ValueError as e:
                messagebox.showerror("Opslaan", str(e), parent=venster)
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
                messagebox.showerror("Opslaan mislukt", str(e), parent=venster)
                return
            except Exception as e:
                self._fout("Opslaan mislukt", e, venster)
                return
            # Pas ná "OK SET" van de firmware lokaal bijwerken.
            self.tegels[i] = (nieuw_label, nieuwe_actie)
            self._bewaar_lokaal(lambda o: o.zet_tegel(i, nieuw_label, nieuwe_actie))
            if kleur_anders:
                self.kleuren[i] = nieuwe_kleur
                self._bewaar_lokaal(lambda o: o.zet_kleur(i, nieuwe_kleur))
            self.teken_tegels()
            self._status(f"Tegel {i + 1} opgeslagen.")
            self.bewaker.reset()
            venster.destroy()
            if (pictogram_var.get() and pictogrammen is not None
                    and gekozen_soort() in ("media", "mic", "open")):
                self._upload_pictogram(i, nieuwe_actie)

        def pictogram_nu():
            try:
                nieuwe_actie = bouw_actie()
            except ValueError as e:
                messagebox.showerror("Pictogram", str(e), parent=venster)
                return
            self._upload_pictogram(i, nieuwe_actie, venster)

        def proberen():
            try:
                nieuwe_actie = bouw_actie()
            except ValueError as e:
                messagebox.showerror("Proberen", str(e), parent=venster)
                return
            self._status(f"Tegel {i + 1}: proberen…")
            self.uitvoerder.voeg_toe(i, nieuwe_actie)

        beeld = ttk.LabelFrame(frame, text="Plaatje op de tegel", padding=8)
        beeld.grid(row=3, column=0, columnspan=2, sticky=tk.EW, pady=(0, 8))
        ttk.Button(beeld, text="Plaatje kiezen…",
                   command=lambda: self.laad_beeld(i, venster)).pack(side=tk.LEFT)
        ttk.Button(beeld, text="Emoji…",
                   command=lambda: self.kies_emoji(i, venster)).pack(side=tk.LEFT, padx=4)
        ttk.Button(beeld, text="Wissen",
                   command=lambda: self.wis_beeld(i, venster)).pack(side=tk.LEFT)
        pictogram_knop = ttk.Button(beeld, text="Pictogram", command=pictogram_nu)
        pictogram_knop.pack(side=tk.LEFT, padx=(4, 0))
        pictogram_vink = ttk.Checkbutton(
            frame, variable=pictogram_var,
            text="Passend pictogram op de tegel zetten")
        pictogram_vink.grid(row=6, column=0, columnspan=2, sticky=tk.W, pady=(0, 8))
        if self.beelden_aan[i]:
            ttk.Label(frame, text="De tegel toont het plaatje in plaats van de naam en kleur.",
                      style="Klein.TLabel", foreground=self.KLEUR_ZACHT, wraplength=420).grid(row=4, column=0, columnspan=2,
                                                                 sticky=tk.W, pady=(0, 8))

        # Kleur (zichtbaar als de tegel geen plaatje heeft)
        gekozen_kleur = {"waarde": self.kleuren[i] if i < len(self.kleuren) else None}
        kan_kleur = self.verbinding.versie >= tegelopslag.FIRMWARE_KLEUR
        kleurrij = ttk.Frame(frame)
        kleurrij.grid(row=5, column=0, columnspan=2, sticky=tk.EW, pady=(0, 10))
        ttk.Label(kleurrij, text="Kleur").grid(row=0, column=0, sticky=tk.W, padx=(0, 12))
        stalen = ttk.Frame(kleurrij)
        stalen.grid(row=0, column=1, sticky=tk.W)
        kleur_uitleg = ttk.Label(kleurrij, style="Klein.TLabel", foreground=self.KLEUR_ZACHT)
        kleur_uitleg.grid(row=1, column=1, sticky=tk.W, pady=(4, 0))
        staal_lijst = []

        def toon_keuze():
            k = gekozen_kleur["waarde"]
            for staal, hexwaarde in staal_lijst:
                gekozen = k is not None and int(hexwaarde[1:], 16) == k
                staal.config(highlightbackground=self.KLEUR_TEKST if gekozen
                             else self.KLEUR_ACHTERGROND)
            if not kan_kleur:
                kleur_uitleg.config(text="Werk de firmware bij (Updates) om de kleur te kiezen.")
            elif k is None:
                kleur_uitleg.config(text="Standaardkleur")
            else:
                kleur_uitleg.config(text=f"#{k:06X}")

        def kies(k):
            if kan_kleur:
                gekozen_kleur["waarde"] = k
                toon_keuze()

        def eigen_kleur():
            from tkinter import colorchooser
            begin = self.tegelkleur(i) if gekozen_kleur["waarde"] is None \
                else f"#{gekozen_kleur['waarde']:06x}"
            _, hexwaarde = colorchooser.askcolor(color=begin, parent=venster,
                                                 title=f"Kleur van tegel {i + 1}")
            if hexwaarde:
                kies(int(hexwaarde[1:], 16))

        for k, hexwaarde in enumerate(KLEURKEUZE):
            staal = tk.Frame(stalen, width=22, height=22, bg=hexwaarde, highlightthickness=2,
                             highlightbackground=self.KLEUR_ACHTERGROND,
                             cursor="hand2" if kan_kleur else "")
            staal.grid(row=0, column=k, padx=(0, 4))
            staal.bind("<Button-1>", lambda e, h=hexwaarde: kies(int(h[1:], 16)))
            staal_lijst.append((staal, hexwaarde))
        eigen_knop = ttk.Button(stalen, text="Eigen…", command=eigen_kleur,
                                state=tk.NORMAL if kan_kleur else tk.DISABLED)
        eigen_knop.grid(row=0, column=len(KLEURKEUZE), padx=(6, 4))
        ttk.Button(stalen, text="Standaard", command=lambda: kies(None),
                   state=tk.NORMAL if kan_kleur else tk.DISABLED).grid(
            row=0, column=len(KLEURKEUZE) + 1)
        toon_keuze()

        knoppen = ttk.Frame(frame)
        knoppen.grid(row=7, column=0, columnspan=2, sticky=tk.EW)
        proberen_knop = ttk.Button(knoppen, text="Proberen", command=proberen)
        proberen_knop.pack(side=tk.LEFT)
        ttk.Button(knoppen, text="Annuleren", command=venster.destroy).pack(side=tk.RIGHT)
        ttk.Button(knoppen, text="Opslaan", command=opslaan,
                   style=self._stijl("Accent.TButton", "TButton")).pack(side=tk.RIGHT, padx=(0, 8))

        soort_var.trace_add("write", bouw_detail)
        bouw_detail()

    def _kies_programma(self, doel_var, ouder):
        if os.name == "nt":
            soorten = [("Programma's", "*.exe *.lnk *.bat *.cmd"), ("Alles", "*.*")]
        else:
            soorten = [("Alles", "*")]
        start = "/Applications" if sys.platform == "darwin" else None
        pad = filedialog.askopenfilename(parent=ouder, title="Programma of bestand kiezen",
                                         filetypes=soorten, initialdir=start)
        if pad:
            doel_var.set(os.path.normpath(pad))

    # -------------------------------------------------------------- beelden --
    def _upload_pictogram(self, i, actie, venster=None):
        if pictogrammen is None:
            messagebox.showerror("Pictogram", GEEN_PILLOW, parent=venster or self)
            return
        grootte = self.geometrie[2]

        def maak():
            beeld = pictogrammen.pictogram_voor_actie(actie, grootte)
            if beeld is None:
                raise BeeldFout("Bij deze actie hoort geen pictogram; kies een emoji of plaatje.")
            return beeld_naar_bgr(beeld)
        self._upload(i, None, "pictogram", venster, maak=maak)

    def _upload(self, i, bgr, wat, venster=None, maak=None):
        if not self.verbinding:
            messagebox.showinfo("Niet verbonden", "De streamdeck hangt niet aan deze computer.",
                                parent=venster or self)
            return
        if self.upload_bezig:
            messagebox.showinfo("Even wachten", "Er loopt al een upload.", parent=venster or self)
            return
        verbinding = self.verbinding
        self.upload_bezig = True
        self._status(f"Tegel {i + 1}: {wat} uploaden…")

        def klaar(fout=None, data=None):
            self.upload_bezig = False
            if fout is not None:
                self._fout("Upload mislukt", fout)
                return
            self.beelden_aan[i] = True
            if data is not None and i < len(self.beeld_data):
                self.beeld_data[i] = bytes(data)
            self._bewaar_lokaal(lambda o: o.zet_beeld(i, data))
            self.teken_tegels()
            self._status(f"Tegel {i + 1}: {wat} staat op de streamdeck.")

        def draai():
            try:
                data = bgr if bgr is not None else maak()   # bijv. programma-icoon zoeken
                verbinding.upload_beeld(
                    i, data, vordering_cb=lambda pct: self.op_ui(
                        lambda: self._status(f"Tegel {i + 1}: {wat} uploaden… {pct}%")))
            except Exception as e:
                self.op_ui(lambda e=e: klaar(e))
                return
            self.op_ui(lambda: klaar(None, data))

        threading.Thread(target=draai, daemon=True).start()

    def laad_beeld(self, i, venster=None):
        if heeft_pillow():
            soorten = [("Afbeeldingen", "*.png *.jpg *.jpeg *.gif *.webp *.bmp"), ("Alles", "*.*")]
        else:
            soorten = [("PNG-afbeeldingen", "*.png"), ("Alles", "*.*")]
        pad = filedialog.askopenfilename(parent=venster or self,
                                         title=f"Plaatje voor tegel {i + 1}", filetypes=soorten)
        if not pad:
            return
        sb, sh, tb, th = self.geometrie
        try:
            bgr = maak_tegelbgr(pad, tb, th)
        except BeeldFout as e:
            messagebox.showerror("Plaatje", str(e), parent=venster or self)
            return
        except Exception as e:
            messagebox.showerror("Plaatje", f"Kan niet verwerkt worden: {e}", parent=venster or self)
            return
        if venster is not None:
            venster.destroy()
        self._upload(i, bgr, "plaatje")

    def kies_emoji(self, i, ouder=None):
        if not heeft_pillow():
            messagebox.showerror("Emoji", GEEN_PILLOW, parent=ouder or self)
            return
        tb = self.geometrie[2]
        d, frame = self._nieuw_venster(f"Emoji voor tegel {i + 1}", ouder)
        d._plaatjes = []                     # Tk vergeet plaatjes zonder referentie

        def gebruik(emoji):
            emoji = normaliseer_emoji(emoji)
            try:
                bgr = maak_emoji_bgr(emoji, tb)
            except BeeldFout as e:
                messagebox.showerror("Emoji", str(e), parent=d)
                return
            d.destroy()
            if ouder is not None and ouder.winfo_exists():
                ouder.destroy()
            self._upload(i, bgr, f"emoji {emoji}")

        def foto(emoji, grootte):
            beeld = maak_emoji_beeld(emoji, grootte, vulling=0.9)
            ph = tk.PhotoImage(data=base64.b64encode(png_bytes(beeld)).decode("ascii"))
            d._plaatjes.append(ph)
            return ph

        ttk.Label(frame, text="Kies een emoji:").grid(row=0, column=0, columnspan=10, sticky=tk.W)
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
            kiezer = "Windows-toets + ."
        elif sys.platform == "darwin":
            kiezer = "Ctrl + Cmd + Spatie"
        else:
            kiezer = "de emojikiezer van je bureaublad (KDE: Meta + .)"
        ttk.Label(frame, text=f"Of typ/plak een andere emoji (emojikiezer: {kiezer}):",
                  wraplength=440).grid(row=rij, column=0, columnspan=10, sticky=tk.W, pady=(10, 2))
        eigen_var = tk.StringVar()
        invoer = ttk.Entry(frame, textvariable=eigen_var, width=16, font=("TkDefaultFont", 14))
        invoer.grid(row=rij + 1, column=0, columnspan=5, sticky=tk.W)
        # Met een (leeg) plaatje erin zijn width/height in pixels i.p.v. tekstregels.
        leeg = tk.PhotoImage(width=48, height=48)
        d._plaatjes.append(leeg)
        voorbeeld = tk.Label(frame, bg="black", image=leeg, width=48, height=48)
        voorbeeld.grid(row=rij + 1, column=5, columnspan=2)
        ttk.Button(frame, text="Gebruiken", command=lambda: gebruik(eigen_var.get())).grid(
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

    def wis_beeld(self, i, venster=None):
        if not self.verbinding:
            return
        if self.upload_bezig:
            messagebox.showinfo("Even wachten", "Er loopt nog een upload.", parent=venster or self)
            return
        try:
            self.verbinding.verwijder_beeld(i)
        except Exception as e:
            self._fout("Plaatje wissen", e, venster)
            return
        self.beelden_aan[i] = False
        if i < len(self.beeld_data):
            self.beeld_data[i] = None
        self._bewaar_lokaal(lambda o: o.wis_beeld(i))
        self.teken_tegels()
        self._status(f"Tegel {i + 1}: plaatje gewist.")
        if venster is not None:
            venster.destroy()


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

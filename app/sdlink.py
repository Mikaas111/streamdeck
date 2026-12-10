#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
USB-CDC-kanaal naar de streamdeck-firmware — zonder drivers.

Protocol (kolongescheiden, \\n-gewapend; firmware println't CRLF):
  HELLO                -> OK STREAMDECK <versie>   (2 = media- en app-acties)
  AGENT:<win|mac|linux> -> OK AGENT; daarna stuurt de firmware ongevraagd
                          RUN:<i>:<actie> zodra een app-tegel ingedrukt wordt
  TEST:<i>             -> RUN:<i>:<actie> + OK TEST:<i> (alleen app-tegels)
  STAAT:<i>:<0|1>      -> rode streep over tegel i (1 = gedempt), OK STAAT:<i>
  BALK:<0|1>           -> niveaubalken aan/uit, OK BALK:<0|1> (of ERR:GEEN_RUIMTE)
  NIV:<mic>:<spk>      -> activiteit (100 rood, 0 stil, -1 niet gemeten), zonder antwoord
  VOL:<pct>:<gedempt>  -> volumestand naast de speaker, zonder antwoord
  TITEL:<titel>\t<artiest> -> wat er nu speelt (leeg = niets), zonder antwoord
  KLEUR:<r>:<g>:<b>    -> Spotify-modus: kleur van het achtergrondverloop
  POS:<ms>:<duur>:<0|1>:<live> -> Spotify-modus: positie, duur, of het speelt, livestream
  GROOT:<bytes>        -> Spotify-modus: grote hoes, blokken als IMG
  (ongevraagd) MODUS:1:<maat> / MODUS:0 -> Spotify-modus aan/uit op de streamdeck
  (ongevraagd) SPRING:<ms> -> gebruiker veegde op de tijdlijn
  (ongevraagd) GEDRUKT:<i> -> mediategel i ingedrukt (status opnieuw bekijken)
  LIST                 -> T:<i>:<label>:<actie> per tegel, dan OK LIST
  SET:<i>:<label>:<actie> -> OK SET:<i>        (label mag geen ':' hebben,
                          label en actie mogen leeg zijn)
                          of ERR:ONGELDIGE_SET / ERR:TE_LANG / ERR:ONGELDIGE_ACTIE
  CAL                  -> OK CAL (app dwingt kalibratie af)
  GEO                  -> OK GEO:<schermB>:<schermH>:<tegelB>:<tegelH>
  IMGQ:<i>             -> IMG:<i>:0 of IMG:<i>:1
  IMGD:<i>             -> OK IMGD:<i>
  IMGH                 -> IMGH:<crc>:<crc>:... (firmware 9; '-' = geen plaatje)
  IMGR:<i>             -> IMGR:<i>:<bytes>, D:<base64>-regels, OK IMGR:<i> (firmware 9)
  LICHT:<0|1>          -> OK LICHT:<0|1> (firmware 10): 0 = app laadt (laadscherm);
                          1 = alles staat erop
  TKLEUR:<i>:<rrggbb|-> -> OK TKLEUR:<i> (firmware 12): eigen kleur van tegel i, '-' = standaard
  TKLEUREN             -> TKLEUREN:<rrggbb|->:... (firmware 12)
  IMG:<i>:<bytes>      -> OK IMG, daarna per kadens een 'AK'-regel; einde
                          'OK IMG DONE:<i>'. Sturen van bytes: <=512 per
                          blok en wachten op de AK vóór het volgende blok.

Belangrijk: tijdens een beeldupload beschouwt de firmware élke binnenkomende
byte als beelddata. Daarom loopt elk commando onder één slot (self._slot):
er gaat nooit een commando over de draad terwijl een upload bezig is.
"""

import base64
import glob
import os
import queue
import re
import sys
import threading
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover - afhankelijk van omgeving
    print("pyserial is nodig: pip install pyserial", file=sys.stderr)
    raise

VID = 0x303A          # Espressif (TinyUSB) vendor-ID van de streamdeck
PID = 0x1001          # product-ID "StreamDeck"
KADENSGROOTTE = 512   # bytes beeld per blok; moet met firmware matchen
MAX_LABEL = 23        # firmware: char label[24]
MAX_ACTIE = 95        # firmware: char actionText[96]

FOUTTEKSTEN = {
    "ERR:ONGELDIGE_SET": "The streamdeck did not understand the SET command.",
    "ERR:TE_LANG": f"The name (max {MAX_LABEL}) or action (max {MAX_ACTIE} characters) is too long.",
    "ERR:ONGELDIGE_ACTIE": ("The streamdeck does not know this action. Keys: for example ctrl, "
                            "shift, alt, win/cmd, mod, enter, esc, tab, delete, home, "
                            "up/down/left/right, F1..F12 or a single letter/digit, joined with "
                            "'+'. Or: volup, voldown, mute, playpause, next, prev, stop, mic, "
                            "open:<app>."),
    "ERR:GEEN_APPACTIE": "This tile has no app action (mic or open:…).",
    "ERR:GEEN_APP": "The streamdeck sees no connected app.",
    "ERR:GEEN_PROFIEL": "That computer is not (or no longer) on the streamdeck.",
    "ERR:ONGELDIGE_ID": "The streamdeck refused the computer ID of this app.",
    "ERR:ONGELDIGE_STAAT": "The streamdeck did not understand the status message.",
    "ERR:GEEN_RUIMTE": "There is no free space on the screen for the strip.",
    "ERR:ONGELDIGE_KLEUR": "The streamdeck did not understand the tile color.",
    "ERR:ONBEKEND": "The firmware does not know this command (old firmware?).",
}


class FirmwareFout(RuntimeError):
    """De firmware antwoordde met een ERR:-regel."""

    def __init__(self, regel):
        self.regel = regel
        super().__init__(FOUTTEKSTEN.get(regel, f"firmware error: {regel}"))


class VerbindingWeg(RuntimeError):
    """De seriële poort is weg (kabel eruit, firmware herstart, ...)."""


def vind_poorten():
    """Alle poorten die een streamdeck kunnen zijn, beste eerst.

    Alleen Espressif-apparaten: de USB-serieelchip op het devboard (CH34x,
    VID 1a86) verschijnt hier óók als /dev/ttyACM* maar praat niet het
    protocol; die nooit kiezen.
    """
    gevonden = []
    for poort in list_ports.comports():
        if poort.vid != VID:
            continue
        naam = (poort.product or "") + " " + (poort.description or "")
        # De ESP32-bootloader (tijdens flashen) heeft dezelfde VID/PID maar
        # heet "USB JTAG/serial debug unit": nooit openen, dat verstoort esptool.
        if "JTAG" in naam.upper():
            continue
        rang = 0 if (poort.pid == PID and "StreamDeck" in naam) else 1
        gevonden.append((rang, poort.device))
    gevonden.sort()
    poorten = [p for _, p in gevonden]
    # Linux-fallback: by-id-links (list_ports kan in containers leeg zijn)
    for pad in sorted(glob.glob("/dev/serial/by-id/*StreamDeck*")):
        echt = os.path.realpath(pad)
        if echt not in poorten:
            poorten.append(echt)
    return poorten


def poort_vingerafdruk():
    """Goedkope momentopname van de seriële poorten (geen USB-details). Als die
    verandert, is er iets ingeprikt of weggehaald en loont vind_poorten().
    None = niet te bepalen: dan gewoon elke keer volledig zoeken."""
    try:
        if sys.platform.startswith("linux"):
            if os.path.isdir("/dev/serial/by-id"):
                return tuple(sorted(os.listdir("/dev/serial/by-id")))
            return tuple(sorted(glob.glob("/dev/ttyACM*")))
        if sys.platform == "darwin":
            return tuple(sorted(glob.glob("/dev/cu.usbmodem*")))
        if os.name == "nt":
            import winreg
            uit = []
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as k:
                    i = 0
                    while True:
                        try:
                            naam, waarde, _ = winreg.EnumValue(k, i)
                        except OSError:
                            break
                        uit.append(f"{naam}={waarde}")
                        i += 1
            except FileNotFoundError:
                pass                         # nog helemaal geen seriële poorten
            return tuple(sorted(uit))
    except OSError:
        pass
    return None


def vind_poort():
    """Beste streamdeck-poort of None."""
    poorten = vind_poorten()
    return poorten[0] if poorten else None


class StreamDeckLink:
    """Één CDC-verbinding met request/response en kadens-uploads."""

    def __init__(self, poort, baudrate=115200, bij_actie=None, bij_druk=None, bij_weg=None,
                 bij_event=None):
        """bij_actie(index, actietekst): aangeroepen (vanuit de leesdraad) als
        de firmware een RUN-regel stuurt, d.w.z. een app-tegel is ingedrukt.
        bij_weg(): de verbinding is weggevallen (kabel eruit, KVM omgeschakeld)."""
        self.poort = poort
        self.bij_actie = bij_actie
        self.bij_druk = bij_druk             # bij_druk(index): mediategel ingedrukt
        self.bij_weg = bij_weg
        self.bij_event = bij_event           # bij_event(regel): MODUS:/SPRING: van de streamdeck
        self.versie = 0                      # firmwareversie uit HELLO
        try:
            # exclusive: als iets anders (seriële monitor van CLion/PlatformIO)
            # de poort open heeft, faal meteen i.p.v. om antwoorden te vechten.
            # timeout = hoe lang één read() maximaal wacht. read() komt meteen
            # terug zodra er data is, dus een lange timeout kost geen snelheid,
            # alleen minder wakker worden (CPU) als er niets gebeurt.
            self.ser = serial.Serial(poort, baudrate, timeout=2.0, write_timeout=5,
                                     exclusive=True)
        except serial.SerialException as e:
            tekst = str(e)
            if "busy" in tekst.lower() or "lock" in tekst.lower() or "Errno 16" in tekst or "Errno 11" in tekst:
                raise VerbindingWeg(
                    f"{poort} is already in use by another program (for example a serial "
                    "monitor in CLion/PlatformIO). Close that first.") from e
            raise VerbindingWeg(f"cannot open {poort}: {tekst}") from e
        self.regels = queue.Queue()          # ('regel'|'fout', tekst) uit reader-thread
        self.stopper = threading.Event()
        self.weg = False                     # True zodra de poort onbruikbaar is
        self._slot = threading.RLock()       # één transactie tegelijk
        self.lezer = threading.Thread(target=self._leeslus, daemon=True)
        self.lezer.start()

    def sluit(self):
        self.stopper.set()
        try:
            self.ser.cancel_read()           # wachtende read() meteen laten stoppen
        except Exception:
            pass
        try:
            self.ser.close()
        except Exception:
            pass

    # -----------------------------------------------------------------lezer--
    def _leeslus(self):
        buf = bytearray()
        while not self.stopper.is_set():
            try:
                stuk = self.ser.read(self.ser.in_waiting or 1)
            except Exception as e:
                if not self.stopper.is_set():
                    self.weg = True
                    self.regels.put(("fout", str(e)))
                    if self.bij_weg:
                        try:
                            self.bij_weg()
                        except Exception:
                            pass
                return
            if not stuk:
                continue
            buf += stuk
            # Alleen complete regels doorgeven; een halve regel blijft staan
            # tot de rest binnen is (readline() gaf bij een timeout halve regels).
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    break
                tekst = buf[:nl].decode("utf-8", "replace").strip("\r\n")
                del buf[:nl + 1]
                if not tekst:
                    continue
                # Ongevraagde tegelindrukken gaan niet in de antwoordwachtrij:
                # ze kunnen op elk moment komen, ook midden in een commando.
                m = re.match(r"^RUN:(\d+):(.*)$", tekst)
                if m:
                    if self.bij_actie:
                        try:
                            self.bij_actie(int(m.group(1)), m.group(2))
                        except Exception:
                            pass
                    continue
                if tekst.startswith(("MODUS:", "SPRING:")):
                    if self.bij_event:
                        try:
                            self.bij_event(tekst)
                        except Exception:
                            pass
                    continue
                m = re.match(r"^GEDRUKT:(\d+)$", tekst)
                if m:
                    if self.bij_druk:
                        try:
                            self.bij_druk(int(m.group(1)))
                        except Exception:
                            pass
                    continue
                self.regels.put(("regel", tekst))

    def leeg_wachtrij(self):
        """Gooi alles weg wat nog in de wachtrij staat (oude ruis vóór commando's)."""
        while True:
            try:
                self.regels.get_nowait()
            except queue.Empty:
                break

    def wacht_op_regel(self, filter_fn=None, timeout=6.0):
        """Wacht op een firmware-regel waarvoor filter_fn True geeft.

        ERR:-regels geven een FirmwareFout; overige regels (logs zoals
        "Streamdeck klaar", late antwoorden) worden overgeslagen.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                soort, waarde = self.regels.get(timeout=min(0.5, max(0.01, deadline - time.time())))
            except queue.Empty:
                continue
            if soort == "fout":
                raise VerbindingWeg(f"connection to the streamdeck lost: {waarde}")
            if waarde.startswith("ERR:"):
                raise FirmwareFout(waarde)
            if filter_fn is None or filter_fn(waarde):
                return waarde
        raise TimeoutError(f"no answer from the streamdeck within {timeout:.0f}s")

    def _schrijf(self, data):
        if self.weg:
            raise VerbindingWeg("the connection to the streamdeck was lost")
        try:
            self.ser.write(data)
            self.ser.flush()
        except Exception as e:
            self.weg = True
            raise VerbindingWeg(f"sending failed: {e}") from e

    def stuur(self, commando, verwacht, timeout=6.0):
        """Stuur één regel en wacht op het antwoord dat met `verwacht` begint."""
        with self._slot:
            self.leeg_wachtrij()
            self._schrijf(commando.encode("ascii") + b"\n")
            return self.wacht_op_regel(lambda r: r.startswith(verwacht), timeout)

    # ------------------------------------------------------------ commando's --
    def begroet(self, pogingen=3, timeout=2.0):
        """HELLO met herhaling: vlak na het insteken/herstarten is de firmware
        soms nog bezig met opstarten of een scherm hertekenen."""
        laatste_fout = None
        for _ in range(pogingen):
            try:
                with self._slot:
                    # Losse '\n' sluit een eventuele halve regel in de firmware af
                    # (die wordt dan als leeg genegeerd of geeft ERR:ONBEKEND).
                    self._schrijf(b"\n")
                    time.sleep(0.05)
                    ant = self.stuur("HELLO", "OK STREAMDECK", timeout)
                    m = re.search(r"(\d+)\s*$", ant)
                    self.versie = int(m.group(1)) if m else 1
                    return ant
            except (TimeoutError, FirmwareFout) as e:
                laatste_fout = e
        raise RuntimeError(f"no streamdeck answering on {self.poort} ({laatste_fout}). "
                           "Is the calibration screen open?")

    def meld_aan(self, os_naam, computer_id=None, computer_naam=None, timeout=15.0):
        """Meld deze app aan als ontvanger van app-acties (mic, open:…).

        os_naam: 'win', 'mac' of 'linux' — bepaalt ook wat 'mod' betekent.
        Met computer_id (firmware 3+) krijgt deze computer zijn eigen profiel;
        een nieuwe computer krijgt een kopie van Standaard (dat kan een paar
        seconden duren, vandaar de ruime timeout).

        Geeft (profiel, status) terug; status is '', 'NIEUW' of 'VOL' (al 5
        computers: deze krijgt Standaard). Oude firmware: (0, 'OUD').
        """
        if self.versie < 2:
            return 0, "OUD"                  # oude firmware kent AGENT niet
        cmd = f"AGENT:{os_naam}"
        if self.versie >= 3 and computer_id:
            naam = re.sub(r"[:\r\n]", " ", computer_naam or "").strip()
            while len(naam.encode("utf-8")) > MAX_LABEL:
                naam = naam[:-1]
            cmd += f":{computer_id}:{naam}"
        ant = self.stuur(cmd, "OK AGENT", timeout)
        m = re.match(r"^OK AGENT(?::(\d+)(?::(\w+))?)?$", ant)
        if not m or m.group(1) is None:
            return 0, ""
        return int(m.group(1)), m.group(2) or ""

    def zet_staat(self, index, gedempt, timeout=3.0):
        """Rode streep over tegel `index` (gedempt) of niet. Firmware 4+."""
        if self.versie < 4:
            return False
        self.stuur(f"STAAT:{index}:{1 if gedempt else 0}", f"OK STAAT:{index}", timeout)
        return True

    def zet_balk(self, aan, soorten="MS", timeout=5.0):
        """Niveaubalken aan/uit (firmware 5+). soorten: per rij (boven, onder)
        'M' microfoon, 'S' speakers, '-' niets (firmware 6+).
        Geeft de maat van de albumhoes terug (0 = geen hoes mogelijk), of None
        als er geen ruimte is op het scherm."""
        if self.versie < 5:
            return None
        cmd = f"BALK:{1 if aan else 0}"
        if aan and self.versie >= 6:
            cmd += f":{soorten}"
        try:
            ant = self.stuur(cmd, "OK BALK", timeout)
        except FirmwareFout as e:
            if e.regel == "ERR:GEEN_RUIMTE":
                return None
            raise
        m = re.match(r"^OK BALK:1:(\d+)$", ant)
        return int(m.group(1)) if m else 0

    def stuur_los(self, regel, timeout=5.0):
        """Een regel zonder antwoord (NIV, VOL, TITEL). Wacht netjes tot een
        lopend commando of upload klaar is, zodat de regel er nooit midden in
        terechtkomt."""
        if self.weg or not self._slot.acquire(timeout=timeout):
            return False
        try:
            self._schrijf(regel.encode("utf-8") + b"\n")
            return True
        finally:
            self._slot.release()

    def stuur_activiteit(self, mic, spk):
        """Pictogrammen: 100 = rood (activiteit), 0 = stil, -1 = niet gemeten."""
        return self.stuur_los(f"NIV:{mic}:{spk}")

    def stuur_volume(self, procent, gedempt):
        return self.stuur_los(f"VOL:{int(procent)}:{1 if gedempt else 0}")

    def stuur_titel(self, titel, artiest):
        """Wat er nu speelt (leeg = niets). Ingekort op tekens, niet op bytes."""
        def schoon(t):
            t = re.sub(r"[\r\n\t]+", " ", t or "").strip()
            while len(t.encode("utf-8")) > 120:
                t = t[:-1]
            return t
        return self.stuur_los(f"TITEL:{schoon(titel)}\t{schoon(artiest)}")

    def upload_hoes(self, bgr, timeout=8.0):
        """Albumhoes (hoesmaat x hoesmaat BGR) naar de streamdeck (firmware 6+).
        Komt alleen in het werkgeheugen: slijt het flashgeheugen niet."""
        self._blok_upload(f"HOES:{len(bgr)}", "OK HOES", "OK HOES DONE", bgr, None, timeout)

    def hoes_weg(self, timeout=3.0):
        self.stuur("HOES:0", "OK HOES:0", timeout)

    # ---- Spotify-modus (firmware 8+) ----
    def upload_groot(self, bgr, timeout=8.0):
        """Grote albumhoes voor de Spotify-modus (alleen in het werkgeheugen)."""
        self._blok_upload(f"GROOT:{len(bgr)}", "OK GROOT", "OK GROOT DONE", bgr, None, timeout)

    def open_spotify(self, aan=True, timeout=5.0):
        """Spotify-modus openen/sluiten op de streamdeck (zoals het vak/de terugknop)."""
        self.stuur(f"MODUS:{1 if aan else 0}", "OK MODUS", timeout)

    def groot_weg(self, timeout=3.0):
        """Spotify-modus: dit nummer heeft geen hoes (noot-vlak tonen)."""
        self.stuur("GROOT:0", "OK GROOT:0", timeout)

    def stuur_kleur(self, r, g, b):
        return self.stuur_los(f"KLEUR:{int(r)}:{int(g)}:{int(b)}")

    def stuur_pos(self, pos_ms, duur_ms, speelt, live=False):
        return self.stuur_los(f"POS:{max(0, int(pos_ms))}:{max(0, int(duur_ms))}:"
                              f"{1 if speelt else 0}:{1 if live else 0}")

    def profielen(self, timeout=6.0):
        """[(nummer, naam, actief)] — 0 is Standaard (computers zonder app)."""
        with self._slot:
            self.leeg_wachtrij()
            self._schrijf(b"PROFIELEN\n")
            uit = []
            deadline = time.time() + timeout
            while True:
                regel = self.wacht_op_regel(
                    lambda r: r.startswith("P:") or r.startswith("OK PROFIELEN"),
                    max(0.1, deadline - time.time()))
                if regel.startswith("OK PROFIELEN"):
                    return uit
                m = re.match(r"^P:(\d+):([01]):(.*)$", regel)
                if m:
                    uit.append((int(m.group(1)), m.group(3), m.group(2) == "1"))

    def kies_profiel(self, nummer, timeout=8.0):
        """Dit profiel tonen op de streamdeck; LIST/SET/IMG werken er daarna op."""
        self.stuur(f"PROFIEL:{nummer}", f"OK PROFIEL:{nummer}", timeout)

    def verwijder_profiel(self, nummer, timeout=8.0):
        """Profiel van een computer wissen (tegels en plaatjes)."""
        self.stuur(f"PROFIELWEG:{nummer}", f"OK PROFIELWEG:{nummer}", timeout)

    def test_actie(self, index, timeout=3.0):
        """Laat de firmware de app-actie van tegel `index` doorsturen alsof
        erop getikt is (alleen app-tegels, dus nooit toetsaanslagen)."""
        self.stuur(f"TEST:{index}", f"OK TEST:{index}", timeout)

    def lijst(self, timeout=8.0):
        """Geef {index: (label, actie)} terug."""
        with self._slot:
            self.leeg_wachtrij()
            self._schrijf(b"LIST\n")
            tegels = {}
            deadline = time.time() + timeout
            while True:
                regel = self.wacht_op_regel(
                    lambda r: r.startswith("T:") or r.startswith("OK LIST"),
                    max(0.1, deadline - time.time()))
                if regel.startswith("OK LIST"):
                    return tegels
                m = re.match(r"^T:(\d+):(.*)$", regel)
                if m:
                    label_actie = m.group(2).split(":", 1)   # label heeft nooit ':'
                    if len(label_actie) == 2:
                        tegels[int(m.group(1))] = (label_actie[0], label_actie[1])

    def zetsel(self, index, label, actie, timeout=6.0):
        if ":" in label:
            raise ValueError("a tile name cannot contain a colon")
        if len(label.encode("utf-8")) > MAX_LABEL:
            raise ValueError(f"the name is too long (max {MAX_LABEL} characters)")
        if len(actie.encode("utf-8")) > MAX_ACTIE:
            raise ValueError(f"the action is too long (max {MAX_ACTIE} characters)")
        if "\n" in label + actie or "\r" in label + actie:
            raise ValueError("the name and action cannot contain line breaks")
        # SET hertekent alle tegels (met beelden ~1 s): ruime timeout.
        self.stuur(f"SET:{index}:{label}:{actie}", f"OK SET:{index}", timeout)
        return True

    def kalibreer(self, timeout=6.0):
        self.stuur("CAL", "OK CAL", timeout)   # firmware gaat naar kalibratiescherm

    def geometrie(self, timeout=6.0):
        """(schermB, schermH, tegelB, tegelH, kolommen, rijen, afstand).

        Nieuwe firmware: "OK GEO:w:h:tw:th:kol:rij:afstand"; oude firmware
        stuurt alleen de eerste vier (toen altijd 4x2, afstand 6).
        """
        ant = self.stuur("GEO", "OK GEO:", timeout)
        m = re.match(r"^OK GEO:(\d+):(\d+):(\d+):(\d+)(?::(\d+):(\d+):(\d+))?$", ant)
        if not m:
            raise RuntimeError(f"invalid geometry: {ant!r}")
        sb, sh, tb, th = (int(g) for g in m.groups()[:4])
        if m.group(5):
            kol, rij, afstand = int(m.group(5)), int(m.group(6)), int(m.group(7))
        else:
            kol, rij, afstand = 4, 2, 6
        return sb, sh, tb, th, kol, rij, afstand

    def beeld_bestaat(self, index, timeout=4.0):
        ant = self.stuur(f"IMGQ:{index}", f"IMG:{index}:", timeout)
        return ant.endswith(":1")

    def licht(self, aan, timeout=3.0):
        """Firmware 10+: backlight. False = 'ik laad nog' (scherm blijft donker),
        True = alles staat erop."""
        self.stuur(f"LICHT:{1 if aan else 0}", "OK LICHT", timeout)

    def tegelkleuren(self, timeout=4.0):
        """Firmware 12+: {index: 0xRRGGBB of None (standaardkleur)}."""
        ant = self.stuur("TKLEUREN", "TKLEUREN:", timeout)
        return {i: (None if d == "-" else int(d, 16))
                for i, d in enumerate(ant.split(":")[1:])}

    def zet_tegelkleur(self, index, kleur, timeout=4.0):
        """Firmware 12+: eigen achtergrondkleur (0xRRGGBB) of None = standaard."""
        waarde = "-" if kleur is None else f"{int(kleur) & 0xFFFFFF:06x}"
        self.stuur(f"TKLEUR:{index}:{waarde}", f"OK TKLEUR:{index}", timeout)

    def beeld_sommen(self, timeout=6.0):
        """Firmware 9+: {index: crc32 of None} van de plaatjes in het actieve profiel."""
        ant = self.stuur("IMGH", "IMGH:", timeout)
        delen = ant.split(":")[1:]
        return {i: (None if d == "-" else int(d, 16)) for i, d in enumerate(delen)}

    def lees_beeld(self, index, timeout=8.0):
        """Firmware 9+: ruwe BGR-pixels van tegel `index` terug, of None."""
        with self._slot:
            kop = self.stuur(f"IMGR:{index}", f"IMGR:{index}:", timeout)
            grootte = int(kop.rsplit(":", 1)[1])
            if grootte == 0:
                return None
            stukken = []
            klaar = f"OK IMGR:{index}"
            while True:
                regel = self.wacht_op_regel(lambda r: r.startswith("D:") or r == klaar, timeout)
                if regel == klaar:
                    break
                stukken.append(base64.b64decode(regel[2:]))
            data = b"".join(stukken)
            if len(data) != grootte:
                raise RuntimeError(f"image {index}: received {len(data)} of {grootte} bytes")
            return data

    def verwijder_beeld(self, index, timeout=6.0):
        self.stuur(f"IMGD:{index}", f"OK IMGD:{index}", timeout)
        return True

    # ----------------------------------------------------------------- upload --
    def upload_beeld(self, index, bgr_data, vordering_cb=None, kadens_timeout=8.0):
        """Kadens-gegateerde upload van ruwe BGR-pixels voor tegel `index`."""
        self._blok_upload(f"IMG:{index}:{len(bgr_data)}", "OK IMG", f"OK IMG DONE:{index}",
                          bgr_data, vordering_cb, kadens_timeout)

    def _blok_upload(self, start_cmd, start_ok, klaar, bgr_data, vordering_cb, kadens_timeout):
        totaal = len(bgr_data)
        if totaal == 0:
            raise ValueError("leeg beeld")

        with self._slot:
            self.stuur(start_cmd, start_ok, kadens_timeout)

            gestuurd = 0
            while gestuurd < totaal:
                blok = bgr_data[gestuurd:gestuurd + KADENSGROOTTE]
                self._schrijf(bytes(blok))
                # Na het laatste blok hertekent de firmware alle tegels vóór
                # 'OK IMG DONE' komt; de timeout dekt dat ruim.
                antwoord = self.wacht_op_regel(lambda r: r == "AK" or r == klaar, kadens_timeout)
                gestuurd += len(blok)
                if vordering_cb:
                    vordering_cb(min(100, int(gestuurd * 100 / totaal)))
                if antwoord == klaar:
                    break
            else:
                # Alles verstuurd maar nog geen DONE gezien (mag niet gebeuren)
                self.wacht_op_regel(lambda r: r == klaar, kadens_timeout)
        return True


if __name__ == "__main__":
    # Droge controle: alleen poort zoeken (hardware vereist voor de rest).
    print("gevonden poorten:", vind_poorten() or "(geen streamdeck aangesloten)")

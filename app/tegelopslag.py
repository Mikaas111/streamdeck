#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lokale kopie van de tegels van deze computer (labels, acties en plaatjes).

Die kopie is de bron van waarheid: sluit je een streamdeck aan (ook een
andere of een nieuwe), dan zet de app daar precies deze tegels op. Zo werken
je tegels meteen, welk deck er ook aan hangt.

- Bestaat er nog geen kopie, dan neemt de app de tegels over van het eerste
  deck waar ze al op staan (firmware 9+, die kan plaatjes teruggeven). Een
  leeg deck wordt nooit overgenomen: dat zou een ander deck leeg maken.
- Elke wijziging in de app (label, actie, plaatje) komt ook in de kopie.
- Bij het verbinden vergelijkt de app goedkoop (LIST + één IMGH-vraag met
  controlesommen) en stuurt alleen wat afwijkt.

Opslag: <opslagmap>/tegels/tegels.json en t<i>.bgr (ruwe BGR-pixels).
"""

import json
import logging
import math
import os
import threading
import zlib

log = logging.getLogger("streamdeck")

FIRMWARE_TERUGLEZEN = 9      # vanaf deze firmware: IMGR/IMGH
FIRMWARE_KLEUR = 12          # vanaf deze firmware: eigen kleur per tegel (TKLEUR)


class TegelOpslag:
    def __init__(self, opslagmap):
        self.map = os.path.join(opslagmap, "tegels")
        self._slot = threading.RLock()
        self.tegels = {}             # index -> (label, actie)
        self.beelden = set()         # indexen met een t<i>.bgr
        self.kleuren = {}            # index -> 0xRRGGBB (alleen eigen kleuren)
        self.bestaat = False
        self._laad()

    # ---------------------------------------------------------------- bestand --
    def _index_pad(self):
        return os.path.join(self.map, "tegels.json")

    def _beeld_pad(self, i):
        return os.path.join(self.map, f"t{i}.bgr")

    def _laad(self):
        try:
            with open(self._index_pad(), encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("lokale tegels onleesbaar (%s); worden opnieuw opgebouwd", e)
            return
        for item in data.get("tegels", []):
            i = int(item["i"])
            self.tegels[i] = (str(item.get("label", "")), str(item.get("actie", "")))
            if item.get("beeld") and os.path.exists(self._beeld_pad(i)):
                self.beelden.add(i)
            if item.get("kleur") is not None:
                self.kleuren[i] = int(item["kleur"])
        self.bestaat = True

    @staticmethod
    def _schrijf_atomair(pad, data):
        tmp = pad + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, pad)         # half geschreven bestanden bestaan nooit

    def _bewaar(self):
        os.makedirs(self.map, exist_ok=True)
        indexen = sorted(set(self.tegels) | self.beelden | set(self.kleuren))
        data = {
            "versie": 1,
            "tegels": [{"i": i, "label": self.tegels.get(i, ("", ""))[0],
                        "actie": self.tegels.get(i, ("", ""))[1],
                        "beeld": i in self.beelden,
                        "kleur": self.kleuren.get(i)} for i in indexen],
        }
        self._schrijf_atomair(self._index_pad(),
                              json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8"))
        self.bestaat = True

    # ---------------------------------------------------------------- lezen --
    def tegel(self, i):
        with self._slot:
            return self.tegels.get(i, ("", ""))

    def kleur(self, i):
        """Eigen kleur (0xRRGGBB) of None = standaardkleur."""
        with self._slot:
            return self.kleuren.get(i)

    def beeld(self, i, maat):
        """BGR-pixels van tegel i op maat×maat (omgeschaald als het deck een
        andere tegelmaat heeft), of None."""
        with self._slot:
            if i not in self.beelden:
                return None
            try:
                with open(self._beeld_pad(i), "rb") as f:
                    data = f.read()
            except OSError as e:
                log.warning("lokaal plaatje %s onleesbaar: %s", i, e)
                return None
        bron = int(round(math.sqrt(len(data) / 3)))
        if bron * bron * 3 != len(data):
            return None
        if bron == maat:
            return data
        try:
            from PIL import Image
        except ImportError:
            return None
        # Kanaalvolgorde maakt voor omschalen niet uit: BGR blijft BGR.
        beeld = Image.frombytes("RGB", (bron, bron), data)
        return beeld.resize((maat, maat), Image.LANCZOS).tobytes()

    # ------------------------------------------------------------- schrijven --
    def zet_tegel(self, i, label, actie):
        with self._slot:
            self.tegels[i] = (label, actie)
            self._bewaar()

    def zet_kleur(self, i, kleur):
        with self._slot:
            if kleur is None:
                self.kleuren.pop(i, None)
            else:
                self.kleuren[i] = int(kleur)
            self._bewaar()

    def zet_beeld(self, i, bgr):
        with self._slot:
            os.makedirs(self.map, exist_ok=True)
            self._schrijf_atomair(self._beeld_pad(i), bytes(bgr))
            self.beelden.add(i)
            self._bewaar()

    def wis_beeld(self, i):
        with self._slot:
            self.beelden.discard(i)
            self._bewaar()
            try:
                os.remove(self._beeld_pad(i))
            except FileNotFoundError:
                pass

    def vervang_alles(self, tegels, beelden, kleuren=None):
        """tegels: {i: (label, actie)}, beelden: {i: bgr-bytes}, kleuren: {i: rgb}."""
        with self._slot:
            os.makedirs(self.map, exist_ok=True)
            for i in list(self.beelden):
                if i not in beelden:
                    try:
                        os.remove(self._beeld_pad(i))
                    except FileNotFoundError:
                        pass
            for i, data in beelden.items():
                self._schrijf_atomair(self._beeld_pad(i), bytes(data))
            self.tegels = dict(tegels)
            self.beelden = set(beelden)
            self.kleuren = {i: k for i, k in (kleuren or {}).items() if k is not None}
            self._bewaar()

    # ------------------------------------------------------------- met deck --
    def neem_over(self, link, aantal, ook_leeg=True):
        """Tegels van het actieve profiel op het deck als lokale kopie bewaren.
        False als dat niet kan (oude firmware) of als het deck leeg is en
        ook_leeg False is."""
        if link.versie < FIRMWARE_TERUGLEZEN:
            return False
        lijst = link.lijst()
        tegels = {i: lijst.get(i, ("", "")) for i in range(aantal)}
        beelden = {}
        for i in range(aantal):
            data = link.lees_beeld(i)
            if data:
                beelden[i] = data
        kleuren = {}
        if link.versie >= FIRMWARE_KLEUR:
            kleuren = {i: k for i, k in link.tegelkleuren().items() if k is not None and i < aantal}
        if (not ook_leeg and not beelden and not kleuren
                and not any(l or a for l, a in tegels.values())):
            return False
        self.vervang_alles(tegels, beelden, kleuren)
        log.info("tegels van de streamdeck lokaal bewaard (%d plaatjes)", len(beelden))
        return True


def synchroniseer(link, opslag, status=lambda tekst: None):
    """Na de aanmelding: deck en lokale kopie gelijktrekken. Draait in de
    verbindingsthread. Geeft een korte melding terug, of None als er niets
    te melden is."""
    if not getattr(link, "profiel", 0):
        # Standaard (geen eigen profiel, of al 5 computers): dat delen alle
        # computers zonder app, daar niet de eigen tegels overheen zetten.
        return None
    _, _, maat, _, kol, rij, _ = link.geometrie()
    aantal = kol * rij

    if not opslag.bestaat:
        if opslag.neem_over(link, aantal, ook_leeg=False):
            return "The tiles of this streamdeck are now also saved on this computer."
        return None

    lijst = link.lijst()
    nieuw = getattr(link, "profiel_status", "") == "NIEUW"
    teruglezen = link.versie >= FIRMWARE_TERUGLEZEN
    werk = []                                            # (soort, index)
    for i in range(aantal):
        if lijst.get(i, ("", "")) != opslag.tegel(i):
            werk.append(("tegel", i))
    labels_anders = bool(werk)
    if link.versie >= FIRMWARE_KLEUR:
        op_deck = link.tegelkleuren()
        for i in range(aantal):
            if op_deck.get(i) != opslag.kleur(i):
                werk.append(("kleur", i))
    if teruglezen:
        sommen = link.beeld_sommen()
    else:
        sommen = {i: ("?" if link.beeld_bestaat(i) else None) for i in range(aantal)}
    beelden = {}
    for i in range(aantal):
        data = opslag.beeld(i, maat)
        op_deck = sommen.get(i)
        if data is None:
            if op_deck is not None:
                werk.append(("wis", i))
        elif op_deck is None:
            werk.append(("beeld", i))
        elif teruglezen and op_deck != zlib.crc32(data):
            werk.append(("beeld", i))
        elif not teruglezen and (nieuw or labels_anders):
            werk.append(("beeld", i))                    # oude firmware: niet te vergelijken
        if data is not None:
            beelden[i] = data
    if not werk:
        return None

    status("Putting this computer's tiles on the streamdeck…")
    for n, (soort, i) in enumerate(werk, 1):
        if soort == "tegel":
            link.zetsel(i, *opslag.tegel(i))
        elif soort == "kleur":
            link.zet_tegelkleur(i, opslag.kleur(i))
        elif soort == "wis":
            link.verwijder_beeld(i)
        else:
            status(f"Putting this computer's tiles on the streamdeck… ({n}/{len(werk)})")
            link.upload_beeld(i, beelden[i])
    log.info("streamdeck bijgewerkt met de lokale tegels: %s", werk)
    return "The streamdeck now has the tiles of this computer."


if __name__ == "__main__":
    # Zelftest met een nagebootst deck (geen hardware nodig).
    import tempfile

    class NepDeck:
        def __init__(self, versie=12, maat=4):
            self.versie, self.maat, self.profiel, self.profiel_status = versie, maat, 1, ""
            self.tegels = {i: ("", "") for i in range(8)}
            self.beelden = {}
            self.kleuren = {}
            self.uploads = 0

        def geometrie(self):
            return 480, 320, self.maat, self.maat, 4, 2, 6

        def lijst(self):
            return dict(self.tegels)

        def zetsel(self, i, label, actie):
            self.tegels[i] = (label, actie)

        def beeld_sommen(self):
            return {i: (zlib.crc32(self.beelden[i]) if i in self.beelden else None)
                    for i in range(8)}

        def beeld_bestaat(self, i):
            return i in self.beelden

        def lees_beeld(self, i):
            return self.beelden.get(i)

        def tegelkleuren(self):
            return {i: self.kleuren.get(i) for i in range(8)}

        def zet_tegelkleur(self, i, kleur):
            if kleur is None:
                self.kleuren.pop(i, None)
            else:
                self.kleuren[i] = kleur

        def upload_beeld(self, i, data):
            self.uploads += 1
            self.beelden[i] = bytes(data)

        def verwijder_beeld(self, i):
            self.beelden.pop(i, None)

    with tempfile.TemporaryDirectory() as map_:
        opslag = TegelOpslag(map_)
        leeg = NepDeck()
        assert synchroniseer(leeg, opslag) is None and not opslag.bestaat, "leeg deck overgenomen"

        oud = NepDeck()
        oud.tegels[0] = ("Kopie", "ctrl+c")
        oud.tegels[3] = ("Mic", "mic")
        oud.beelden[3] = bytes(range(48))
        oud.kleuren[2] = 0x3A9A63
        assert synchroniseer(oud, opslag) and opslag.bestaat
        assert TegelOpslag(map_).tegel(3) == ("Mic", "mic"), "niet bewaard"

        assert synchroniseer(leeg, TegelOpslag(map_)), "nieuw deck niet bijgewerkt"
        assert leeg.tegels == oud.tegels and leeg.beelden == oud.beelden
        assert leeg.kleuren == {2: 0x3A9A63}, leeg.kleuren
        opslag.zet_kleur(2, None)
        opslag.zet_kleur(6, 0xC2493F)
        synchroniseer(leeg, opslag)
        assert leeg.kleuren == {6: 0xC2493F}, leeg.kleuren
        leeg.uploads = 0
        assert synchroniseer(leeg, opslag) is None and leeg.uploads == 0, "onnodig opnieuw gestuurd"

        opslag.wis_beeld(3)
        opslag.zet_tegel(5, "Volume", "volup")
        synchroniseer(leeg, opslag)
        assert 3 not in leeg.beelden and leeg.tegels[5] == ("Volume", "volup")

        oud_fw = NepDeck(versie=8)
        oud_fw.profiel_status = "NIEUW"
        opslag.zet_beeld(1, bytes(48))
        synchroniseer(oud_fw, opslag)
        assert oud_fw.beelden.get(1) == bytes(48) and oud_fw.tegels[5] == ("Volume", "volup")

        standaard = NepDeck()
        standaard.profiel = 0
        assert synchroniseer(standaard, opslag) is None and standaard.tegels[0] == ("", "")

        try:
            import PIL  # noqa: F401
            groot = NepDeck(maat=8)
            synchroniseer(groot, opslag)
            assert len(groot.beelden[1]) == 8 * 8 * 3, "niet omgeschaald"
        except ImportError:
            pass
    print("tegelopslag OK")

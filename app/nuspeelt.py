#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Wat speelt er nu? Levert titel, artiest en albumhoes voor de strook op de
streamdeck, of None als er niets afspeelt (gepauzeerd telt in de normale modus
als niets). In de Spotify-modus blijft een gepauzeerd nummer staan, met
positie en duur, en kan er verspringen worden.

Zuinig:
  Linux    MPRIS via D-Bus (Spotify, Firefox, VLC, ...). `dbus-monitor` meldt
           alleen veranderingen (ander nummer, play/pauze, speler start of
           stopt); pas dan leest `busctl` de status en de hoes-URL. Geen polling.
  Windows  De mediabediening van Windows (pakketten winrt-*): elke 2 s kijken,
           binnen de app zelf (geen nieuwe processen).
  macOS    Spotify, via één klein JavaScript-hulpproces dat elke 2 s kijkt en
           alleen iets zegt als het nummer verandert (Spotify wordt niet
           gestart als hij niet draait).

De hoes wordt alleen opgehaald als het nummer verandert, en bij Spotify in
een kleine versie (300x300).
"""

import html as htmlcodes
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
import urllib.request

from acties import os_naam, start_hulpproces, stop_hulpproces

log = logging.getLogger("streamdeck.nuspeelt")


def haal_hoes(url):
    """URL (https/file) -> PIL-beeld, of None."""
    from PIL import Image
    if not url:
        return None
    if url.startswith("file://"):
        pad = urllib.parse.unquote(urllib.parse.urlparse(url).path)
        with Image.open(pad) as im:
            im.load()
            return im.copy()
    if url.startswith(("http://", "https://")):
        # Spotify-hoezen bestaan in 640, 300 en 64 pixels: 300 is ruim genoeg.
        url = re.sub(r"(i\.scdn\.co/image/ab67616d)0000b273", r"\g<1>00001e02", url)
        verzoek = urllib.request.Request(url, headers={"User-Agent": "StreamDeck"})
        with urllib.request.urlopen(verzoek, timeout=8) as r:
            data = r.read(3_000_000)
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            return im.copy()
    return None


# ---------------------------------------------------------------------------
# Website-icoon als hoes (bijv. radio in de browser: geen hoes, wel een site)
# ---------------------------------------------------------------------------
_ICONEN = {}                            # host -> PIL-beeld (of None): per app-sessie


def _haal(url, max_bytes):
    verzoek = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 StreamDeck"})
    with urllib.request.urlopen(verzoek, timeout=6) as r:
        return r.read(max_bytes), r.headers.get_content_charset() or "utf-8"


def _attribuut(tag, naam):
    m = re.search(rf"""\b{naam}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", tag, re.I)
    return htmlcodes.unescape(next(g for g in m.groups() if g is not None)) if m else ""


def _grootste_maat(sizes, standaard):
    maten = [int(a) for a, b in re.findall(r"(\d+)\s*[xX]\s*(\d+)", sizes or "")]
    return max(maten) if maten else standaard


def _vierkant_op_zwart(beeld):
    """Icoon (met of zonder transparantie) gecentreerd op een zwart vierkant."""
    from PIL import Image
    beeld = beeld.convert("RGBA")
    kant = max(beeld.size)
    doek = Image.new("RGBA", (kant, kant), (0, 0, 0, 255))
    doek.alpha_composite(beeld, ((kant - beeld.width) // 2, (kant - beeld.height) // 2))
    return doek.convert("RGB")


def haal_website_icoon(pagina):
    """Het grootste icoon van de website achter `pagina` (apple-touch-icon,
    iconen uit het webmanifest, <link rel=icon>, anders /favicon.ico).
    Eén keer per website: daarna uit het geheugen of van schijf."""
    from PIL import Image
    p = urllib.parse.urlparse(pagina or "")
    if p.scheme not in ("http", "https") or not p.netloc:
        return None
    host = p.netloc.lower()
    if host in _ICONEN:
        return _ICONEN[host]
    import systeem
    bestand = os.path.join(systeem.opslagmap(), "websiteiconen",
                           re.sub(r"[^a-z0-9.-]", "_", host) + ".png")
    if os.path.exists(bestand):
        try:
            with Image.open(bestand) as im:
                im.load()
                _ICONEN[host] = im.copy()
                return _ICONEN[host]
        except OSError:
            pass
    basis = f"{p.scheme}://{p.netloc}"
    kandidaten = []                     # (maat, url)
    try:
        data, codering = _haal(pagina, 1_500_000)
        pagina_html = data.decode(codering, "replace")
        manifest = None
        for tag in re.findall(r"<link\b[^>]*>", pagina_html, re.I):
            rel, href = _attribuut(tag, "rel").lower(), _attribuut(tag, "href")
            if not href:
                continue
            url = urllib.parse.urljoin(pagina, href)
            if "manifest" in rel:
                manifest = url
            elif "icon" in rel and not url.lower().split("?")[0].endswith(".svg"):
                standaard = 180 if "apple-touch-icon" in rel else 32
                kandidaten.append((_grootste_maat(_attribuut(tag, "sizes"), standaard), url))
        if manifest:
            try:
                for icoon in json.loads(_haal(manifest, 300_000)[0]).get("icons", []):
                    src = icoon.get("src", "")
                    if src and "svg" not in (icoon.get("type", "") + src.lower()):
                        kandidaten.append((_grootste_maat(icoon.get("sizes"), 64),
                                           urllib.parse.urljoin(manifest, src)))
            except (OSError, ValueError, AttributeError):
                pass
    except (OSError, ValueError) as e:
        log.info("website %s niet te lezen: %s", host, e)
    kandidaten += [(180, basis + "/apple-touch-icon.png"), (16, basis + "/favicon.ico")]
    beeld = None
    for maat, url in sorted(kandidaten, key=lambda k: -k[0]):
        try:
            with Image.open(io.BytesIO(_haal(url, 2_000_000)[0])) as im:
                im.load()                # .ico: Pillow kiest zelf de grootste maat
                if min(im.size) >= 16:
                    beeld = _vierkant_op_zwart(im)
                    break
        except Exception:
            continue
    _ICONEN[host] = beeld
    if beeld is not None:
        try:
            os.makedirs(os.path.dirname(bestand), exist_ok=True)
            beeld.save(bestand)
        except OSError:
            pass
    log.info("website-icoon %s: %s", host, f"{beeld.size[0]}px" if beeld else "geen")
    return beeld


def nummer(titel="", artiest="", beeld=None, stand=None):
    """stand = (positie ms, duur ms, speelt, live) — alleen in de Spotify-modus.
    live = livestream (radio): geen begin en eind, dus geen tijdlijn."""
    return {"titel": titel or "", "artiest": artiest or "", "beeld": beeld, "stand": stand}


class NuSpeelt:
    """Roept bij_nummer({titel, artiest, beeld, stand} of None) aan als er een
    ander nummer speelt, of als er niets meer speelt.

    Spotify-modus (zet_spotify(True), alleen zolang die op de streamdeck open
    staat): ook een gepauzeerd nummer blijft staan, met positie en duur;
    bij_positie(pos_ms, duur_ms, speelt, live) meldt play/pauze en verspringen.
    In de normale modus wordt er geen positie gelezen."""

    DRIFT_MS = 1500             # zoveel mag de streamdeck afwijken voor we opnieuw sturen

    def __init__(self, bij_nummer, bij_positie=None):
        self.bij_nummer = bij_nummer
        self.bij_positie = bij_positie
        self.spotify = False
        self._sleutel = object()        # forceert de eerste melding
        self._stand = None              # (pos, duur, speelt, tijdstip)
        self._stop = threading.Event()
        self._bron = None

    def start(self):
        n = os_naam()
        bron = {"linux": _LinuxSpelers, "win": _WindowsSpelers, "mac": _MacSpotify}[n]
        try:
            self._bron = bron(self)
        except Exception as e:
            log.warning("'nu speelt' niet beschikbaar: %s", e)

    def stop(self):
        self._stop.set()
        if self._bron:
            self._bron.stop()

    def zet_spotify(self, aan):
        """Spotify-modus aan/uit: alles opnieuw bekijken en opnieuw sturen."""
        self.spotify = aan
        self._sleutel = object()
        self._stand = None
        if self._bron:
            self._bron.herzien()

    def spring(self, ms):
        """Naar deze plek in het nummer (tijdlijn op de streamdeck)."""
        if self._bron:
            try:
                self._bron.spring(int(ms))
            except Exception as e:
                log.info("verspringen mislukt: %s", e)

    def _stand_anders(self, stand):
        import time
        oud = self._stand
        if oud is None:
            return True
        pos, duur, speelt, live, toen = oud
        if speelt != stand[2] or live != stand[3] or abs(duur - stand[1]) > 1000:
            return True
        if live:
            return False                 # bij live telt de positie niet
        verwacht = pos + ((time.monotonic() - toen) * 1000 if speelt else 0)
        return abs(verwacht - stand[0]) > self.DRIFT_MS

    def melding(self, sleutel, titel="", artiest="", haal_beeld=None, stand=None):
        """sleutel: iets dat per nummer verschilt, of None als er niets is.
        haal_beeld(): de hoes ophalen (alleen bij een nieuw nummer)."""
        import time
        if self._stop.is_set():
            return
        if sleutel == self._sleutel:
            # Zelfde nummer: in de Spotify-modus alleen de stand doorgeven.
            if stand is not None and self.spotify and self.bij_positie and self._stand_anders(stand):
                self._stand = (*stand, time.monotonic())
                try:
                    self.bij_positie(*stand)
                except Exception as e:
                    log.debug("positie doorgeven mislukt: %s", e)
            return
        self._sleutel = sleutel
        if sleutel is None:
            info = None
            self._stand = None
        else:
            beeld = None
            if haal_beeld is not None:
                try:
                    beeld = haal_beeld()
                except Exception as e:
                    log.info("hoes ophalen mislukt: %s", e)
            info = nummer(titel, artiest, beeld, stand if self.spotify else None)
            self._stand = (*stand, time.monotonic()) if stand is not None else None
        if self._stop.is_set() or sleutel != self._sleutel:
            return                       # intussen alweer veranderd
        try:
            self.bij_nummer(info)
        except Exception as e:
            log.debug("nummer doorgeven mislukt: %s", e)


# ---------------------------------------------------------------------------
# Linux: MPRIS via D-Bus
# ---------------------------------------------------------------------------
def _busctl(*args):
    r = subprocess.run(["busctl", "--user", "--json=short", *args],
                       capture_output=True, text=True, timeout=5)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


_MPRIS = ("/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player")
# Browsers (en KDE's browserkoppeling) laten soms "Playing" staan als je de
# site al verlaten hebt. Bij deze spelers kijken we daarom of er echt geluid
# van die browser komt.
_BROWSERS = ("firefox", "librewolf", "zen", "chrom", "brave", "vivaldi", "opera", "edge")


def _browser_familie(tekst):
    tekst = (tekst or "").lower()
    return next((b for b in _BROWSERS if b in tekst), None)


def _geluid_van():
    """Namen/programma's van alles dat nu echt geluid afspeelt (niet gepauzeerd)."""
    r = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True,
                       timeout=5, env=dict(os.environ, LC_ALL="C", LANG="C"))
    uit = []
    for blok in re.split(r"^(?=Sink Input #)", r.stdout, flags=re.M):
        if "Corked: no" not in blok:
            continue
        namen = re.findall(r'application\.(?:name|process\.binary) = "([^"]*)"', blok)
        uit.append(" ".join(namen).lower())
    return uit


class _LinuxSpelers:
    def __init__(self, ns):
        self.ns = ns
        self._speler = None             # laatst actieve speler (blijft in de Spotify-modus staan)
        self._trackid = None
        self._herzien = threading.Event()
        self._proc = start_hulpproces(
            ["dbus-monitor", "--session",
             "type='signal',interface='org.freedesktop.DBus.Properties',"
             "member='PropertiesChanged',path='/org/mpris/MediaPlayer2'",
             "type='signal',interface='org.mpris.MediaPlayer2.Player',member='Seeked'",
             "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
             "member='NameOwnerChanged',arg0namespace='org.mpris.MediaPlayer2'"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._luister, daemon=True).start()
        # Geluidsstromen die beginnen of stoppen (bijv. tab gesloten, site
        # verlaten): ook dan opnieuw kijken. Alleen meldingen, geen polling.
        self._geluid = None
        if shutil.which("pactl"):
            self._geluid = start_hulpproces(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                            env=dict(os.environ, LC_ALL="C", LANG="C"))
            threading.Thread(target=self._luister_geluid, daemon=True).start()
        self._herzien.set()
        threading.Thread(target=self._beheer, daemon=True).start()

    def _luister_geluid(self):
        try:
            for regel in self._geluid.stdout:
                if " on sink-input " in regel and ("'new'" in regel or "'remove'" in regel
                                                   or "'change'" in regel):
                    self._herzien.set()
        except (OSError, ValueError):
            pass

    def herzien(self):
        self._herzien.set()

    def _luister(self):
        try:
            for regel in self._proc.stdout:
                if regel.startswith("signal") and ("member=PropertiesChanged" in regel
                                                   or "member=Seeked" in regel
                                                   or "member=NameOwnerChanged" in regel):
                    self._herzien.set()
        except (OSError, ValueError):
            pass

    def _beheer(self):
        import time
        while not self.ns._stop.is_set():
            self._herzien.wait()
            if self.ns._stop.is_set():
                return
            time.sleep(0.3)              # meldingen die vlak na elkaar komen samen nemen
            self._herzien.clear()
            try:
                nu = self._lees(self.ns.spotify)
            except Exception as e:
                log.debug("MPRIS lezen mislukt: %s", e)
                continue
            if nu is None:
                self.ns.melding(None)
            else:
                sleutel = (nu["url"], nu["titel"], nu["artiest"])
                # Geen hoes, wel een website (radio in de browser)? Dan het
                # icoon van die website.
                self.ns.melding(sleutel, nu["titel"], nu["artiest"],
                                lambda u=nu["url"], p=nu["pagina"]:
                                    haal_hoes(u) if u else haal_website_icoon(p),
                                nu.get("stand"))

    @staticmethod
    def _familie(speler):
        """Browserfamilie van een speler ('firefox', 'chrom', ...) of None."""
        familie = _browser_familie(speler)
        if familie is None and "browser" in speler.lower():
            # KDE-browserkoppeling: welke browser zit erachter?
            ident = _busctl("get-property", speler, "/org/mpris/MediaPlayer2",
                            "org.mpris.MediaPlayer2", "Identity")
            familie = _browser_familie((ident or {}).get("data"))
        return familie

    @staticmethod
    def _meta(speler):
        meta = _busctl("get-property", speler, *_MPRIS, "Metadata")
        velden = (meta or {}).get("data") or {}

        def veld(naam):
            v = velden.get(naam) or {}
            return v.get("data") if isinstance(v, dict) else None
        artiesten = veld("xesam:artist") or []
        if isinstance(artiesten, str):
            artiesten = [artiesten]
        return {"url": veld("mpris:artUrl") or "", "titel": veld("xesam:title") or "",
                "artiest": ", ".join(a for a in artiesten if a),
                "pagina": veld("xesam:url") or "", "trackid": veld("mpris:trackid"),
                "duur_us": veld("mpris:length") or 0}

    def _lees(self, spotify):
        """De speler die nu speelt; in de Spotify-modus anders de laatst
        actieve (ook als die gepauzeerd is). None als er niets is.
        Spelen er meer (bijv. Firefox én de KDE-browserkoppeling voor dezelfde
        radio), dan de speler met de rijkste gegevens (hoes, artiest)."""
        namen = _busctl("call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                        "org.freedesktop.DBus", "ListNames")
        spelers = [n for n in (namen or {}).get("data", [[]])[0]
                   if n.startswith("org.mpris.MediaPlayer2.")]
        status = {}
        for speler in spelers:
            st = _busctl("get-property", speler, *_MPRIS, "PlaybackStatus")
            status[speler] = (st or {}).get("data")
        spelend = [sp for sp in spelers if status[sp] == "Playing"]
        # Browser zegt "Playing" maar er komt geen geluid van die browser: dan
        # is dat een oude melding (site verlaten, tab dicht). Helemaal
        # overslaan, ook in de Spotify-modus. (Echt gepauzeerd meldt hij zelf.)
        browsers = {sp: self._familie(sp) for sp in spelend}
        if any(browsers.values()):
            try:
                geluid = _geluid_van()
            except (OSError, subprocess.TimeoutExpired):
                geluid = None
            if geluid is not None:
                for sp, familie in browsers.items():
                    if familie and not any(familie in g for g in geluid):
                        spelend.remove(sp)
                        spelers.remove(sp)
                        status[sp] = None
        metas = {}
        if spelend:
            metas = {sp: self._meta(sp) for sp in spelend}

            def rijkdom(sp):
                m = metas[sp]
                return (2 if m["url"] else 0) + (1 if m["artiest"] else 0)
            beste = max(spelend, key=rijkdom)
            gekozen = (self._speler if self._speler in spelend
                       and rijkdom(self._speler) >= rijkdom(beste) else beste)
        elif spotify and self._speler in spelers and status[self._speler] == "Paused":
            gekozen = self._speler
        elif spotify:
            gekozen = next((sp for sp in spelers if status[sp] == "Paused"), None)
        else:
            gekozen = None
        if gekozen is None:
            return None
        self._speler = gekozen
        m = metas.get(gekozen) or self._meta(gekozen)
        self._trackid = m["trackid"]
        uit = {k: m[k] for k in ("url", "titel", "artiest", "pagina")}
        if spotify:
            # Positie alleen in de Spotify-modus (en alleen na een melding).
            pos_us = int((_busctl("get-property", gekozen, *_MPRIS, "Position") or {}).get("data") or 0)
            duur_us = int(m["duur_us"] or 0)
            # Live (radio, stream): geen lengte, niet te spoelen, of voorbij het
            # "einde". Dan geen tijdlijn maar LIVE op de streamdeck.
            kan = (_busctl("get-property", gekozen, *_MPRIS, "CanSeek") or {}).get("data")
            live = duur_us <= 0 or kan is False or pos_us > duur_us + 5_000_000
            speelt = status[gekozen] == "Playing"
            uit["stand"] = ((0, 0, speelt, True) if live else
                            (pos_us // 1000, duur_us // 1000, speelt, False))
        return uit

    def spring(self, ms):
        if not self._speler or not self._trackid:
            return
        subprocess.run(["busctl", "--user", "call", self._speler, *_MPRIS, "SetPosition",
                        "ox", self._trackid, str(int(ms) * 1000)],
                       capture_output=True, timeout=5)

    def stop(self):
        stop_hulpproces(self._proc)
        stop_hulpproces(self._geluid)
        self._herzien.set()


# ---------------------------------------------------------------------------
# Windows: mediabediening (GlobalSystemMediaTransportControls)
# ---------------------------------------------------------------------------
class _WindowsSpelers:
    INTERVAL = 2.0                      # normale modus
    INTERVAL_SPOTIFY = 1.0              # Spotify-modus: ook de positie bijhouden

    def __init__(self, ns):
        self.ns = ns
        self._loop = None
        self._wek = None
        self._sessie = None
        # Vooraf importeren: ontbreken de pakketten, dan meteen een duidelijke fout.
        from winrt.windows.media.control import (  # noqa: F401
            GlobalSystemMediaTransportControlsSessionManager)
        threading.Thread(target=self._lus, daemon=True).start()

    def _lus(self):
        import asyncio
        asyncio.run(self._async_lus())

    def herzien(self):
        if self._loop and self._wek:
            self._loop.call_soon_threadsafe(self._wek.set)

    def spring(self, ms):
        import asyncio
        if self._loop and self._sessie is not None:
            asyncio.run_coroutine_threadsafe(
                self._sessie.try_change_playback_position_async(int(ms) * 10_000), self._loop)

    async def _async_lus(self):
        import asyncio
        import datetime
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Beheer)
        from winrt.windows.storage.streams import DataReader
        self._loop = asyncio.get_running_loop()
        self._wek = asyncio.Event()
        beheer = await Beheer.request_async()
        while not self.ns._stop.is_set():
            try:
                spotify = self.ns.spotify
                sessie = beheer.get_current_session()
                status = int(sessie.get_playback_info().playback_status) if sessie else None
                speelt = status == 4                       # 4 = speelt, 5 = gepauzeerd
                if sessie is None or not (speelt or (spotify and status == 5)):
                    self.ns.melding(None)
                else:
                    self._sessie = sessie
                    info = await sessie.try_get_media_properties_async()
                    stand = None
                    if spotify:
                        tl = sessie.get_timeline_properties()
                        pos = tl.position.total_seconds() * 1000
                        if speelt and tl.last_updated_time:
                            nu = datetime.datetime.now(datetime.timezone.utc)
                            pos += max(0.0, (nu - tl.last_updated_time).total_seconds() * 1000)
                        eind = int(tl.end_time.total_seconds() * 1000)
                        live = eind <= 0 or pos > eind + 5000   # stream zonder eind
                        stand = (0, 0, speelt, True) if live else (int(pos), eind, speelt, False)
                    sleutel = (info.title, info.artist, info.album_title)
                    if info.title or info.artist:
                        beeld = None
                        if sleutel != self.ns._sleutel and info.thumbnail is not None:
                            stroom = await info.thumbnail.open_read_async()
                            lezer = DataReader(stroom)
                            await lezer.load_async(stroom.size)
                            data = bytes(lezer.read_buffer(stroom.size))
                            from PIL import Image
                            with Image.open(io.BytesIO(data)) as im:
                                im.load()
                                beeld = im.copy()
                        self.ns.melding(sleutel, info.title, info.artist, lambda b=beeld: b, stand)
            except Exception as e:
                log.debug("mediabediening lezen mislukt: %s", e)
            try:
                await asyncio.wait_for(self._wek.wait(),
                                       self.INTERVAL_SPOTIFY if self.ns.spotify else self.INTERVAL)
            except asyncio.TimeoutError:
                pass
            self._wek.clear()

    def stop(self):
        self.herzien()                   # de lus ziet ns._stop zelf


# ---------------------------------------------------------------------------
# macOS: Spotify
# ---------------------------------------------------------------------------
_JXA_SPOTIFY = r"""
var vorige = null;
while (true) {
  var regel = "";
  try {
    var sp = Application("Spotify");
    if (sp.running() && sp.playerState() === "playing") {
      var t = sp.currentTrack;
      regel = [t.artworkUrl() || "-", t.name() || "", t.artist() || ""].join("\t");
    }
  } catch (e) {}
  if (regel !== vorige) { console.log("HOES\t" + regel); vorige = regel; }
  delay(2);
}
"""

# Alleen in de Spotify-modus: ook gepauzeerd, met positie en duur (elke seconde).
_JXA_SPOTIFY_MODUS = r"""
while (true) {
  var regel = "";
  try {
    var sp = Application("Spotify");
    if (sp.running()) {
      var st = sp.playerState();
      if (st === "playing" || st === "paused") {
        var t = sp.currentTrack;
        regel = [st, Math.round(sp.playerPosition() * 1000), t.duration(),
                 t.artworkUrl() || "-", t.name() || "", t.artist() || ""].join("\t");
      }
    }
  } catch (e) {}
  console.log("SPOT\t" + regel);
  delay(1);
}
"""


class _MacSpotify:
    def __init__(self, ns):
        self.ns = ns
        self._proc = None
        self._start()

    def _start(self):
        script = _JXA_SPOTIFY_MODUS if self.ns.spotify else _JXA_SPOTIFY
        self._proc = start_hulpproces(["osascript", "-l", "JavaScript", "-e", script],
                                      stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self._lees, args=(self._proc,), daemon=True).start()

    def herzien(self):
        # Ander script (normaal / Spotify-modus): hulpproces vervangen.
        oud = self._proc
        self._start()
        stop_hulpproces(oud)

    def _lees(self, proc):
        try:
            for regel in proc.stdout:
                if proc is not self._proc:
                    return
                delen = regel.rstrip("\n").split("\t")
                if delen[0] == "HOES":
                    d = delen[1:]
                    if len(d) < 3 or not (d[1] or d[2]):
                        self.ns.melding(None)
                    else:
                        u = "" if d[0] == "-" else d[0]
                        self.ns.melding(tuple(d[:3]), d[1], d[2], lambda u=u: haal_hoes(u))
                elif delen[0] == "SPOT":
                    d = delen[1:]
                    if len(d) < 6 or not (d[4] or d[5]):
                        self.ns.melding(None)
                    else:
                        u = "" if d[3] == "-" else d[3]
                        try:
                            duur = int(float(d[2]))
                            stand = (int(float(d[1])), duur, d[0] == "playing", duur <= 0)
                        except ValueError:
                            stand = None
                        self.ns.melding((u, d[4], d[5]), d[4], d[5], lambda u=u: haal_hoes(u), stand)
        except (OSError, ValueError):
            pass

    def spring(self, ms):
        subprocess.run(["osascript", "-e",
                        f'tell application "Spotify" to set player position to {ms / 1000:.1f}'],
                       capture_output=True, timeout=10)

    def stop(self):
        stop_hulpproces(self._proc)


if __name__ == "__main__":
    if os_naam() == "linux":
        sp = _LinuxSpelers.__new__(_LinuxSpelers)
        sp._speler = sp._trackid = None
        print("normaal (alleen als er iets speelt):", sp._lees(False))
        print("Spotify-modus (ook gepauzeerd, met stand):", sp._lees(True))
    print("NUSPEELT SELFTEST OK")

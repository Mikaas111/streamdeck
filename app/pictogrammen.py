#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pictogrammen voor de tegels: zelf getekend (microfoon, speaker, volume,
afspelen, spoelen, ...) of het echte icoon van een programma.

Alles wit op zwart, zodat het past bij emoji en plaatjes met transparantie.
De rode streep voor "gedempt" tekent de streamdeck er zelf overheen (STAAT),
dus er is maar één plaatje per tegel nodig.

Vereist Pillow.
"""

import glob
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

import acties

WIT = (255, 255, 255, 255)
SUPER = 4                    # supersampling voor gladde randen


# ---------------------------------------------------------------------------
# Zelf getekende pictogrammen (coördinaten in eenheden 0..1)
# ---------------------------------------------------------------------------
class _Tekenaar:
    def __init__(self, grootte):
        self.g = grootte * SUPER
        self.im = Image.new("RGBA", (self.g, self.g), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def p(self, *xy):
        return [round(v * self.g) for v in xy]

    def w(self, dikte):
        return max(1, round(dikte * self.g))

    def veelhoek(self, *punten):
        self.d.polygon([tuple(self.p(x, y)) for x, y in punten], fill=WIT)

    def rechthoek(self, x0, y0, x1, y1, straal=0.0):
        self.d.rounded_rectangle(self.p(x0, y0, x1, y1), radius=self.w(straal), fill=WIT)

    def lijn(self, x0, y0, x1, y1, dikte):
        self.d.line(self.p(x0, y0, x1, y1), fill=WIT, width=self.w(dikte))
        r = self.w(dikte) / 2                      # ronde uiteinden
        for x, y in ((x0, y0), (x1, y1)):
            cx, cy = x * self.g, y * self.g
            self.d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=WIT)

    def boog(self, x0, y0, x1, y1, start, eind, dikte):
        self.d.arc(self.p(x0, y0, x1, y1), start, eind, fill=WIT, width=self.w(dikte))

    def cirkel(self, cx, cy, r, dikte=None):
        vak = self.p(cx - r, cy - r, cx + r, cy + r)
        if dikte:
            self.d.ellipse(vak, outline=WIT, width=self.w(dikte))
        else:
            self.d.ellipse(vak, fill=WIT)


def _speaker(t, dx=0.0, golven=2):
    t.rechthoek(0.16 + dx, 0.40, 0.30 + dx, 0.60, 0.02)
    t.veelhoek((0.28 + dx, 0.40), (0.46 + dx, 0.25), (0.46 + dx, 0.75), (0.28 + dx, 0.60))
    for k in range(golven):
        r = 0.11 + 0.10 * k
        t.boog(0.46 + dx - r, 0.5 - r, 0.46 + dx + r, 0.5 + r, -50, 50, 0.04)


def _mic(t):
    t.rechthoek(0.40, 0.16, 0.60, 0.54, 0.10)
    t.boog(0.29, 0.26, 0.71, 0.66, 0, 180, 0.045)
    t.lijn(0.5, 0.66, 0.5, 0.78, 0.045)
    t.lijn(0.38, 0.80, 0.62, 0.80, 0.045)


def _driehoek(t, x0, x1, y0=0.28, y1=0.72, naar_rechts=True):
    if naar_rechts:
        t.veelhoek((x0, y0), (x0, y1), (x1, (y0 + y1) / 2))
    else:
        t.veelhoek((x1, y0), (x1, y1), (x0, (y0 + y1) / 2))


def _teken(naam, t):
    if naam == "mic":
        _mic(t)
    elif naam == "speaker":
        _speaker(t, dx=0.04)
    elif naam in ("volup", "voldown"):
        _speaker(t, dx=-0.04, golven=1)
        t.lijn(0.64, 0.5, 0.84, 0.5, 0.055)
        if naam == "volup":
            t.lijn(0.74, 0.40, 0.74, 0.60, 0.055)
    elif naam == "play":
        _driehoek(t, 0.34, 0.74, 0.24, 0.76)
    elif naam == "pause":
        t.rechthoek(0.30, 0.25, 0.43, 0.75, 0.03)
        t.rechthoek(0.57, 0.25, 0.70, 0.75, 0.03)
    elif naam == "playpause":
        _driehoek(t, 0.16, 0.48, 0.30, 0.70)
        t.rechthoek(0.56, 0.30, 0.65, 0.70, 0.02)
        t.rechthoek(0.73, 0.30, 0.82, 0.70, 0.02)
    elif naam == "next":
        _driehoek(t, 0.18, 0.44, 0.30, 0.70)
        _driehoek(t, 0.44, 0.70, 0.30, 0.70)
        t.rechthoek(0.71, 0.30, 0.79, 0.70, 0.02)
    elif naam == "prev":
        t.rechthoek(0.21, 0.30, 0.29, 0.70, 0.02)
        _driehoek(t, 0.30, 0.56, 0.30, 0.70, naar_rechts=False)
        _driehoek(t, 0.56, 0.82, 0.30, 0.70, naar_rechts=False)
    elif naam == "ff":
        _driehoek(t, 0.20, 0.50, 0.30, 0.70)
        _driehoek(t, 0.50, 0.80, 0.30, 0.70)
    elif naam == "rew":
        _driehoek(t, 0.20, 0.50, 0.30, 0.70, naar_rechts=False)
        _driehoek(t, 0.50, 0.80, 0.30, 0.70, naar_rechts=False)
    elif naam == "stop":
        t.rechthoek(0.30, 0.30, 0.70, 0.70, 0.05)
    elif naam == "wereld":
        t.cirkel(0.5, 0.5, 0.30, 0.035)
        t.d.ellipse(t.p(0.38, 0.20, 0.62, 0.80), outline=WIT, width=t.w(0.03))
        t.lijn(0.22, 0.5, 0.78, 0.5, 0.03)
        t.lijn(0.27, 0.36, 0.73, 0.36, 0.025)
        t.lijn(0.27, 0.64, 0.73, 0.64, 0.025)
    elif naam == "map":
        t.veelhoek((0.16, 0.28), (0.40, 0.28), (0.46, 0.34), (0.84, 0.34),
                   (0.84, 0.74), (0.16, 0.74))
    else:                                            # "app": programma starten
        t.d.rounded_rectangle(t.p(0.22, 0.22, 0.78, 0.78), radius=t.w(0.10),
                              outline=WIT, width=t.w(0.045))
        t.lijn(0.40, 0.60, 0.62, 0.38, 0.05)
        t.veelhoek((0.50, 0.34), (0.66, 0.34), (0.66, 0.50))


def teken(naam, grootte=151):
    """Pictogram -> RGB-beeld van grootte x grootte, wit op zwart."""
    t = _Tekenaar(grootte)
    _teken(naam, t)
    glyph = t.im.resize((grootte, grootte), Image.LANCZOS)
    uit = Image.new("RGBA", (grootte, grootte), (0, 0, 0, 255))
    uit.alpha_composite(glyph)
    return uit.convert("RGB")


# Welke actie krijgt welk pictogram; True = heeft een aan/uit-status (streep).
ACTIE_PICTOGRAM = {
    "mic": ("mic", True), "mute": ("speaker", True),
    "volup": ("volup", False), "voldown": ("voldown", False),
    "playpause": ("playpause", False), "play": ("playpause", False), "pause": ("playpause", False),
    "next": ("next", False), "prev": ("prev", False), "previous": ("prev", False),
    "stop": ("stop", False), "ff": ("ff", False), "rew": ("rew", False),
}


def heeft_status(actie):
    """Krijgt deze tegel een streep als het geluid/de microfoon uit staat?"""
    return ACTIE_PICTOGRAM.get(actie.strip().lower(), (None, False))[1]


# ---------------------------------------------------------------------------
# Echte programma-iconen (beste poging per OS; anders een algemeen pictogram)
# ---------------------------------------------------------------------------
def _op_zwart(icoon, grootte, vulling=0.72):
    icoon = icoon.convert("RGBA")
    vak = icoon.getbbox()
    if vak:
        icoon = icoon.crop(vak)
    schaal = grootte * vulling / max(icoon.width, icoon.height)
    icoon = icoon.resize((max(1, round(icoon.width * schaal)), max(1, round(icoon.height * schaal))),
                         Image.LANCZOS)
    uit = Image.new("RGBA", (grootte, grootte), (0, 0, 0, 255))
    uit.alpha_composite(icoon, ((grootte - icoon.width) // 2, (grootte - icoon.height) // 2))
    return uit.convert("RGB")


def _svg_via_librsvg(svg, doel_png, maat=256):
    """SVG tekenen met librsvg + cairo (zit op vrijwel elk Linux-bureaublad;
    tekenen pictogrammen ook zo), via ctypes: geen extra pakketten nodig."""
    import ctypes
    import ctypes.util
    c_void_p, c_double = ctypes.c_void_p, ctypes.c_double
    rsvg = ctypes.CDLL(ctypes.util.find_library("rsvg-2") or "librsvg-2.so.2")
    cairo = ctypes.CDLL(ctypes.util.find_library("cairo") or "libcairo.so.2")
    gobject = ctypes.CDLL(ctypes.util.find_library("gobject-2.0") or "libgobject-2.0.so.0")

    class Rechthoek(ctypes.Structure):
        _fields_ = [("x", c_double), ("y", c_double), ("width", c_double), ("height", c_double)]

    rsvg.rsvg_handle_new_from_file.restype = c_void_p
    rsvg.rsvg_handle_new_from_file.argtypes = [ctypes.c_char_p, c_void_p]
    rsvg.rsvg_handle_render_document.restype = ctypes.c_int
    rsvg.rsvg_handle_render_document.argtypes = [c_void_p, c_void_p, ctypes.POINTER(Rechthoek), c_void_p]
    cairo.cairo_image_surface_create.restype = c_void_p
    cairo.cairo_image_surface_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    cairo.cairo_create.restype = c_void_p
    cairo.cairo_create.argtypes = [c_void_p]
    cairo.cairo_surface_write_to_png.restype = ctypes.c_int
    cairo.cairo_surface_write_to_png.argtypes = [c_void_p, ctypes.c_char_p]
    for f in (cairo.cairo_destroy, cairo.cairo_surface_destroy, cairo.cairo_surface_flush,
              gobject.g_object_unref):
        f.argtypes = [c_void_p]

    handle = rsvg.rsvg_handle_new_from_file(svg.encode(), None)
    if not handle:
        return False
    vlak = cairo.cairo_image_surface_create(0, maat, maat)        # 0 = ARGB32
    cr = cairo.cairo_create(vlak)
    try:
        venster = Rechthoek(0, 0, maat, maat)
        ok = rsvg.rsvg_handle_render_document(handle, cr, ctypes.byref(venster), None)
        cairo.cairo_surface_flush(vlak)
        return bool(ok) and cairo.cairo_surface_write_to_png(vlak, doel_png.encode()) == 0
    finally:
        cairo.cairo_destroy(cr)
        cairo.cairo_surface_destroy(vlak)
        gobject.g_object_unref(handle)


def _svg_naar_png(svg, doel_png):
    try:
        if _svg_via_librsvg(svg, doel_png):
            return True
    except (OSError, AttributeError):
        pass
    for cmd in (["rsvg-convert", "-w", "256", "-h", "256", "-o", doel_png, svg],
                ["inkscape", svg, "--export-type=png", f"--export-filename={doel_png}", "-w", "256"]):
        if shutil.which(cmd[0]):
            try:
                if subprocess.run(cmd, capture_output=True, timeout=20).returncode == 0 \
                        and os.path.exists(doel_png):
                    return True
            except (OSError, subprocess.TimeoutExpired):
                pass
    return False


def _linux_thema_icoon(naam):
    if os.path.isabs(naam):
        return naam if os.path.exists(naam) else None
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    bases = [os.path.join(data_home, "icons"), os.path.expanduser("~/.icons")]
    bases += [os.path.join(d, "icons") for d in data_dirs]
    bases += ["/var/lib/flatpak/exports/share/icons",
              os.path.expanduser("~/.local/share/flatpak/exports/share/icons")]
    for maat in ("512x512", "256x256", "192x192", "128x128"):
        for b in bases:
            for pad in glob.glob(os.path.join(b, "*", maat, "apps", naam + ".png")):
                return pad
    for b in bases:
        for pad in glob.glob(os.path.join(b, "*", "scalable", "apps", naam + ".svg")):
            return pad
    for maat in ("96x96", "72x72", "64x64", "48x48"):
        for b in bases:
            for pad in glob.glob(os.path.join(b, "*", maat, "apps", naam + ".png")):
                return pad
    for ext in (".png", ".svg", ".xpm"):
        pad = os.path.join("/usr/share/pixmaps", naam + ext)
        if os.path.exists(pad):
            return pad
    return None


def _linux_icoon(doel):
    pad = os.path.expanduser(doel)
    if pad.endswith(".desktop") and os.path.exists(pad):
        desktop = pad
        cmd = os.path.basename(pad)[:-8]
    else:
        try:
            delen = shlex.split(doel)
        except ValueError:
            delen = doel.split()
        cmd = os.path.basename(delen[0]) if delen else doel
        desktop = acties.zoek_desktop_bestand(cmd)
    namen = []
    if desktop:
        info = acties._lees_desktop(desktop)
        icoon = info.get("Icon") if info is not None else None
        if icoon:
            # "-symbolic" is een eenkleurige variant; de gewone eerst proberen.
            if icoon.endswith("-symbolic"):
                namen.append(icoon[:-len("-symbolic")])
            namen.append(icoon)
    namen.append(cmd)
    echt = shutil.which(cmd)
    if echt:
        namen.append(os.path.basename(os.path.realpath(echt)))   # firefox -> firefox-esr
    for naam in namen:
        gevonden = _linux_thema_icoon(naam)
        if gevonden:
            return gevonden
    return None


def _mac_icoon(doel, tijdelijk):
    pad = os.path.expanduser(doel)
    app = pad if pad.endswith(".app") and os.path.isdir(pad) else None
    if app is None:
        naam = doel[:-4] if doel.lower().endswith(".app") else doel
        naam = naam.replace('"', "")
        r = subprocess.run(["osascript", "-e", f'POSIX path of (path to application "{naam}")'],
                           capture_output=True, text=True, timeout=10)
        app = r.stdout.strip().rstrip("/") if r.returncode == 0 else None
    if not app or not os.path.isdir(app):
        return None
    try:
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            info = plistlib.load(f)
        bestand = info.get("CFBundleIconFile")
        if bestand:
            if not bestand.endswith(".icns"):
                bestand += ".icns"
            icns = os.path.join(app, "Contents", "Resources", bestand)
            if os.path.exists(icns):
                return icns
    except Exception:
        pass
    # Nieuwere apps hebben het icoon in Assets.car: laat QuickLook het tekenen.
    subprocess.run(["qlmanage", "-t", "-s", "256", "-o", tijdelijk, app],
                   capture_output=True, timeout=20)
    kandidaten = glob.glob(os.path.join(tijdelijk, "*.png"))
    return kandidaten[0] if kandidaten else None


def _win_exe(doel):
    pad = os.path.expandvars(doel.strip().strip('"'))
    if os.path.exists(pad):
        return pad
    naam = shlex.split(doel, posix=False)[0].strip('"')
    if not naam.lower().endswith(".exe"):
        naam += ".exe"
    try:
        import winreg
        for basis in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(basis, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
                                           "\\" + naam) as k:
                    return os.path.expandvars(winreg.QueryValue(k, None).strip('"'))
            except OSError:
                continue
    except ImportError:
        pass
    return shutil.which(naam)


def _win_icoon(doel, tijdelijk):
    exe = _win_exe(doel)
    if not exe:
        return None
    uit = os.path.join(tijdelijk, "icoon.png")
    ps = ("Add-Type -AssemblyName System.Drawing;"
          "$i=[System.Drawing.Icon]::ExtractAssociatedIcon($env:SD_EXE);"
          "$i.ToBitmap().Save($env:SD_UIT,[System.Drawing.Imaging.ImageFormat]::Png)")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                   env=dict(os.environ, SD_EXE=exe, SD_UIT=uit), capture_output=True,
                   timeout=20, creationflags=0x08000000)
    return uit if os.path.exists(uit) else None


def programma_icoon(doel, grootte=151):
    """Icoon voor een open:-tegel: website -> wereldbol, map -> map, programma
    -> zijn eigen icoon als dat te vinden is, anders een algemeen pictogram."""
    doel = doel.strip()
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]+://", doel):
        return teken("wereld", grootte)
    pad = os.path.expandvars(os.path.expanduser(doel.strip('"')))
    if os.path.isdir(pad) and not pad.endswith(".app"):
        return teken("map", grootte)
    with tempfile.TemporaryDirectory() as tijdelijk:
        try:
            n = acties.os_naam()
            bron = (_linux_icoon(doel) if n == "linux"
                    else _mac_icoon(doel, tijdelijk) if n == "mac"
                    else _win_icoon(doel, tijdelijk))
            if bron and bron.endswith(".svg"):
                png = os.path.join(tijdelijk, "icoon.png")
                bron = png if _svg_naar_png(bron, png) else None
            if bron:
                with Image.open(bron) as im:
                    im.load()
                    return _op_zwart(im, grootte)
        except Exception:
            pass
    return teken("app", grootte)


def pictogram_voor_actie(actie, grootte=151):
    """Passend pictogram bij een actietekst, of None (bijv. toetscombinaties)."""
    a = actie.strip()
    laag = a.lower()
    if laag.startswith("open:"):
        return programma_icoon(a[5:], grootte)
    if laag in ACTIE_PICTOGRAM:
        return teken(ACTIE_PICTOGRAM[laag][0], grootte)
    return None


if __name__ == "__main__":
    # Overzichtsblad voor een visuele controle.
    namen = ["mic", "speaker", "volup", "voldown", "playpause", "play", "pause", "next",
             "prev", "ff", "rew", "stop", "wereld", "map", "app"]
    extra = sys.argv[1:]          # bijv.: firefox spotify konsole
    beelden = [teken(n) for n in namen] + [programma_icoon(e) for e in extra]
    blad = Image.new("RGB", (8 * 157, ((len(beelden) + 7) // 8) * 157), (60, 60, 60))
    for k, b in enumerate(beelden):
        blad.paste(b, ((k % 8) * 157, (k // 8) * 157))
    uit = os.path.join(tempfile.gettempdir(), "streamdeck_pictogrammen.png")
    blad.save(uit)
    print("PICTOGRAMMEN OK:", uit)

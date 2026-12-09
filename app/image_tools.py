#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Afbeeldingen klaarmaken voor de streamdeck-tegels.

- Plaatjes: geschaald naar de tegelmaat. Een foto (zonder transparantie) wordt
  vierkant bijgesneden zodat hij de tegel vult; een plaatje mét transparantie
  (logo, icoon) past er helemaal in. Transparante delen worden zwart.
- Emoji: getekend met het kleuren-emojilettertype van het systeem (Windows:
  Segoe UI Emoji, macOS: Apple Color Emoji, Linux: Noto Color Emoji) op een
  zwarte achtergrond.

De firmware wil ruwe pixels in B-volgorde (geheugenlay-out van rgb888_t),
dus de uitvoer is BGR.

Pillow wordt gebruikt als het er is (alle formaten, emoji). Zonder Pillow
werken alleen PNG-bestanden, via de pure-Python decoder in png_decode.py.
"""

import glob
import io
import os
import sys

from png_decode import decode_png, PngFout


class BeeldFout(Exception):
    """Bestand kan niet gelezen/verwerkt worden."""


def _pil():
    try:
        from PIL import Image  # noqa: F401
        return Image
    except ImportError:
        return None


def heeft_pillow():
    return _pil() is not None


GEEN_PILLOW = ("Hiervoor is Pillow nodig. Installeer het met:\n"
               "  pip install pillow\n"
               "(PNG-plaatjes werken ook zonder Pillow.)")


# ---------------------------------------------------------------------------
# Plaatjes
# ---------------------------------------------------------------------------
def _op_zwart(im):
    """PIL-beeld -> RGB, met transparante delen op zwart. Geeft ook terug of
    er transparantie was."""
    from PIL import Image
    transparant = (im.mode in ("RGBA", "LA", "PA")
                   or (im.mode == "P" and "transparency" in im.info)
                   or "transparency" in im.info)
    if not transparant:
        return im.convert("RGB"), False
    rgba = im.convert("RGBA")
    if rgba.getextrema()[3][0] == 255:            # alpha-kanaal, maar alles dekkend
        return rgba.convert("RGB"), False
    zwart = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
    return Image.alpha_composite(zwart, rgba).convert("RGB"), True


def _schaal_pil(im, doel_breedte, doel_hoogte, passend):
    """passend=True: helemaal zichtbaar, zwarte randen. False: bijsnijden tot
    het de tegel vult (center crop)."""
    from PIL import Image
    lanczos = getattr(Image, "Resampling", Image).LANCZOS
    if passend:
        schaal = min(doel_breedte / im.width, doel_hoogte / im.height)
        nb, nh = max(1, round(im.width * schaal)), max(1, round(im.height * schaal))
        klein = im.resize((nb, nh), lanczos)
        doek = Image.new("RGB", (doel_breedte, doel_hoogte), (0, 0, 0))
        doek.paste(klein, ((doel_breedte - nb) // 2, (doel_hoogte - nh) // 2))
        return doek
    ratio_doel = doel_breedte / doel_hoogte
    ratio_bron = im.width / im.height
    if ratio_bron > ratio_doel:                   # te breed: links/rechts eraf
        nb = int(im.height * ratio_doel)
        links = (im.width - nb) // 2
        im = im.crop((links, 0, links + nb, im.height))
    elif ratio_bron < ratio_doel:                 # te hoog: boven/onder eraf
        nh = int(im.width / ratio_doel)
        boven = (im.height - nh) // 2
        im = im.crop((0, boven, im.width, boven + nh))
    return im.resize((doel_breedte, doel_hoogte), lanczos)


def _naar_bgr(rgb_bytes):
    bgr = bytearray(rgb_bytes)
    bgr[0::3], bgr[2::3] = rgb_bytes[2::3], rgb_bytes[0::3]
    return bgr


def _schaal_zonder_pillow(rgb, bron_breedte, bron_hoogte, doel_breedte, doel_hoogte):
    """Center crop met nearest-neighbor (grof, maar zonder afhankelijkheden)."""
    ratio_doel = doel_breedte / doel_hoogte
    ratio_bron = bron_breedte / bron_hoogte
    if ratio_bron > ratio_doel:
        snij_b = int(bron_hoogte * ratio_doel)
        x0, y0, zw, zh = (bron_breedte - snij_b) // 2, 0, snij_b, bron_hoogte
    else:
        snij_h = int(bron_breedte / ratio_doel)
        x0, y0, zw, zh = 0, (bron_hoogte - snij_h) // 2, bron_breedte, snij_h
    uit = bytearray(doel_breedte * doel_hoogte * 3)
    for dy in range(doel_hoogte):
        sy = y0 + (dy * zh) // doel_hoogte
        for dx in range(doel_breedte):
            sx = x0 + (dx * zw) // doel_breedte
            b = (sy * bron_breedte + sx) * 3
            d = (dy * doel_breedte + dx) * 3
            uit[d:d + 3] = rgb[b:b + 3]
    return uit


def maak_tegelbgr(pad, doel_breedte, doel_hoogte):
    """Bestand -> BGR-bytes in exact de tegelmaat."""
    Image = _pil()
    if Image is not None:
        try:
            from PIL import ImageOps
            with Image.open(pad) as im:
                im.seek(0)                            # GIF/WebP: eerste beeld
                im = ImageOps.exif_transpose(im)      # telefoonfoto's rechtop
                rgb, transparant = _op_zwart(im)
        except (OSError, ValueError) as e:
            raise BeeldFout(f"Kan {os.path.basename(pad)} niet lezen: {e}")
        tegel = _schaal_pil(rgb, doel_breedte, doel_hoogte, passend=transparant)
        return _naar_bgr(tegel.tobytes())

    ext = os.path.splitext(pad)[1].lower()
    if ext not in (".png", ""):
        raise BeeldFout(f"{os.path.basename(pad)}: " + GEEN_PILLOW)
    with open(pad, "rb") as f:
        data = f.read()
    try:
        rgb, bre, hg = decode_png(data)
    except PngFout as e:
        raise BeeldFout(f"PNG kan niet gelezen worden: {e}")
    return _naar_bgr(_schaal_zonder_pillow(rgb, bre, hg, doel_breedte, doel_hoogte))


# ---------------------------------------------------------------------------
# Emoji
# ---------------------------------------------------------------------------
def _emoji_lettertypen():
    if sys.platform.startswith("win"):
        windir = os.environ.get("WINDIR", r"C:\Windows")
        return [os.path.join(windir, "Fonts", "seguiemj.ttf")]
    if sys.platform == "darwin":
        return ["/System/Library/Fonts/Apple Color Emoji.ttc"]
    kandidaten = []
    for patroon in ("/usr/share/fonts/**/NotoColorEmoji*.ttf",
                    "/usr/local/share/fonts/**/NotoColorEmoji*.ttf",
                    os.path.expanduser("~/.local/share/fonts/**/NotoColorEmoji*.ttf"),
                    os.path.expanduser("~/.fonts/**/NotoColorEmoji*.ttf"),
                    "/usr/share/fonts/**/*[Ee]moji*.ttf"):
        kandidaten += sorted(glob.glob(patroon, recursive=True))
    return kandidaten


_lettertype_cache = None


def _laad_emoji_lettertype():
    """Kleuren-emojifonts bestaan vaak maar in vaste groottes (Noto: 109,
    Apple: 160 e.a.); probeer die eerst."""
    global _lettertype_cache
    if _lettertype_cache is not None:
        return _lettertype_cache
    from PIL import ImageFont
    for pad in _emoji_lettertypen():
        if not os.path.exists(pad):
            continue
        for grootte in (109, 160, 128, 96, 64):
            try:
                f = ImageFont.truetype(pad, grootte)
                f.getbbox("\U0001F600")
                _lettertype_cache = f
                return f
            except OSError:
                continue
    raise BeeldFout("Geen kleuren-emojilettertype gevonden. Linux: installeer "
                    "'fonts-noto-color-emoji' (Debian/Ubuntu) of 'noto-fonts-emoji'.")


def normaliseer_emoji(tekst):
    """Tk kan tekens buiten het basisvlak als UTF-16-surrogaatparen teruggeven."""
    try:
        return tekst.encode("utf-16", "surrogatepass").decode("utf-16").strip()
    except UnicodeError:
        return tekst.strip()


def maak_emoji_beeld(tekst, grootte, vulling=0.78):
    """Emoji -> PIL RGB-beeld van grootte x grootte, zwarte achtergrond."""
    Image = _pil()
    if Image is None:
        raise BeeldFout("Emoji: " + GEEN_PILLOW)
    from PIL import ImageDraw
    tekst = normaliseer_emoji(tekst)
    if not tekst:
        raise BeeldFout("Geen emoji ingevuld.")
    font = _laad_emoji_lettertype()
    l, t, r, b = font.getbbox(tekst)
    if r <= l or b <= t:
        raise BeeldFout("Dit teken kan niet getekend worden.")
    marge = 16
    doek = Image.new("RGBA", (r - l + 2 * marge, b - t + 2 * marge), (0, 0, 0, 0))
    # Wit als vulkleur: een lettertype zonder kleur geeft zo nog steeds een
    # zichtbare (witte) emoji op de zwarte tegel.
    ImageDraw.Draw(doek).text((marge - l, marge - t), tekst, font=font,
                              fill=(255, 255, 255, 255), embedded_color=True)
    vak = doek.getbbox()
    if not vak:
        raise BeeldFout("Dit teken staat niet in het emojilettertype.")
    emoji = doek.crop(vak)
    lanczos = getattr(Image, "Resampling", Image).LANCZOS
    schaal = grootte * vulling / max(emoji.width, emoji.height)
    emoji = emoji.resize((max(1, round(emoji.width * schaal)),
                          max(1, round(emoji.height * schaal))), lanczos)
    tegel = Image.new("RGBA", (grootte, grootte), (0, 0, 0, 255))
    tegel.alpha_composite(emoji, ((grootte - emoji.width) // 2, (grootte - emoji.height) // 2))
    return tegel.convert("RGB")


def beeld_naar_bgr(pil_beeld):
    """PIL RGB-beeld -> BGR-bytes voor de firmware."""
    return _naar_bgr(pil_beeld.convert("RGB").tobytes())


def kleur_uit_hoes(beeld):
    """Achtergrondkleur voor de Spotify-modus: een kenmerkende, verzadigde
    kleur uit de hoes, wat donkerder gemaakt zodat witte tekst leesbaar blijft."""
    import colorsys
    from PIL import Image
    klein = beeld.convert("RGB").resize((48, 48))
    palet = klein.quantize(colors=8, method=getattr(Image, "Quantize", Image).MEDIANCUT)
    kleuren = palet.getpalette()[:24]
    beste, beste_score = (60, 60, 70), -1.0
    for aantal, index in palet.getcolors() or []:
        r, g, b = kleuren[index * 3:index * 3 + 3]
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if v < 0.12:                      # bijna zwart: zegt niets over de hoes
            continue
        score = aantal * (0.25 + s) * (0.4 + v)
        if score > beste_score:
            beste, beste_score = (r, g, b), score
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in beste))
    r, g, b = colorsys.hsv_to_rgb(h, min(s, 0.75), min(max(v, 0.35), 0.55))
    return int(r * 255), int(g * 255), int(b * 255)


def maak_emoji_bgr(tekst, grootte):
    return _naar_bgr(maak_emoji_beeld(tekst, grootte).tobytes())


def png_bytes(pil_beeld):
    """Voor voorbeeldjes in Tk (tk.PhotoImage leest PNG; geen ImageTk nodig)."""
    buf = io.BytesIO()
    pil_beeld.save(buf, format="PNG")
    return buf.getvalue()


if __name__ == "__main__":
    # Zelftest zonder hardware.
    from png_decode import encode_png_24bit
    tmpmap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "__pycache__")
    os.makedirs(tmpmap, exist_ok=True)

    # 1) Effen PNG -> exacte BGR-omruil
    w, h = 64, 48
    rgb_bron = bytearray(bytes((128, 0, 64)) * (w * h))
    tmp = os.path.join(tmpmap, "selftest_effen.png")
    with open(tmp, "wb") as f:
        f.write(encode_png_24bit(rgb_bron, w, h))
    bgr = maak_tegelbgr(tmp, 151, 151)
    assert len(bgr) == 151 * 151 * 3, "verkeerde lengte"
    assert all(bgr[i:i + 3] == bytes((64, 0, 128)) for i in range(0, len(bgr), 3)), "RGB->BGR klopt niet"
    print("OK effen PNG -> 151x151 BGR")

    if heeft_pillow():
        from PIL import Image
        # 2) Volledig transparant rood vierkant met een dekkende stip: rand moet zwart zijn
        im = Image.new("RGBA", (100, 50), (255, 0, 0, 0))
        im.putpixel((50, 25), (0, 255, 0, 255))
        tmp2 = os.path.join(tmpmap, "selftest_transparant.png")
        im.save(tmp2)
        bgr = maak_tegelbgr(tmp2, 151, 151)
        assert bgr[0:3] == b"\x00\x00\x00", f"transparant werd niet zwart: {bytes(bgr[0:3])}"
        print("OK transparant -> zwart, passend")

        # 3) Emoji
        try:
            e = maak_emoji_beeld("\U0001F3A4", 151)
            kleuren = e.getcolors(151 * 151)
            assert e.getpixel((0, 0)) == (0, 0, 0)
            print(f"OK emoji 151x151, {len(kleuren) if kleuren else 'veel'} kleuren")
        except BeeldFout as fout:
            print("emoji overgeslagen:", fout)
    print("IMAGE_TOOLS SELFTEST OK")

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pure-Python PNG-decodeer met de standaardbibliotheek (zlib) — geen Pillow nodig.

Ondersteunt 8- en 16-bitbeelden in alle vijf kleurtypes (grijs, RGB, palet,
grijs+alpha, RGBA); niet verweven (interlaced) beelden worden afgewezen.
Uitvoer: platte bytearray met R,B,G-bytes per pixel + (breedte, hoogte).

Bron: het PNG-formaat (W3C/ISO), gerealiseerd zoals in de specificatie staat:
chunk-layout, deflate-compressie van scanlines en vijf filtertypes.
"""

import zlib


class PngFout(Exception):
    """PNG-kon niet gedecodeerd worden."""


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png(data: bytes):
    """PNG-byltes -> (rgb bytearray, breedte, hoogte). RGB-volgorde (geen BGR)."""
    if len(data) < 8 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise PngFout("geen geldige PNG-header")

    pos = 8
    ihdr = None
    idat = bytearray()
    plte = None       # palet (RGB-tuples)
    trns = None       # alpha-transparantie-index
    while pos + 8 <= len(data):
        lengte = int.from_bytes(data[pos:pos+4], "big")
        chunktype = data[pos+4:pos+8]
        body = data[pos+8:pos+8+lengte]
        crc = int.from_bytes(data[pos+8+lengte:pos+12+lengte], "big")
        if zlib.crc32(chunktype + body) & 0xFFFFFFFF != crc:
            raise PngFout(f"ongeldige CRC in chunk {chunktype!r}")
        pos += 12 + lengte
        if chunktype == b"IHDR":
            if len(body) != 13:
                raise PngFout("IHDR te kort")
            ihdr = (int.from_bytes(body[0:4], "big"),    # breedte
                    int.from_bytes(body[4:8], "big"),    # hoogte
                    body[8],                              # bitdiepte
                    body[9],                              # kleurttype
                    body[10], body[11], body[12])         # compressie, filter, interlace
        elif chunktype == b"PLTE":
            plte = [body[i:i+3] for i in range(0, len(body), 3)]
        elif chunktype == b"tRNS":
            trns = body
        elif chunktype == b"IDAT":
            idat += body
        elif chunktype == b"IEND":
            break

    if ihdr is None:
        raise PngFout("geen IHDR-chunk")
    bre, hg, bitdiepte, kleurtype, comp, filt, interlace = ihdr
    if bre == 0 or hg == 0:
        raise PngFout("breedte/hoogte nul")
    if interlace != 0:
        raise PngFout("interlacing (Adam7) wordt niet ondersteund")
    if bitdiepte not in (8, 16):
        raise PngFout(f"bitdiepte {bitdiepte} niet ondersteund")

    uncompressed = zlib.decompress(bytes(idat))

    # Bytes per scanline
    if kleurtype == 0:      # grijs
        nkanalen = 1
    elif kleurtype == 2:    # RGB
        nkanalen = 3
    elif kleurtype == 3:    # palet
        nkanalen = 1
    elif kleurtype == 4:    # grijs + alpha
        nkanalen = 2
    else:                   # RGBA
        nkanalen = 4
    bytes_per_pixel = (bitdiepte // 8) * nkanalen
    if bitdiepte < 8:
        raise PngFout("bitdiepte <8 niet ondersteund")
    scanlijn_grootte = bre * bytes_per_pixel
    if len(uncompressed) != hg * (scanlijn_grootte + 1):
        raise PngFout("IDAT-lengte klopt niet met IHDR")

    # Filters ontdoen, per scanline. Up/Average/Paeth rekenen met de al
    # HERSTELDE vorige regel (niet met de gefilterde bytes uit de stroom).
    bpp = bytes_per_pixel
    vorige = bytearray(scanlijn_grootte)          # regel "boven" de eerste = nullen
    rgb = bytearray(bre * hg * 3)
    stap = bitdiepte // 8                         # 16-bit: neem de hoge byte

    # Transparantie (tRNS): per paletkleur een alpha, of één "doorzichtige" kleur
    pal_alpha = bytes(trns) if (kleurtype == 3 and trns) else b""
    sleutel = None
    if trns and kleurtype == 0 and len(trns) >= 2:
        sleutel = (int.from_bytes(trns[0:2], "big") >> (8 * (stap - 1)),)
    elif trns and kleurtype == 2 and len(trns) >= 6:
        sleutel = tuple(int.from_bytes(trns[k:k + 2], "big") >> (8 * (stap - 1)) for k in (0, 2, 4))

    def op_zwart(waarde, alpha):
        return (waarde * alpha + 127) // 255

    for y in range(hg):
        basis = y * (scanlijn_grootte + 1)
        filtertype = uncompressed[basis]
        scan = uncompressed[basis + 1:basis + 1 + scanlijn_grootte]
        regel = bytearray(scanlijn_grootte)
        if filtertype == 0:                                  # None
            regel[:] = scan
        elif filtertype == 1:                                # Sub
            for i in range(scanlijn_grootte):
                a = regel[i - bpp] if i >= bpp else 0
                regel[i] = (scan[i] + a) & 0xFF
        elif filtertype == 2:                                # Up
            for i in range(scanlijn_grootte):
                regel[i] = (scan[i] + vorige[i]) & 0xFF
        elif filtertype == 3:                                # Average
            for i in range(scanlijn_grootte):
                a = regel[i - bpp] if i >= bpp else 0
                regel[i] = (scan[i] + ((a + vorige[i]) >> 1)) & 0xFF
        elif filtertype == 4:                                # Paeth
            for i in range(scanlijn_grootte):
                a = regel[i - bpp] if i >= bpp else 0
                c = vorige[i - bpp] if i >= bpp else 0
                regel[i] = (scan[i] + _paeth(a, vorige[i], c)) & 0xFF
        else:
            raise PngFout(f"onbekend filtertype {filtertype}")
        vorige = regel

        px = regel[0::stap] if stap > 1 else regel           # 8 bits per kanaal
        d = y * bre * 3
        for x in range(bre):
            if kleurtype == 2:                               # RGB
                r, g, b = px[x * 3:x * 3 + 3]
                a = 0 if sleutel == (r, g, b) else 255
            elif kleurtype == 0:                             # grijs
                r = g = b = px[x]
                a = 0 if sleutel == (r,) else 255
            elif kleurtype == 3:                             # palet
                if not plte:
                    raise PngFout("paletloos PNG-bestand")
                idx = px[x]
                r, g, b = plte[idx] if idx < len(plte) else b"\x00\x00\x00"
                a = pal_alpha[idx] if idx < len(pal_alpha) else 255
            elif kleurtype == 4:                             # grijs + alpha
                r = g = b = px[x * 2]
                a = px[x * 2 + 1]
            else:                                            # RGBA
                r, g, b, a = px[x * 4:x * 4 + 4]
            if a != 255:                                     # transparant -> op zwart
                r, g, b = op_zwart(r, a), op_zwart(g, a), op_zwart(b, a)
            rgb[d + x * 3] = r
            rgb[d + x * 3 + 1] = g
            rgb[d + x * 3 + 2] = b
    return rgb, bre, hg


def encode_png_24bit(rgb, breedte, hoogte):
    """Maak een 8-bit RGB-PNG (voor de selftest en eventueel preview)."""
    compressed = bytearray()
    scanlijn_grootte = breedte * 3
    for y in range(hoogte):
        compressed.append(0)   # filter None
        start = y * scanlijn_grootte
        compressed += rgb[start:start + scanlijn_grootte]
    raw = zlib.compress(bytes(compressed))

    def chunk(tag, body):
        crc = zlib.crc32(tag + body) & 0xFFFFFFFF
        return len(body).to_bytes(4, "big") + tag + body + crc.to_bytes(4, "big")

    ihdr = (breedte.to_bytes(4, "big") + hoogte.to_bytes(4, "big")
            + bytes((8, 2, 0, 0, 0)))          # 8-bit RGB, geen interlace
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", raw)
            + chunk(b"IEND", b""))


if __name__ == "__main__":
    # Zelftest: roundtrip van een gegenereerd afbeeldingspatroon.
    w, h = 37, 21
    patroon = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            o = (y * w + x) * 3
            patroon[o], patroon[o+1], patroon[o+2] = (x * 7) & 0xFF, (y * 11) & 0xFF, (x ^ y) & 0xFF
    png_bytes = encode_png_24bit(patroon, w, h)
    terug, br, hg = decode_png(png_bytes)
    assert (br, hg) == (w, h), "afmetingen kloppen niet"
    assert bytes(terug) == bytes(patroon), "pixels komen niet overeen"
    print(f"SELFTEST OK: {w}x{h} PNG roundtrip ({len(png_bytes)} bytes)")

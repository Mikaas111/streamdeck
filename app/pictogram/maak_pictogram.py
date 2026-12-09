#!/usr/bin/env python3
"""Maakt het app-pictogram (een streamdeck met 3x2 gekleurde tegels) in de
formaten die elk OS wil: PNG (Linux, venster), ICO (Windows), ICNS (macOS).
Alleen opnieuw draaien als het ontwerp verandert; de bestanden staan erbij."""

import os

from PIL import Image, ImageDraw

HIER = os.path.dirname(os.path.abspath(__file__))
KLEUREN = ["#2d6cdf", "#c94f4f", "#3d9a5f", "#b07f2e", "#7a4fb0", "#2e8b8b"]


def teken(grootte=1024):
    s = 4                                   # supersampling voor gladde randen
    g = grootte * s
    im = Image.new("RGBA", (g, g), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    marge = int(g * 0.06)
    d.rounded_rectangle((marge, int(g * 0.16), g - marge, g - int(g * 0.16)),
                        radius=int(g * 0.12), fill="#1b1f29")
    kol, rij, afstand = 3, 2, int(g * 0.035)
    x0, y0 = int(g * 0.15), int(g * 0.25)
    breed = (g - 2 * x0 - (kol - 1) * afstand) // kol
    hoog = (g - 2 * y0 - (rij - 1) * afstand) // rij
    tegel = min(breed, hoog)
    x0 = (g - (kol * tegel + (kol - 1) * afstand)) // 2
    y0 = (g - (rij * tegel + (rij - 1) * afstand)) // 2
    for i, kleur in enumerate(KLEUREN):
        x = x0 + (i % kol) * (tegel + afstand)
        y = y0 + (i // kol) * (tegel + afstand)
        d.rounded_rectangle((x, y, x + tegel, y + tegel), radius=int(tegel * 0.18), fill=kleur)
    return im.resize((grootte, grootte), Image.LANCZOS)


if __name__ == "__main__":
    groot = teken(1024)
    groot.resize((256, 256), Image.LANCZOS).save(os.path.join(HIER, "streamdeck.png"))
    groot.save(os.path.join(HIER, "streamdeck.ico"),
               sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    groot.save(os.path.join(HIER, "streamdeck.icns"))
    print("pictogrammen gemaakt in", HIER)

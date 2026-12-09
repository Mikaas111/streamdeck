# -*- coding: utf-8 -*-
"""Versienummers. Een nieuwe versie uitbrengen:

1. APP_VERSIE één hoger (en FIRMWARE_VERSIE als de firmware veranderde; die
   moet gelijk zijn aan "OK STREAMDECK <n>" in src/main.cpp).
2. Committen en pushen, dan een tag:  git tag v<APP_VERSIE> && git push --tags
3. GitHub Actions bouwt de app voor Windows, macOS en Linux plus de firmware en
   zet ze in een release. De knop "Updates…" in de app vindt die.
"""

APP_VERSIE = 4
FIRMWARE_VERSIE = 12
REPO = "Mikaas111/streamdeck"

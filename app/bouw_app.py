#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bouwt de StreamDeck-app als gewoon programma voor DIT besturingssysteem en
installeert het. Daarna is Python niet meer nodig om de app te gebruiken.

    python3 bouw_app.py                 # bouwen en installeren
    python3 bouw_app.py --alleen-bouwen # alleen bouwen (resultaat in de bouwmap)

Waar komt hij te staan:
    Windows  %LOCALAPPDATA%\\Programs\\StreamDeck\\StreamDeck.exe  + Startmenu
    macOS    ~/Applications/StreamDeck.app                       (Launchpad, Spotlight)
    Linux    ~/.local/share/streamdeck-app/StreamDeck            + app-menu

Bouwen kan alleen voor het OS waarop je het draait (PyInstaller bouwt niet
voor andere systemen): draai dit dus op elke computer één keer. Het script
maakt een eigen bouwomgeving (venv) en haalt daarin PyInstaller en de
pakketten uit requirements.txt op; je eigen Python blijft onaangeroerd.
"""

import os
import shutil
import subprocess
import sys
import time
import venv

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
from acties import os_naam          # noqa: E402
from systeem import EenInstantie    # noqa: E402

OS = os_naam()


def bouwmap():
    if os.environ.get("STREAMDECK_BOUWMAP"):         # bijv. in GitHub Actions
        return os.path.abspath(os.environ["STREAMDECK_BOUWMAP"])
    if OS == "win":
        basis = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif OS == "mac":
        basis = os.path.expanduser("~/Library/Caches")
    else:
        basis = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(basis, "streamdeck-bouw")


BOUW = bouwmap()
VENV = os.path.join(BOUW, "venv")


def venv_python():
    if OS == "win":
        return os.path.join(VENV, "Scripts", "python.exe")
    return os.path.join(VENV, "bin", "python")


def stap(tekst):
    print(f"\n==> {tekst}", flush=True)


def maak_bouwomgeving():
    if not os.path.exists(venv_python()):
        stap(f"bouwomgeving maken in {VENV}")
        venv.EnvBuilder(with_pip=True, clear=True).create(VENV)
    stap("PyInstaller en pakketten installeren in de bouwomgeving")
    subprocess.check_call([venv_python(), "-m", "pip", "install", "--quiet", "--upgrade",
                           "pip", "pyinstaller>=6",
                           "-r", os.path.join(HIER, "requirements.txt")])
    # Tk moet in de Python zitten waarmee gebouwd wordt.
    r = subprocess.run([venv_python(), "-c", "import tkinter"], capture_output=True, text=True)
    if r.returncode != 0:
        hint = {"linux": "sudo apt install python3-tk",
                "mac": "gebruik Python van python.org of: brew install python-tk",
                "win": "installeer Python opnieuw van python.org met 'tcl/tk' aangevinkt"}[OS]
        sys.exit(f"Deze Python heeft geen Tk (tkinter). Oplossing: {hint}")


def bouw():
    stap("app bouwen (dit duurt een minuut of twee)")
    dist = os.path.join(BOUW, "dist")
    pictogrammen = os.path.join(HIER, "pictogram")
    cmd = [venv_python(), "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
           "--onedir", "--name", "StreamDeck",
           "--add-data", f"{pictogrammen}{os.pathsep}pictogram",
           # esptool (firmware flashen vanuit 'Updates…') heeft zijn
           # stub-bestanden nodig; certifi voor HTTPS naar GitHub.
           "--collect-data", "esptool", "--collect-data", "certifi",
           "--collect-data", "sv_ttk",                     # thema: Tcl-bestanden en plaatjes
           "--distpath", dist, "--workpath", os.path.join(BOUW, "werk"),
           "--specpath", BOUW]
    if OS == "win":
        cmd += ["--icon", os.path.join(pictogrammen, "streamdeck.ico")]
    elif OS == "mac":
        cmd += ["--icon", os.path.join(pictogrammen, "streamdeck.icns"),
                "--osx-bundle-identifier", "nl.streamdeck.app"]
    cmd.append(os.path.join(HIER, "streamdeck_app.py"))
    subprocess.check_call(cmd)
    if OS == "mac":
        return os.path.join(dist, "StreamDeck.app")
    return os.path.join(dist, "StreamDeck")


def installeer(gebouwd):
    if OS == "win":
        doel = os.path.join(os.environ["LOCALAPPDATA"], "Programs", "StreamDeck")
        exe = os.path.join(doel, "StreamDeck.exe")
    elif OS == "mac":
        doel = os.path.expanduser("~/Applications/StreamDeck.app")
        exe = os.path.join(doel, "Contents", "MacOS", "StreamDeck")
    else:
        basis = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        doel = os.path.join(basis, "streamdeck-app")
        exe = os.path.join(doel, "StreamDeck")

    stap(f"installeren in {doel}")
    if os.path.exists(doel):
        shutil.rmtree(doel)
    shutil.copytree(gebouwd, doel, symlinks=True)

    stap("menu-item en starten bij inloggen instellen")
    subprocess.check_call([exe, "--installeer"])
    return doel, exe


def stop_draaiende_app():
    """True als er een app draaide (en die nu dicht is)."""
    if not EenInstantie._is_streamdeck_app():
        return False
    stap("de draaiende StreamDeck-app vragen af te sluiten")
    EenInstantie.vraag_stoppen()
    for _ in range(40):
        time.sleep(0.25)
        if not EenInstantie._is_streamdeck_app():
            time.sleep(0.5)                  # even tijd om de poort los te laten
            return True
    sys.exit("De StreamDeck-app draait nog (oudere versie?). Sluit hem af met de knop "
             "'Afsluiten' in het venster en draai dit script opnieuw.")


def start_app(doel, exe, verborgen):
    args = ["--verborgen"] if verborgen else []
    if OS == "mac":
        cmd = ["open", "-a", doel] + (["--args"] + args if args else [])
        subprocess.Popen(cmd)
    elif OS == "win":
        subprocess.Popen([exe] + args, creationflags=0x00000008 | 0x00000200)
    else:
        subprocess.Popen([exe] + args, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    alleen_bouwen = "--alleen-bouwen" in sys.argv
    maak_bouwomgeving()
    gebouwd = bouw()
    if alleen_bouwen:
        stap(f"klaar: {gebouwd}")
        return
    draaide = stop_draaiende_app()           # pas na het bouwen: zo kort mogelijk weg
    doel, exe = installeer(gebouwd)
    # Draaide hij al, dan weer op de achtergrond starten; anders met venster.
    start_app(doel, exe, verborgen=draaide)
    waar = {"win": "het Startmenu", "mac": "Launchpad of de map Programma's (in je thuismap)",
            "linux": "het app-menu"}[OS]
    stap("klaar! De app draait " + ("weer op de achtergrond." if draaide else "nu.")
         + f" Later starten kan vanuit {waar}.")
    print(f"   (programma: {exe})")


if __name__ == "__main__":
    main()

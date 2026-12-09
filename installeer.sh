#!/bin/sh
# StreamDeck-app installeren of bijwerken op macOS en Linux:
#
#     curl -fsSL https://raw.githubusercontent.com/Mikaas111/streamdeck/main/installeer.sh | sh
#
# Haalt de nieuwste versie van GitHub, zet hem op de vaste plek en maakt een
# menu-item (Linux) en starten bij inloggen aan. Geen beheerdersrechten nodig.
#   macOS:  ~/Applications/StreamDeck.app
#   Linux:  ~/.local/share/streamdeck-app  (+ app-menu)
set -eu

REPO="Mikaas111/streamdeck"

fout() { printf 'Fout: %s\n' "$1" >&2; exit 1; }

os=$(uname -s)
arch=$(uname -m)
case "$os" in
  Darwin)
    if [ "$arch" = "arm64" ]; then pakket="StreamDeck-macos-arm64.zip"
    else pakket="StreamDeck-macos-x86_64.zip"; fi
    doel="$HOME/Applications/StreamDeck.app"
    exe="$doel/Contents/MacOS/StreamDeck"
    ;;
  Linux)
    [ "$arch" = "x86_64" ] || fout "er is alleen een versie voor x86_64 (deze computer: $arch)"
    pakket="StreamDeck-linux.tar.gz"
    doel="${XDG_DATA_HOME:-$HOME/.local/share}/streamdeck-app"
    exe="$doel/StreamDeck"
    ;;
  *)
    fout "dit script is voor macOS en Linux; gebruik op Windows StreamDeck-Setup.exe"
    ;;
esac

command -v curl >/dev/null 2>&1 || fout "curl ontbreekt"
werk=$(mktemp -d)
trap 'rm -rf "$werk"' EXIT INT TERM

echo "StreamDeck downloaden ($pakket)…"
curl -fL --progress-bar "https://github.com/$REPO/releases/latest/download/$pakket" -o "$werk/$pakket" \
  || fout "downloaden mislukt"

mkdir -p "$werk/uit"
if [ "$os" = "Darwin" ]; then
  ditto -x -k "$werk/$pakket" "$werk/uit"
  nieuw="$werk/uit/StreamDeck.app"
else
  tar -xzf "$werk/$pakket" -C "$werk/uit"
  nieuw="$werk/uit/StreamDeck"
fi
[ -e "$nieuw" ] || fout "het pakket ziet er niet uit als de app"

# Draait hij al? Dan netjes laten afsluiten (laat de streamdeck los).
if [ -x "$exe" ]; then
  "$exe" --stop >/dev/null 2>&1 || true
  # Oudere versies kennen --stop nog niet: dan gewoon afsluiten.
  pkill -TERM -f "^$exe" >/dev/null 2>&1 || true
  sleep 1
fi

echo "Installeren in $doel…"
mkdir -p "$(dirname "$doel")"
rm -rf "$doel.oud"
[ -e "$doel" ] && mv "$doel" "$doel.oud"
mv "$nieuw" "$doel"
rm -rf "$doel.oud"

# Menu-item en starten bij inloggen (dat regelt de app zelf).
"$exe" --installeer >/dev/null 2>&1 || true

if [ "$os" = "Linux" ]; then
  # De streamdeck is een seriële poort; daarvoor moet je meestal in de groep
  # dialout (Debian/Ubuntu/Fedora) of uucp (Arch) zitten.
  groep=""
  for p in /dev/ttyACM*; do
    [ -e "$p" ] && groep=$(stat -c %G "$p") && break
  done
  [ -n "$groep" ] || groep=$(getent group dialout >/dev/null 2>&1 && echo dialout || echo uucp)
  if getent group "$groep" >/dev/null 2>&1 && ! id -nG | tr ' ' '\n' | grep -qx "$groep"; then
    echo
    echo "Let op: om de streamdeck te mogen gebruiken moet je in de groep '$groep'."
    echo "Voer dit één keer uit en log daarna opnieuw in:"
    echo "    sudo usermod -aG $groep \"\$USER\""
  fi
  nohup "$exe" >/dev/null 2>&1 &
else
  open "$doel"
fi

echo
echo "Klaar. StreamDeck draait en start voortaan bij het inloggen."
echo "Bijwerken kan later met de knop Updates in de app."

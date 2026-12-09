# StreamDeck (ESP32-S3)

Een zelfgebouwde streamdeck met 8 tegels (4×2): een ESP32-S3 met een 3,5"-touchscreen dat zich op de computer aanmeldt als USB-toetsenbord en als serieel kanaal. Werkt op Windows, macOS en Linux, ook achter een KVM-switch.

## Wat kan een tegel?

| Soort | Voorbeeld (actietekst) | Werkt zonder app? |
|---|---|---|
| Toetscombinatie | `ctrl+c`, `alt+tab`, `ctrl+shift+esc`, `f5` | ja |
| Toets per OS | `mod+v` = Ctrl+V op Windows/Linux, Cmd+V op een Mac | ja (zonder app: altijd Ctrl) |
| Volume / muziek | `volup`, `voldown`, `mute`, `playpause`, `next`, `prev`, `stop`, `ff`, `rew` | ja |
| Microfoon dempen | `mic` | nee |
| Programma / map / website | `open:firefox`, `open:Spotify`, `open:https://youtube.com` | nee |

- Toetsen en volume/muziek stuurt de streamdeck zelf als toetsenbord. Elke computer begrijpt dat meteen, zonder extra software.
- `mic` en `open:` voert de app uit op de computer waar de streamdeck op dat moment aan hangt. Draait de app daar niet, dan krijgt de tegel bij het indrukken een rode rand.
- Houd je een volumetegel ingedrukt, dan blijft het volume veranderen.
- In de app kies je dit allemaal uit een lijstje. De actietekst hierboven hoef je alleen te kennen als je hem zelf wilt typen.

`ff` en `rew` (vooruit- en terugspoelen) zijn officiële mediatoetsen, maar niet elke muziekspeler reageert erop.

## Plaatjes, emoji en pictogrammen

- **Pictogram:** kies je een actie zoals microfoon, volume, afspelen of een programma, dan zet de app er bij het opslaan vanzelf een passend pictogram op. Bij een programma is dat zijn eigen icoon (Firefox, Spotify, ...), bij een website een wereldbol en bij een map een mapje. Uitzetten kan met het vinkje in het tegelvenster, en de knop **Pictogram** zet hem later alsnog.
- **Eigen plaatje of emoji:** vervangt het pictogram. Transparante delen worden zwart. Een foto wordt vierkant bijgesneden; een logo met transparante achtergrond past er in zijn geheel op.
- **Rode streep = gedempt:** een tegel voor "Microfoon dempen" of "Geluid aan/uit" krijgt een rode streep zolang de microfoon of het geluid van die computer uit staat. Dat werkt ook als je dempt met het toetsenbord, via de taakbalk of in een ander programma: de app kijkt elke seconde. De streep werkt alleen als de app op die computer draait. Op Windows heb je daarvoor `pycaw` nodig; de gebouwde app heeft dat al aan boord.

## Strook onder de tegels

Zet je **Strook** aan in de app, dan schuiven de tegels naar boven en komt eronder:

```
[🎤] [🔊] 60%   Titel van het nummer             [albumhoes]
                Artiest
```

Zet je hem weer uit, of hangt de streamdeck aan een computer zonder app, dan gaan de tegels terug naar het midden.

**Pictogrammen:** rood bij activiteit, grijs als er niets is.
- **Windows en Linux:** rood zolang er echt geluid is, dus als je praat of als er muziek klinkt.
  - De speaker meet alleen zolang dat apparaat iets afspeelt.
  - De microfoon meet alleen zolang een ander programma hem gebruikt, zoals tijdens bellen of opnemen. De app luistert dus nooit uit zichzelf mee.
- **macOS:** rood zolang het apparaat in gebruik is, net als het oranje puntje van macOS. Live geluid meten kan daar niet zonder extra software.

**Volume:** naast de speaker staat de stand van je volumeschuif in procent. Een streep door de speaker betekent dat het geluid uit staat.

**Wat er nu speelt:** titel (24 px) en artiest (16 px) staan naast de pictogrammen, met de albumhoes van 72×72 rechts. Accenten en bijvoorbeeld Japanse tekens worden goed getoond. Bij pauze of stilte verdwijnt dit.
- **Rollen zoals in Spotify:** past een titel of artiest niet, dan staat hij 2 s stil en rolt hij daarna naar links tot het begin er weer staat, met een korte tussenruimte. Titel en artiest rollen los van elkaar.
- Dat rollen doet de streamdeck helemaal zelf, zonder app of USB-verkeer. Elke regel wordt één keer getekend; daarna schuift alleen het zichtbare stuk.
- Linux: elke speler met MPRIS, zoals Spotify, Firefox en VLC.
- Windows: de mediabediening van Windows.
- macOS: alleen Spotify. Bij de eerste keer vraagt macOS toestemming om Spotify te bedienen.
- De hoes wordt één keer per nummer opgehaald en komt alleen in het werkgeheugen van de streamdeck.

**Instellen…** (naast het vinkje): kies welke microfoon en welke speakers de strook volgt, of "Niets" (minstens één). "Standaard" volgt je systeeminstelling. Hier zet je ook "wat er nu speelt" aan of uit.

**Verbruik:** zonder streamdeck 0%. Speelt er niets, dan ook bijna niets (gemeten 0,03%). Tijdens het afspelen kost het meten op Linux ongeveer 0,8% van één kern. Er gaat alleen iets naar de streamdeck als een pictogram van kleur wisselt, het volume verandert of er een ander nummer begint. Op macOS gaat het via CoreAudio binnen de app zelf, zonder hulpprogramma's. De hulpprocessen (`pactl`, `parec`, `dbus-monitor`) stoppen altijd mee met de app, ook als die crasht.

**Getest:** alles op Linux. Windows (pycaw, winrt) en macOS (CoreAudio, Spotify) zijn gebouwd maar nog niet op een echte machine geprobeerd. Lukt iets niet, kijk dan in het logboek; zie "Problemen".

## Spotify-modus (muziekbediening)

Het "nu speelt"-vak in de strook heeft altijd een rand: het is een knop. Tik erop en de streamdeck wordt een muziekbediening, zoals CarPlay of de Spotify Car Thing:

```
 (<)
 +--------+   Titel (groot)
 |  hoes  |   Artiest
 +--------+
 1:23  ========o-----------------------------  3:45
 [geluid uit] [-]   [vorige] [ ▶ / ❚❚ ] [volgende]   [+]  45%
```

- **Achtergrond:** een kleurverloop op basis van de albumhoes.
- **Gepauzeerd:** het nummer blijft staan, met de juiste positie. In de normale strook verdwijnt het bij pauze.
- **Knoppen:** play/pauze, vorige, volgende, geluid aan/uit, volume zachter/harder (ingedrukt houden herhaalt). Die gaan als gewone mediatoetsen direct naar de computer, en werken dus overal hetzelfde.
- **Tijdlijn:** de positie loopt vanzelf door. Veeg of tik erop om naar die plek in het nummer te springen.
  - Linux: via MPRIS.
  - Windows: via de mediabediening.
  - macOS: via Spotify.
- **Terug** (linksboven): terug naar de tegels.

**Zuinig:** de Spotify-modus doet alleen iets zolang hij open is.
- Daarbuiten tekent de streamdeck niets extra, loopt er geen tijdlijn, en leest de app geen positie en maakt geen grote hoes.
- Gemeten in de normale modus: 0% CPU.
- Ook in de Spotify-modus is het weinig. De positie loopt op de streamdeck zelf door, en de app stuurt alleen iets bij een ander nummer, play/pauze of verspringen. Op Windows en macOS kijkt de app één keer per seconde, alleen zolang de modus open is.

## Per computer eigen tegels

Elke computer met de app krijgt zijn eigen set van 8 tegels: labels, acties en plaatjes.

### Elk deck werkt meteen

Elke computer bewaart zijn eigen tegels ook lokaal, in de map `tegels` naast het logboek. Die lokale kopie telt. Sluit je een streamdeck aan, ook een andere of een nieuwe, dan vergelijkt de app het deck met de kopie en zet hij alleen wat anders is erop. Als alles al klopt, kost dat maar een fractie van een seconde. Bij een nieuw deck duurt het een paar seconden.

- **Eerste keer:** heeft een computer nog geen lokale kopie, dan neemt de app de tegels over van het eerste deck waar ze al op staan. Hij leest dan ook de plaatjes terug; daarvoor is firmware 9 nodig.
- **Leeg deck:** een leeg deck wordt nooit overgenomen. Anders zou de app daarna een ander deck leegmaken.
- **Wijzigen:** wat je in de app aan je eigen tegels verandert, komt op het deck en in de lokale kopie.
- **Andere computer bewerken:** pas je via "Tegels van" de tegels van een andere computer aan, dan verandert alleen het deck. Heeft die computer zelf de app, dan zet die bij het verbinden zijn eigen kopie terug. Pas ze dus liever op die computer zelf aan.
- **Standaard:** die set staat alleen op het deck zelf en hoort bij geen enkele computer.

### Profielen op het deck

- **Standaard**: de set voor computers zonder app. De streamdeck toont hem ook direct na het omschakelen van de KVM, tot de app op de nieuwe computer zich meldt (meestal 1 à 2 seconden).
- **Nieuwe computer**: de eerste keer dat de app zich meldt, krijgt die computer een kopie van Standaard. Daarna pas je hem los van de rest aan.
- **Plek**: er is ruimte voor 5 computers plus Standaard. Een zesde computer gebruikt Standaard; de app meldt dat. Ook met alle plaatjes gevuld (48 stuks van 112×112, ongeveer 1,8 MB) past alles in de 3,4 MB opslag.
- **Andere sets bewerken**: kies bij "Tegels van" in de app Standaard of een andere computer. De streamdeck toont die tegels zolang het venster open is.
- **Oude computer opruimen**: kies hem bij "Tegels van" en klik **Verwijderen**.
- **Herkenning**: de streamdeck herkent een computer aan een vaste ID die de app bij de eerste start maakt (opgeslagen in `instellingen.json`). Een andere computernaam of een verhuisde app-map maakt dus niet uit.

## De app installeren

Er zijn twee manieren. Beide zetten de app tussen je gewone programma's en laten hem starten bij inloggen.

### A. Als gewoon programma (aangeraden)

Op elke computer één keer, in de map `app/`:
```
python3 bouw_app.py
```
Op Windows: `py bouw_app.py`. Daarvoor is één keer Python nodig, met daarna verder niets. Het script maakt een losstaand programma en installeert het:

| | Waar | Starten via |
|---|---|---|
| Windows | `%LOCALAPPDATA%\Programs\StreamDeck\` | Startmenu → StreamDeck |
| macOS | `~/Applications/StreamDeck.app` | Launchpad, Spotlight, Programma's |
| Linux | `~/.local/share/streamdeck-app/` | App-menu → StreamDeck |

Het programma heeft het StreamDeck-pictogram. Een nieuwe versie installeer je door het script opnieuw te draaien: het sluit de draaiende app zelf af en start daarna de nieuwe.

- **macOS:** het programma is niet ondertekend door Apple. Komt er een waarschuwing, klik dan met rechts op StreamDeck in Programma's en kies **Open**.
- **Bouwen per OS:** een Windows-programma bouw je op Windows en een Mac-programma op een Mac. Het script gebruikt een eigen bouwomgeving, dus je eigen Python blijft onaangeroerd.

### B. Met Python (zonder bouwen)

Op elke computer achter de KVM één keer:

1. Kopieer de map `app/` naar die computer (bijvoorbeeld naar je thuismap).
2. Installeer Python 3.10 of nieuwer en de pakketten (zie per OS hieronder).
3. Start de app één keer: `python3 streamdeck_app.py`. Op Windows kan dat ook door te dubbelklikken op `StreamDeck.pyw`.

Bij die eerste start zet de app zichzelf aan om te starten bij inloggen, en zet hij zichzelf tussen je programma's: in het app-menu (Linux), het Startmenu (Windows) of `~/Applications` (macOS). Bij inloggen start hij zonder venster en verbindt hij vanzelf met de streamdeck zodra die er is. Je zet het weer uit met het vinkje "Start bij inloggen".

Sluit je het venster, dan draait de app op de achtergrond door. Je haalt het venster terug door de app opnieuw te starten, via het menu of het Startmenu, of op macOS via het Dock-icoon. Helemaal stoppen doe je met de knop **Afsluiten**.

### Windows 10/11
```
py -m pip install -r requirements.txt
```
Installeer Python van python.org en vink "Add python.exe to PATH" aan. Windows heeft geen extra drivers nodig. `pycaw` maakt microfoon dempen sneller; zonder pycaw gaat het via PowerShell en duurt het een seconde of twee.

### macOS
```
python3 -m pip install -r requirements.txt
```
Gebruik Python van python.org (heeft Tk ingebouwd), of Homebrew met `brew install python-tk`.

- Bij de eerste keer insteken vraagt macOS misschien om het toetsenbord te identificeren. Sluit dat venster gewoon.
- Microfoon dempen zet het invoervolume op 0, en bij nogmaals drukken terug.
- Bij `open:` vul je de naam van de app in, bijvoorbeeld `open:Spotify`.

### Linux
```
sudo apt install python3-tk python3-serial python3-pil fonts-noto-color-emoji
sudo usermod -aG dialout $USER     # daarna opnieuw inloggen
```
- Microfoon dempen gaat via PipeWire (`wpctl`), PulseAudio (`pactl`) of ALSA.
- `open:spotify` vindt ook Flatpak- en Snap-apps via het menu.

## Updates

Klik in de app op **Updates…**. De app kijkt in de nieuwste release op GitHub en werkt bij wat je aanvinkt:

- **App:** de nieuwe versie wordt naast de huidige uitgepakt. Daarna sluit de app af, wisselt hij de mappen om en start hij de nieuwe versie. Dat werkt alleen voor de geïnstalleerde app. Draai je hem vanuit de broncode, gebruik dan `git pull`.
- **Firmware:** de streamdeck die nu verbonden is, gaat naar zijn flashmodus. De app zet de nieuwe firmware erop en de streamdeck start opnieuw op. Dat duurt ongeveer 25 seconden; haal hem in die tijd niet los. Tegels, plaatjes en kalibratie blijven staan. Met "opnieuw flashen" kun je ook dezelfde versie er nog een keer op zetten, bijvoorbeeld bij een tweede deck.

**Privé-repo:** zolang de repo privé is, heeft de app een GitHub-token nodig dat de repo mag lezen. Klik in het Updates-venster op **Token maken…**:

1. Kies bij "Repository access" **Only select repositories** en dan deze repo.
2. Zet bij "Permissions" **Contents** op **Read-only**.
3. Plak het token in de app.

Het token staat daarna alleen lokaal in `instellingen.json` en kan niets veranderen. Wordt de repo openbaar, dan is geen token nodig.

**Nieuwe versie uitbrengen:**

1. Verhoog `APP_VERSIE` in `app/versie.py`. Veranderde de firmware, verhoog dan ook `FIRMWARE_VERSIE` en het nummer achter `OK STREAMDECK` in `src/main.cpp`.
2. Commit en push.
3. Maak een tag en push die:
   ```
   git tag v<APP_VERSIE>
   git push --tags
   ```

GitHub Actions bouwt dan de app voor Linux, Windows en macOS (Apple-chip en Intel) plus de firmware, en zet alles in een release. Zie `.github/workflows/release.yml`.

## Verbruik

De app wacht vrijwel altijd en wordt alleen wakker als er iets gebeurt. Gemeten op Linux:

| Situatie | CPU |
|---|---|
| Streamdeck aangesloten, niets aan de hand | ~0,05% van één kern |
| Met een microfoon- of geluidtegel (rode streep) | ~0,1% |
| Streamdeck niet aangesloten of KVM op een andere computer | ~0% |

Geheugen is ongeveer 40 MB.

- **Zonder streamdeck:** de app kijkt twee keer per seconde naar de lijst met seriële poorten. Dat kost bijna niets. Pas als daar iets nieuws in verschijnt, zoekt hij uitgebreid.
- **Rode streep:** die volgt meldingen van het systeem (Linux: PipeWire/PulseAudio, macOS: één klein hulpproces) in plaats van steeds te kijken. Op Windows kijkt de app elke seconde; dat kost daar bijna niets.

## KVM-switch

- Tot de app op die computer alles heeft geladen, draait er een laadanimatie: het eigen profiel, de strook, de rode strepen en wat er speelt. Dat duurt meestal 1 à 2 seconden. Daarna verschijnen de tegels in één keer, je ziet het scherm dus nooit half opbouwen. Hetzelfde gebeurt als je terugkeert uit de Spotify-modus. Zonder app, of met een oude app, komen na 3 seconden vanzelf de tegels van Standaard. Tik je tijdens het laden op het scherm, dan komen ze meteen.
- Steek de streamdeck in een KVM-poort die USB **gewoon doorgeeft**. Die heet vaak "USB 2.0" of "hub". Een poort voor "geëmuleerd" toetsenbord of muis geeft alleen een simpel toetsenbord door; dan werken de app-acties en soms ook de mediatoetsen niet.
- Na het omschakelen meldt de streamdeck zich op de nieuwe computer aan en toont hij eerst Standaard. Zodra de app daar verbonden is, meestal binnen 1 à 2 seconden, wisselt hij naar de tegels van die computer en werken ook `mic` en `open:`.
- `mod` wordt Cmd zodra de app op een Mac zich heeft gemeld. Zonder app, of op Windows/Linux, is `mod` Ctrl.

## Problemen

- **Rode rand bij indrukken:** de actie kon nergens heen. Bij `mic` of `open:` draait de app niet op deze computer. Bij andere acties hangt de streamdeck aan geen enkele computer.
- **Een programmategel doet niets:** kijk in het logboek. Dat staat op Linux in `~/.config/streamdeck/streamdeck.log`, op macOS in `~/Library/Application Support/StreamDeck/` en op Windows in `%APPDATA%\StreamDeck\`.
- **"Poort in gebruik":** een ander programma heeft de seriële poort open, bijvoorbeeld de seriële monitor van PlatformIO/CLion, of een tweede (oude) app.

## Firmware

Het raster stel je in met `TILE_KOLOMMEN` en `TILE_RIJEN` in `src/config.h` (nu 4×2). De tegels zijn altijd vierkant en zo groot als op het scherm past. De app neemt het raster vanzelf over. Na een wijziging schaalt de streamdeck bij de eerste start alle bestaande vierkante plaatjes om naar de nieuwe maat; opnieuw uploaden hoeft niet.

Huidige firmwareversie: 11.

- **Sinds 9:** de firmware kan plaatjes teruglezen (`IMGR`) en geeft controlesommen van alle plaatjes (`IMGH`). Zo ziet de app snel of een deck klopt met zijn lokale kopie. Met firmware 8 werkt de app ook, maar overnemen van zo'n deck kan dan niet.
- **Sinds 10:** de app meldt wanneer hij aan het laden is en wanneer alles erop staat (`LICHT:0` / `LICHT:1`).
- **Sinds 11:** tijdens het laden draait een laadanimatie. De tegels worden in het geheugen opgebouwd en verschijnen in één keer.

PlatformIO, board `esp32-s3-devkitc-1`. Flash via de UART-poort (de CH343-poort op het devboard):
```
pio run -t upload --upload-port /dev/ttyACM1
```

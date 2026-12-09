#include <Arduino.h>
#include <strings.h>      // strcasecmp
#include <esp_heap_caps.h>

#include <USB.h>
#include <USBCDC.h>       // Seriële kanaal over USB (TinyUSB) — geen drivers nodig
#include <USBHIDKeyboard.h>
#include <USBHIDConsumerControl.h>
#include <LittleFS.h>
#include "tusb.h"         // tud_mounted(): hangt er een pc aan de USB?

#include <driver/gpio.h>
#include <esp_rom_gpio.h>

#include "pins.h"
#include "config.h"
#include "hardware/DisplayConfig.h"
#include "hardware/TouchManager.h"

// Backlight zo vroeg mogelijk uit: deze constructor draait tijdens het
// opstarten van de firmware, nog vóór de Arduino-kern en setup(). Zonder dit
// zweeft de BL-pin tot setup() en licht het (nog lege, witte) scherm even op.
// setup() zet hem pas aan als de tegels er staan.
__attribute__((constructor)) static void backlightUitBijOpstarten() {
  const gpio_num_t bl = (gpio_num_t)PIN_LCD_BL;
  esp_rom_gpio_pad_select_gpio(bl);
  gpio_set_level(bl, 0);                  // eerst laag, dan pas uitgang: geen piekje
  gpio_set_direction(bl, GPIO_MODE_OUTPUT);
}

// ---------------------------------------------------------------------------
// Globals vóór setup(): hun constructors registreren de USB-interfaces bij
// TinyUSB; dat moet gebeuren vóórdat USB.begin() draait. HID + CDC komen zo
// als composite device op de PC: één kabel, geen drivers.
// ---------------------------------------------------------------------------
LGFX lcd;
TouchManager touch(&lcd);
USBHIDKeyboard keyboard;  // registreert het toetsenbord-descriptor bij TinyUSB
USBHIDConsumerControl mediaToetsen;  // registreert de mediatoetsen (volume, play, ...)
USBHID hidRaw;            // zelfde HID-interface; hiermee sturen we rapporten zelf,
                          // want SendReport() vertelt wél of een rapport aankwam
                          // (USBHIDKeyboard::press/release slikken fouten stil in).
USBCDC cdc;               // seriële kanaal (protocol), instance 0 is vrij in deze build
// LittleFS: het framework levert al een globale instantie `LittleFS` (extern);
// die gebruiken we hieronder, geen eigen object nodig.

// ---------------------------------------------------------------------------
// Tegelconfiguratie (in RAM, geladen uit NVS bij opstart)
//
// Soorten acties:
//   toetsen  "ctrl+shift+s", "mod+v"  -> HID-toetsenbord (werkt zonder app)
//   media    "volup", "next", ...     -> HID-mediatoetsen (werkt zonder app)
//   app      "mic", "open:firefox"    -> naar de app op de pc (RUN-regel);
//                                        werkt alleen als die app draait
// ---------------------------------------------------------------------------
enum ActieSoort : uint8_t { ACT_GEEN = 0, ACT_TOETSEN, ACT_MEDIA, ACT_APP };

static const int ACTIE_MAX = 95;   // tekens; programmapaden kunnen lang zijn

struct Tile {
  char       label[24];               // wat op de tegel staat (leeg = tegelnummer)
  char       actionText[ACTIE_MAX + 1];
  ActieSoort soort;
  uint8_t    mods;                    // toetsen: HID-modifierbits (+ MOD_PLATFORM)
  uint8_t    keys[6];                 // toetsen: HID-usagecodes, 0 = leeg
  uint16_t   media;                   // media: HID consumer-usage
  uint32_t   kleur;                   // 0xRRGGBB, of GEEN_KLEUR: standaardkleur
};
static const uint32_t GEEN_KLEUR = 0xFFFFFFFF;
Tile tiles[AANTAL_TILES];

// Wie zit er aan de andere kant? De app meldt zich met AGENT:<os>. Het OS
// bepaalt wat "mod" betekent (Cmd op een Mac, anders Ctrl) en of app-acties
// afgeleverd kunnen worden. Bij een KVM-wissel verdwijnt de USB-verbinding en
// meldt de app op de nieuwe pc zich opnieuw.
enum HostOS : uint8_t { OS_ONBEKEND = 0, OS_WINDOWS, OS_MAC, OS_LINUX };
// volatile: worden ook vanuit de USB-eventtaak gewist (zie bijUsbEvent).
volatile HostOS hostOS = OS_ONBEKEND;
volatile bool   appVerbonden = false;   // app heeft zich gemeld én de poort staat open

// ---------------------------------------------------------------------------
// Profielen: per computer een eigen set tegels (labels, acties, plaatjes).
//   0     = Standaard: computers zonder app (en tot de app zich meldt)
//   1..5  = computers met de app; de app meldt zich met een vaste ID
// Een nieuwe computer begint met een kopie van Standaard. Na een KVM-wissel
// (USB weg/terug) toont de streamdeck Standaard tot de app daar zich meldt.
// Ruimte: 6 profielen x 8 plaatjes x 37 KB (112x112) = 1,8 MB van de 3,4 MB.
// ---------------------------------------------------------------------------
static const int MAX_PROFIELEN = 6;
struct ProfielInfo { char id[17]; char naam[24]; };
ProfielInfo profielen[MAX_PROFIELEN];   // [0] = Standaard, heeft geen ID
int actiefProfiel = 0;                   // getoond én bewerkt
volatile bool naarStandaard = false;     // gezet door de USB-eventtaak, afgehandeld in loop()

// ---- Laadscherm ----
// Tot alles geladen is (profiel, strook, rode strepen, wat er speelt) draait
// er een laadanimatie, zodat je het scherm nooit ziet opbouwen. De app stuurt
// LICHT:0 ("ik ben aan het laden") en LICHT:1 ("alles staat erop"). Zonder app,
// of met een oude app, verschijnen de tegels na LAAD_VANGNET_MS vanzelf
// (Standaard). Tikken tijdens het laden toont de tegels meteen.
static const uint32_t LAAD_VANGNET_MS = 3000;   // na opstarten of een USB-wissel
static const uint32_t LAAD_APP_MAX_MS = 8000;   // app zei LICHT:0, daarna zo lang stil
bool     klaarDoorApp = false;   // de app meldde 'alles staat erop' sinds opstarten/USB-wissel
bool     wachtOpApp = false;     // na LICHT:0: de app meldt zelf wanneer alles staat
uint32_t laadUiterlijk = 0;      // dan verschijnen de tegels hoe dan ook
uint32_t laadSinds = 0;          // sinds wanneer de animatie draait
int      opbouwStap = -1;        // >= 0: tegelscherm wordt onzichtbaar opgebouwd (bouwStap)
uint32_t opbouwGemist = 0;       // tegels die tijdens het opbouwen nog veranderden (bits)

// Profiel 0 gebruikt de opslagplekken van vóór de profielen, zodat bestaande
// tegels en plaatjes gewoon het Standaard-profiel worden.
static void nvsNaam(int p, char* uit, size_t n) {
  if (p == 0) snprintf(uit, n, "tiles"); else snprintf(uit, n, "prof%d", p);
}
static void beeldPad(int p, int i, char* uit, size_t n) {
  if (p == 0) snprintf(uit, n, "/tile%d.bgr", i); else snprintf(uit, n, "/p%d_t%d.bgr", p, i);
}

// Poort dicht (app gestopt): app-acties kunnen niet meer afgeleverd worden.
// Via een event i.p.v. in loop() pollen: dicht-en-meteen-weer-open valt
// anders tussen twee controles door.
static void bijCdcEvent(void*, esp_event_base_t, int32_t id, void*) {
  if (id == ARDUINO_USB_CDC_DISCONNECTED_EVENT) appVerbonden = false;
}
// USB (opnieuw) aangesloten of weg — bijv. KVM omgeschakeld: nieuwe pc, mogelijk
// een ander OS. De app daar meldt zich zelf weer met AGENT.
static void bijUsbEvent(void*, esp_event_base_t, int32_t id, void*) {
  if (id == ARDUINO_USB_STARTED_EVENT || id == ARDUINO_USB_STOPPED_EVENT) {
    appVerbonden = false;
    hostOS = OS_ONBEKEND;
    naarStandaard = true;     // tekenen mag niet vanuit deze taak: loop() doet het
  }
}

// Volume-tegels herhalen zolang je erop blijft drukken.
static const uint32_t HERHAAL_START_MS = 400, HERHAAL_INTERVAL_MS = 120;
int      herhaalTegel = -1;
uint32_t herhaalVolgende = 0;

// Witte rand rond de aangeraakte tegel: blijft zolang de vinger erop staat,
// en minstens MARKEER_MIN_MS zodat een korte tik ook zichtbaar is.
static const uint32_t MARKEER_MIN_MS = 150;
int      markeerTegel = -1;     // tegel waar nu een rand op staat (-1 = geen)
uint16_t markeerKleur = TFT_WHITE;  // rood = app-actie, maar er draait geen app

// Status per tegel, gezet door de app (STAAT): 1 = "uit/gedempt" -> rode streep
// over de tegel. Niet bewaard: de app stuurt hem bij elke verbinding opnieuw.
uint8_t tegelStaat[AANTAL_TILES] = {0};
uint32_t markeerTot   = 0;      // millis() vóór wanneer de rand niet weg mag
bool     vingerOpTegel = false;

// Veiligheidsnet voor het toetsenbord: na elke actie sturen we nog één keer
// een "alles los"-rapport, en blijven dat proberen als het niet aankwam.
// Zo kan een gemist rapport nooit een ingedrukte Ctrl achterlaten.
bool     losOpenstaand = false;
uint32_t losVolgendeMs = 0;

// ---------------------------------------------------------------------------
// Raster: vierkante tegels, gecentreerd op het scherm
// ---------------------------------------------------------------------------
int tegelGrootte() {
  int b = (lcd.width()  - 2 * MARGEME - (TILE_KOLOMMEN - 1) * TEGEL_AFSTAND) / TILE_KOLOMMEN;
  int h = (lcd.height() - 2 * MARGEME - (TILE_RIJEN - 1) * TEGEL_AFSTAND) / TILE_RIJEN;
  return min(b, h);
}
int rasterX0() {
  int s = tegelGrootte();
  return (lcd.width() - (TILE_KOLOMMEN * s + (TILE_KOLOMMEN - 1) * TEGEL_AFSTAND)) / 2;
}
// Niveaubalken aan: raster bovenaan, balken + albumhoes in één strook eronder.
// Uit: raster in het midden.
bool balkAan = false;
// Normaal: tegels (+ strook). Spotify: muziekbediening op het hele scherm, na
// een tik op het "nu speelt"-vak in de strook. In de normale modus doet niets
// van de Spotify-modus iets (geen tekenwerk, geen timers).
enum Modus : uint8_t { MODUS_NORMAAL = 0, MODUS_SPOTIFY, MODUS_LADEN };
Modus modus = MODUS_NORMAAL;
static const int BALK_MIN_RUIMTE = 40;    // minder ruimte onder het raster: geen balken
int rasterHoogte() { return TILE_RIJEN * tegelGrootte() + (TILE_RIJEN - 1) * TEGEL_AFSTAND; }
int balkRuimte() { return lcd.height() - rasterHoogte() - 2 * MARGEME - TEGEL_AFSTAND; }
int rasterY0() {
  if (balkAan && balkRuimte() >= BALK_MIN_RUIMTE) return MARGEME;
  return (lcd.height() - rasterHoogte()) / 2;
}
int tegelX(int i) { return rasterX0() + (i % TILE_KOLOMMEN) * (tegelGrootte() + TEGEL_AFSTAND); }
int tegelY(int i) { return rasterY0() + (i / TILE_KOLOMMEN) * (tegelGrootte() + TEGEL_AFSTAND); }

uint8_t* beeldBuf   = nullptr;   // RAM voor één tile-beeld, in BGR-volgorde (geheugenlay-out van rgb888_t)
size_t   beeldBufGrootte = 0;
bool     beeldenMogelijk = false;

// ---------------------------------------------------------------------------
// Beeldupload-state (chunk-gebaseerd met per-chunk ack, host stuurt 512B-blokken)
// ---------------------------------------------------------------------------
static const int KADENGROOTTE = 512;   // bytes beeld-data per kadens op de draad

struct BeeldOntvangst {
  bool      actief    = false;
  int       tegel     = -1;
  uint32_t  totaal    = 0;       // verwacht totaal aantal bytes
  uint32_t  ontvangen = 0;       // al weggeschreven bytes
  uint32_t  laatsteByteMs = 0;   // watchdog: host die halverwege is afgehaakt
  File      bestand;
  uint8_t   naarRam   = 0;       // 0 = bestand, 1 = kleine hoes (hoesBuf), 2 = grote hoes (grootBuf)
} beeld;

static uint8_t kadensBuff[KADENGROOTTE];
static int     kadensLen = 0;

// ---------------------------------------------------------------------------
// Serieel protocol (via USB-CDC, \\n-gescheiden regels)
//   HELLO                     -> OK STREAMDECK 5   (2 = media/app-acties, 3 = profielen,
//                                                   4 = STAAT/GEDRUKT, spoelen, 5 = balken,
//                                                   6 = balk per apparaat + albumhoes,
//                                                   7 = pictogrammen, volume, titel,
//                                                   8 = Spotify-modus)
//   STAAT:<i>:<0|1>           -> 1 = rode streep over tegel i (gedempt), OK STAAT:<i>
//   BALK:0 | BALK:1[:<b><o>]  -> niveaubalken uit/aan; b/o = soort per rij (M microfoon,
//                                S speakers, - niets). Aan: raster bovenaan, balken en
//                                albumhoes in een strook eronder; uit: raster in het midden.
//                                OK BALK:1:<hoesmaat> of OK BALK:0 (ERR:GEEN_RUIMTE)
//   NIV:<mic>:<spk>           -> activiteit (>0 rood, 0 stil, -1 onbekend); géén antwoord
//   VOL:<procent>:<gedempt>   -> volumestand naast de speaker; géén antwoord
//   TITEL:<titel>\t<artiest>  -> wat er nu speelt (leeg = niets); géén antwoord
//   KLEUR:<r>:<g>:<b>         -> Spotify-modus: kleur van het verloop; géén antwoord
//   POS:<ms>:<duur ms>:<0|1>[:<live>] -> Spotify-modus: positie, duur, speelt, livestream
//   GROOT:<bytes> | GROOT:0   -> Spotify-modus: grote hoes (160² BGR, blokken als IMG),
//                                of: dit nummer heeft geen hoes (noot-vlak)
//   MODUS:1 / MODUS:0         -> Spotify-modus openen/sluiten (zoals vak/terugknop), OK MODUS
//   (ongevraagd) MODUS:1:<maat> / MODUS:0 -> Spotify-modus aan (grote hoesmaat) / uit
//   (ongevraagd) SPRING:<ms>  -> verspringen naar die plek in het nummer
//   HOES:<bytes> | HOES:0     -> albumhoes (hoesmaat² BGR, blokken als IMG) of weghalen;
//                                OK HOES ... OK HOES DONE / OK HOES:0
//   (ongevraagd) GEDRUKT:<i>  -> mediategel i ingedrukt (app controleert dan de status)
//   AGENT:<win|mac|linux>[:<id>:<naam>]
//                             -> OK AGENT:<profiel>[:NIEUW|:VOL]  (app meldt zich;
//                                ontvangt vanaf nu RUN:<i>:<actie> als een app-tegel
//                                ingedrukt wordt; met ID: profiel van die computer)
//   PROFIELEN                 -> P:<nr>:<actief>:<naam> per profiel + OK PROFIELEN
//   PROFIEL:<nr>              -> dat profiel tonen/bewerken, OK PROFIEL:<nr>
//   PROFIELWEG:<nr>           -> profiel van een computer wissen, OK PROFIELWEG:<nr>
//   LIST/SET/IMG/IMGD/IMGQ werken op het profiel dat nu getoond wordt.
//   TEST:<i>                  -> RUN-regel + OK TEST:<i>  (alleen app-tegels;
//                                om de app te testen zonder op het scherm te tikken)
//   LIST                      -> T:<i>:<label>:<actie> per tegel + OK LIST
//   SET:<i>:<label>:<actie>   -> OK SET:<i>
//   CAL                       -> OK CAL (daarna kalibratiescherm)
//   GEO                       -> OK GEO:<schermB>:<schermH>:<tegelB>:<tegelH>
//   IMG:<i>:<totaal>          -> OK IMG; daarna per 512B-kadens een "AK"-regel,
//                                laatste kadens: OK IMG DONE:<i>
//   IMGD:<i>                  -> verwijdert beeld, OK IMGD:<i>
//   IMGQ:<i>                  -> IMG:<i>:1 of IMG:<i>:0 (bestaat het?)
// ---------------------------------------------------------------------------
char rxRegel[400];        // ruim: titel + artiest (UTF-8) passen in één regel
int  rxLen = 0;

// Logt naar beide kanten: UART0 (CH340, optioneel) én USB-CDC (stil als er
// niets aangesloten is — write() geeft dan gewoon 0 terug).
static void logBoodschap(const char* melding) {
  Serial.println(melding);
  cdc.println(melding);
}

void stuurTegel(int i) {
  char line[160];
  snprintf(line, sizeof(line), "T:%d:%s:%s\r\n", i, tiles[i].label, tiles[i].actionText);
  cdc.print(line);
}

// ---------------------------------------------------------------------------
// Actieteeksten compilen naar HID-toetscodes
// ---------------------------------------------------------------------------
// HID-modifierbits (linkerhand-varianten)
static const uint8_t MOD_CTRL = 0x01, MOD_SHIFT = 0x02, MOD_ALT = 0x04, MOD_GUI = 0x08;
// Intern merkteken voor "mod": wordt pas bij het versturen Cmd (Mac) of Ctrl.
// Bit 0x80 is rechter-GUI; die gebruiken we nergens als echte toets.
static const uint8_t MOD_PLATFORM = 0x80;

// Eén token -> modifierbits en/of een HID-usagecode (US-indeling, zoals een
// gewoon toetsenbord: de pc vertaalt het zelf naar de ingestelde indeling).
static bool mapToken(const char* t, uint8_t& mods, uint8_t& usage) {
  usage = 0;
  // Modifiers
  if (!strcasecmp(t, "ctrl") || !strcasecmp(t, "control")) { mods |= MOD_CTRL;  return true; }
  if (!strcasecmp(t, "shift"))                              { mods |= MOD_SHIFT; return true; }
  if (!strcasecmp(t, "alt"))                                { mods |= MOD_ALT;   return true; }
  if (!strcasecmp(t, "gui") || !strcasecmp(t, "win") ||
      !strcasecmp(t, "cmd"))                                { mods |= MOD_GUI;   return true; }
  if (!strcasecmp(t, "mod"))                                { mods |= MOD_PLATFORM; return true; }

  // Speciale toetsen
  static const struct { const char* naam; uint8_t usage; } speciaal[] = {
    {"enter", 0x28}, {"return", 0x28}, {"esc", 0x29}, {"escape", 0x29},
    {"backspace", 0x2A}, {"tab", 0x2B}, {"space", 0x2C}, {"spatie", 0x2C},
    {"insert", 0x49}, {"home", 0x4A}, {"pageup", 0x4B}, {"pgup", 0x4B},
    {"delete", 0x4C}, {"del", 0x4C}, {"end", 0x4D}, {"pagedown", 0x4E}, {"pgdn", 0x4E},
    {"right", 0x4F}, {"left", 0x50}, {"down", 0x51}, {"up", 0x52},
  };
  for (auto& s : speciaal) {
    if (!strcasecmp(t, s.naam)) { usage = s.usage; return true; }
  }
  if ((t[0] == 'f' || t[0] == 'F') && t[1]) {
    char* eind;
    long f = strtol(t + 1, &eind, 10);
    if (*eind == 0 && f >= 1 && f <= 12) { usage = (uint8_t)(0x3A + f - 1); return true; }
  }

  // Eén printbaar teken
  if (strlen(t) != 1) return false;
  char c = t[0];
  if (c >= 'a' && c <= 'z') { usage = 0x04 + (c - 'a'); return true; }
  // Hoofdletter = dezelfde toets zonder extra shift: "ctrl+C" is gewoon ctrl+c.
  if (c >= 'A' && c <= 'Z') { usage = 0x04 + (c - 'A'); return true; }
  if (c >= '1' && c <= '9') { usage = 0x1E + (c - '1'); return true; }
  if (c == '0')             { usage = 0x27; return true; }
  static const char    normaal[]  = "-=[]\\;'`,./";
  static const char    geshift[]  = "_+{}|:\"~<>?";
  static const uint8_t leesteken[] = {0x2D, 0x2E, 0x2F, 0x30, 0x31, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38};
  static const char    cijferShift[] = "!@#$%^&*()";   // shift + 1..0
  for (int k = 0; normaal[k]; k++) {
    if (c == normaal[k]) { usage = leesteken[k]; return true; }
    if (c == geshift[k]) { usage = leesteken[k]; mods |= MOD_SHIFT; return true; }
  }
  for (int k = 0; cijferShift[k]; k++) {
    if (c == cijferShift[k]) { usage = (uint8_t)(0x1E + k); mods |= MOD_SHIFT; return true; }
  }
  return false;
}

// Compileer een tekstregel ("ctrl+shift+s", "win+d") naar één HID-rapport:
// modifierbits + maximaal 6 toetsen. Spaties rond tokens mogen ("ctrl + c").
// Retourneert true als er minstens één toets/modifier is én alle tokens bekend zijn.
bool compileAction(const char* text, uint8_t& mods, uint8_t keys[6]) {
  mods = 0;
  memset(keys, 0, 6);
  int n = 0;
  bool allesBekend = true;
  const char* p = text;
  while (*p) {
    if (*p == '+') { p++; continue; }          // scheiderteken overslaan
    // token tot volgende '+' of eind
    const char* end = strchr(p, '+');
    int len = end ? (int)(end - p) : (int)strlen(p);
    while (len > 0 && isspace((unsigned char)*p)) { p++; len--; }
    while (len > 0 && isspace((unsigned char)p[len - 1])) len--;
    char tok[24];
    if (len > 0 && len < (int)sizeof(tok)) {
      memcpy(tok, p, len);
      tok[len] = 0;
      uint8_t usage;
      if (!mapToken(tok, mods, usage)) allesBekend = false;   // onbekend: SET weigert dit
      else if (usage) {
        if (n < 6) keys[n++] = usage;
        else allesBekend = false;               // HID-rapport heeft plek voor 6 toetsen
      }
    } else if (len > 0) {
      allesBekend = false;
    }
    if (!end) break;
    p = end + 1;
  }
  return (n > 0 || mods != 0) && allesBekend;
}

// Mediatoetsen (HID consumer page): elk OS kent ze zonder extra software.
static const struct { const char* naam; uint16_t usage; } MEDIA_ACTIES[] = {
  {"volup", 0x00E9}, {"voldown", 0x00EA}, {"mute", 0x00E2},
  {"playpause", 0x00CD}, {"play", 0x00CD}, {"pause", 0x00CD},
  {"next", 0x00B5}, {"prev", 0x00B6}, {"previous", 0x00B6}, {"stop", 0x00B7},
  {"ff", 0x00B3}, {"rew", 0x00B4},    // vooruit-/terugspoelen (niet elke speler)
};
static bool isVolumeTegel(const Tile& t) {
  return t.soort == ACT_MEDIA && (t.media == 0x00E9 || t.media == 0x00EA);
}

// Actietekst -> soort + gecompileerde gegevens. Lege tekst = geen actie (ok).
// false = onbekende actie; dan blijft de tegel zonder actie.
bool compileerActie(const char* tekst, Tile& t) {
  t.soort = ACT_GEEN;
  t.mods = 0;
  memset(t.keys, 0, sizeof(t.keys));
  t.media = 0;
  while (isspace((unsigned char)*tekst)) tekst++;
  if (!*tekst) return true;

  // App-acties: de firmware stuurt ze alleen door, de app voert ze uit.
  if (!strcasecmp(tekst, "mic")) { t.soort = ACT_APP; return true; }
  if (!strncasecmp(tekst, "open:", 5)) {
    const char* doel = tekst + 5;
    while (isspace((unsigned char)*doel)) doel++;
    if (!*doel) return false;
    t.soort = ACT_APP;
    return true;
  }
  for (auto& m : MEDIA_ACTIES) {
    if (!strcasecmp(tekst, m.naam)) { t.soort = ACT_MEDIA; t.media = m.usage; return true; }
  }
  if (compileAction(tekst, t.mods, t.keys)) { t.soort = ACT_TOETSEN; return true; }
  return false;
}

// ---------------------------------------------------------------------------
// HID-rapporten betrouwbaar versturen
// SendReport() faalt als het vorige rapport nog niet door de pc is opgehaald;
// USBHIDKeyboard negeerde dat, waardoor bijv. het "Ctrl los"-rapport soms
// verdween en Ctrl op de pc ingedrukt bleef. Hier: opnieuw proberen.
// ---------------------------------------------------------------------------
static bool stuurRapport(uint8_t mods, const uint8_t* keys, uint32_t maxMs) {
  hid_keyboard_report_t r;
  memset(&r, 0, sizeof(r));
  r.modifier = mods;
  if (keys) memcpy(r.keycode, keys, 6);
  uint32_t start = millis();
  do {
    if (hidRaw.SendReport(HID_REPORT_ID_KEYBOARD, &r, sizeof(r), 30)) return true;
    delay(2);
  } while (millis() - start < maxMs);
  return false;
}

static bool stuurMedia(uint16_t usage, uint32_t maxMs) {
  uint32_t start = millis();
  do {
    if (hidRaw.SendReport(HID_REPORT_ID_CONSUMER_CONTROL, &usage, sizeof(usage), 30)) return true;
    delay(2);
  } while (millis() - start < maxMs);
  return false;
}

static bool stuurAllesLosNu(uint32_t maxMs) {
  bool toetsenLos = stuurRapport(0, nullptr, maxMs);
  bool mediaLos   = stuurMedia(0, maxMs);
  return toetsenLos && mediaLos;
}

static void stuurAllesLos() {
  losOpenstaand = true;
  // Gelukt: nog één herhaling iets later (veiligheidsnet). Mislukt: loop()
  // blijft het proberen.
  losVolgendeMs = millis() + (stuurAllesLosNu(200) ? 100 : 20);
}

// Aangeroepen vanuit loop(): het uitgestelde "alles los" afhandelen.
static void controleerAllesLos() {
  if (!losOpenstaand || (int32_t)(millis() - losVolgendeMs) < 0) return;
  // Geen pc meer aan de USB (kabel eruit, KVM omgeschakeld): daar staat dan
  // ook niets meer ingedrukt, en de volgende pc begint schoon.
  if (!tud_mounted()) { losOpenstaand = false; return; }
  if (stuurAllesLosNu(50)) losOpenstaand = false;
  else losVolgendeMs = millis() + 20;
}

// "mod" wordt Cmd op een Mac en Ctrl op Windows/Linux (of als de app niet
// draait en we het OS dus niet weten).
static uint8_t echteModifiers(uint8_t mods) {
  if (mods & MOD_PLATFORM) {
    mods &= ~MOD_PLATFORM;
    mods |= (hostOS == OS_MAC) ? MOD_GUI : MOD_CTRL;
  }
  return mods;
}

// Stuurt een app-actie naar de app op de pc. false = er luistert geen app.
static bool stuurNaarApp(int i) {
  if (!appVerbonden || !cdc) return false;
  char regel[160];
  snprintf(regel, sizeof(regel), "RUN:%d:%s\r\n", i, tiles[i].actionText);
  return cdc.print(regel) > 0;
}

// Voert de actie van tegel i uit. false = niet afgeleverd (app-actie zonder
// draaiende app); de tegel krijgt dan een rode rand.
bool voerActieUit(int i) {
  const Tile& t = tiles[i];
  switch (t.soort) {
    case ACT_GEEN:
      return true;

    case ACT_APP:
      return stuurNaarApp(i);

    case ACT_MEDIA:
      if (!tud_mounted()) return false;
      stuurMedia(t.media, 100);
      delay(15);
      stuurMedia(0, 100);
      stuurAllesLos();
      // De app laten weten dat er iets veranderd kan zijn (bijv. geluid
      // gedempt), zodat de streep op de tegel meteen klopt.
      if (appVerbonden && cdc) {
        char r[16];
        snprintf(r, sizeof(r), "GEDRUKT:%d\r\n", i);
        cdc.print(r);
      }
      return true;

    case ACT_TOETSEN: {
      if (!tud_mounted()) return false;
      uint8_t mods = echteModifiers(t.mods);
      bool heeftToetsen = false;
      for (int k = 0; k < 6; k++) heeftToetsen |= t.keys[k] != 0;
      // Eerst alleen de modifiers, dan modifiers + toetsen: sommige programma's
      // missen de combinatie als alles in hetzelfde rapport tegelijk komt.
      if (mods) stuurRapport(mods, nullptr, 100);
      if (heeftToetsen) stuurRapport(mods, t.keys, 100);
      delay(20);                              // pc de indruk laten verwerken
      if (heeftToetsen && mods) stuurRapport(mods, nullptr, 100);   // toetsen los, modifiers nog vast
      stuurAllesLos();
      return true;
    }
  }
  return true;
}

// ---------------------------------------------------------------------------
// Tegelafbeelding displayen
// Het bestand bevat ruwe pixels in B-volgorde (geheugenlay-out van
// lgfx::rgb888_t) — de app converteert RGB->BGR al bij het uploaden, hier en
// in LovyanGFX wordt géén kanaalconversie meer gedaan.
// ---------------------------------------------------------------------------
// Alleen een beeld met precies de huidige tegelmaat telt (na een wijziging
// van het raster passen oude beelden niet meer).
bool beeldBestaat(int i) {
  char pad[24];
  beeldPad(actiefProfiel, i, pad, sizeof(pad));
  if (!LittleFS.exists(pad)) return false;
  File f = LittleFS.open(pad, "r");
  if (!f) return false;
  bool ok = f.size() == (size_t)tegelGrootte() * tegelGrootte() * 3;
  f.close();
  return ok;
}

// Plaatje van tegel i (actief profiel) in beeldBuf zetten; false = geen geldig plaatje.
// Alleen buiten een upload gebruiken: die gebruikt beeldBuf zelf.
static bool leesBeeld(int i) {
  if (!beeldenMogelijk || !beeldBestaat(i)) return false;
  char pad[24];
  beeldPad(actiefProfiel, i, pad, sizeof(pad));
  File f = LittleFS.open(pad, "r");
  if (!f) return false;
  size_t n = f.read(beeldBuf, beeldBufGrootte);
  f.close();
  return n == beeldBufGrootte;
}

// CRC-32 zoals zlib (polynoom 0xEDB88320), zodat de app hetzelfde kan uitrekenen.
static uint32_t crc32(const uint8_t* data, size_t n) {
  static uint32_t tabel[256];
  static bool klaar = false;
  if (!klaar) {
    for (uint32_t i = 0; i < 256; i++) {
      uint32_t c = i;
      for (int k = 0; k < 8; k++) c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
      tabel[i] = c;
    }
    klaar = true;
  }
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < n; i++) crc = tabel[(crc ^ data[i]) & 0xFF] ^ (crc >> 8);
  return crc ^ 0xFFFFFFFFu;
}

// Base64 van n bytes naar uit (afgesloten met 0; uit moet 4*ceil(n/3)+1 groot zijn).
static void base64(const uint8_t* in, size_t n, char* uit) {
  static const char tekens[] =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  size_t o = 0;
  for (size_t i = 0; i < n; i += 3) {
    uint32_t v = (uint32_t)in[i] << 16;
    if (i + 1 < n) v |= (uint32_t)in[i + 1] << 8;
    if (i + 2 < n) v |= in[i + 2];
    uit[o++] = tekens[(v >> 18) & 63];
    uit[o++] = tekens[(v >> 12) & 63];
    uit[o++] = i + 1 < n ? tekens[(v >> 6) & 63] : '=';
    uit[o++] = i + 2 < n ? tekens[v & 63] : '=';
  }
  uit[o] = 0;
}

// Waar de teken-functies (tegels, strook, Spotify-modus) op tekenen: normaal
// het scherm; soms eerst een sprite van het hele scherm (in PSRAM), die daarna
// in één keer naar het scherm gaat. Zo zie je het scherm nooit opbouwen.
lgfx::LovyanGFX* sd = &lcd;

bool blietAfbeelding(int i, int x0, int y0, int tw, int th) {
  if (!beeldenMogelijk || beeldBuf == nullptr) return false;
  char pad[24];
  beeldPad(actiefProfiel, i, pad, sizeof(pad));

  // Eerst exists(): open() op een niet-bestaand bestand logt een VFS-fout
  // per tegel bij iedere hertekening.
  if (!LittleFS.exists(pad)) return false;
  File f = LittleFS.open(pad, "r");
  if (!f) return false;
  uint32_t verwacht = (uint32_t)tw * th * 3;
  if (f.size() != verwacht) { f.close(); return false; }

  size_t gelezen = f.read(beeldBuf, beeldBufGrootte);
  f.close();
  if (gelezen != beeldBufGrootte) return false;

  sd->startWrite();
  int rijenPerBlok = 16;
  for (int r0 = 0; r0 < th; r0 += rijenPerBlok) {
    int n = min(rijenPerBlok, th - r0);
    // Cast naar rgb888_t* zodat pushImageDMA de 3-byte pixels correct interpreteert
    sd->pushImageDMA(x0, y0 + r0, tw, n, reinterpret_cast<const lgfx::rgb888_t*>(beeldBuf + (size_t)r0 * tw * 3));
  }
  sd->endWrite();
  return true;
}

// ---------------------------------------------------------------------------
// Tegel tekenen: beeld als er een is, anders kleur+label. Plus witte rand
// als dit de gemarkeerde (aangeraakte) tegel is.
// ---------------------------------------------------------------------------
void tekenTegel(int i) {
  // In de Spotify-modus zijn de tegels niet te zien (bijv. de streep op de
  // mute-tegel na dempen): niets tekenen, bij terugkeer komt alles opnieuw.
  if (modus != MODUS_NORMAAL) {
    if (modus == MODUS_LADEN && opbouwStap > 0) opbouwGemist |= 1u << i;   // straks bijwerken
    return;
  }
  int tw = tegelGrootte(), th = tw;
  int x0 = tegelX(i), y0 = tegelY(i);

  uint32_t rgb = tiles[i].kleur != GEEN_KLEUR
      ? tiles[i].kleur
      : TEGEL_KLEuren[i % (sizeof(TEGEL_KLEuren) / sizeof(TEGEL_KLEuren[0]))];
  uint8_t r = rgb >> 16, g = rgb >> 8, b = rgb;
  uint16_t bg = lcd.color565(r, g, b);
  // Lichte kleur: donkere tekst, anders is het label niet te lezen.
  uint16_t tekstKleur = (r * 299 + g * 587 + b * 114) / 1000 > 160 ? lcd.color565(17, 17, 17)
                                                                    : TFT_WHITE;

  if (blietAfbeelding(i, x0, y0, tw, th)) {
    // Afbeelding staat op de tegel; geen kleurvlak of tekst meer.
  } else {
    sd->fillRect(x0, y0, tw, th, bg);
    char nr[8];
    const char* tekst = tiles[i].label;
    if (!tekst[0]) { snprintf(nr, sizeof(nr), "%d", i + 1); tekst = nr; }

    sd->setFont(&fonts::Font2);               // 16px bitmapfont
    sd->setTextColor(tekstKleur, bg);
    sd->setTextDatum(textdatum_t::middle_center);

    // Label inkorten op de echte tekstbreedte tot hij (met "..") past.
    char tekstKort[28];
    snprintf(tekstKort, sizeof(tekstKort), "%s", tekst);
    int maxB = tw - 8;
    if (sd->textWidth(tekstKort) > maxB) {
      int n = strlen(tekstKort);
      do {
        tekstKort[--n] = 0;
        char proef[28];
        snprintf(proef, sizeof(proef), "%s..", tekstKort);
        if (sd->textWidth(proef) <= maxB || n <= 1) { strcpy(tekstKort, proef); break; }
      } while (n > 1);
    }
    sd->drawString(tekstKort, x0 + tw / 2, y0 + th / 2);
  }

  if (tegelStaat[i]) {
    // Rode streep van linksboven naar rechtsonder, met donkere rand zodat hij
    // op elk plaatje zichtbaar is ("gedempt").
    int m = tw / 8;
    sd->drawWideLine(x0 + m, y0 + m, x0 + tw - m, y0 + th - m, tw / 14.0f, TFT_BLACK);
    sd->drawWideLine(x0 + m, y0 + m, x0 + tw - m, y0 + th - m, tw / 24.0f, TFT_RED);
  }

  if (i == markeerTegel) {
    // Rand van 4px (wit, of rood als een app-actie niet afgeleverd kon
    // worden); bij afbeeldingen tekenen we het frame eroverheen.
    const int rnd = 4;
    uint16_t k = markeerKleur;
    sd->fillRect(x0, y0, tw, rnd, k);                        // boven
    sd->fillRect(x0, y0 + th - rnd, tw, rnd, k);             // onder
    sd->fillRect(x0, y0 + rnd, rnd, th - 2 * rnd, k);        // links
    sd->fillRect(x0 + tw - rnd, y0 + rnd, rnd, th - 2 * rnd, k); // rechts
  }
}

// ---------------------------------------------------------------------------
// Niveaubalken in de lege banden boven en onder het raster:
//   boven = microfoon, onder = speakers. De app stuurt "NIV:<mic>:<spk>"
//   (0..100, -1 = er wordt niets gemeten) alleen als er iets verandert.
// Alleen de segmenten die veranderen worden opnieuw getekend: een update kost
// een paar kleine rechthoekjes over SPI.
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// De strook onder het raster (als de app hem aanzet):
//   [mic] [speaker] 60%   Titel van het nummer      [hoes]
//                         Artiest
// Pictogrammen: rood = er is activiteit (geluid / in gebruik), grijs = niet.
// Speaker met rode streep = geluid uit. Titel, artiest en hoes alleen als er
// iets speelt.
// ---------------------------------------------------------------------------
bool     toonMic = true, toonSpk = true;
int8_t   activiteit[2] = {-1, -1};        // 0 = mic, 1 = speakers: -1 onbekend, 0 stil, 1 actief
int      volumePct  = -1;                 // -1 = onbekend (geen getal tonen)
bool     volumeStil = false;              // geluid uit (gedempt)
char     titel[128]   = "";
char     artiest[128] = "";

// Albumhoes rechts in de strook, zo hoog als de strook (alleen in RAM: wisselt
// per nummer, dus niet in het flashgeheugen schrijven).
bool     hoesAan  = false;
uint8_t* hoesBuf  = nullptr;
int      hoesMaat = 0;

static const int ICOON = 30;              // pictogrammen 30x30
static int strookY() { return MARGEME + rasterHoogte() + TEGEL_AFSTAND; }
static int strookH() { return balkRuimte(); }
int balkHoesMaat() { return min(strookH() - 8, 96); }   // binnen de omlijning van het vak
static int rasterRechts() { return tegelX(TILE_KOLOMMEN - 1) + tegelGrootte(); }
static int icoonY() { return strookY() + (strookH() - ICOON) / 2; }
static int micX() { return tegelX(0); }
static int spkX() { return toonMic ? micX() + ICOON + 10 : tegelX(0); }
static int pctX() { return spkX() + ICOON + 6; }
static int pctBreedte() { sd->setFont(&fonts::Font4); return sd->textWidth("100%"); }
static int tekstX() {
  if (toonSpk) return pctX() + pctBreedte() + 24;
  if (toonMic) return micX() + ICOON + 24;
  return tegelX(0);
}
static int hoesX() { return rasterRechts() - hoesMaat; }
static int hoesY() { return strookY() + (strookH() - hoesMaat) / 2; }
// Er speelt iets: dan is de hoesplek in gebruik (echte hoes of noot-vlak).
static bool hoesPlek() { return hoesAan || titel[0]; }
static int tekstRechts() { return hoesPlek() ? hoesX() - 10 : rasterRechts(); }
// Het "nu speelt"-vak (omlijnd, is een knop naar de Spotify-modus)
static int vakX() { return tekstX() - 10; }
static bool inVak(int x, int y) {
  return x >= vakX() && x <= rasterRechts() && y >= strookY() && y < strookY() + strookH();
}

// Spotify-modus: achtergrondverloop van de kleur van de albumhoes (boven) naar
// bijna zwart (onder). De app stuurt de kleur (KLEUR:r:g:b).
uint8_t spR = 40, spG = 40, spB = 48;
static uint16_t verloopKleur(int y) {
  int t = constrain(y * 256 / sd->height(), 0, 255);
  return sd->color565(spR + ((12 - spR) * t >> 8), spG + ((12 - spG) * t >> 8),
                      spB + ((14 - spB) * t >> 8));
}
static void verloop(int x, int y, int w, int h) {
  sd->startWrite();
  for (int i = 0; i < h; i++) sd->fillRect(x, y + i, w, 1, verloopKleur(y + i));
  sd->endWrite();
}

static uint16_t icoonKleur(int welke) {
  return activiteit[welke] > 0 ? sd->color565(235, 55, 45) : sd->color565(90, 96, 108);
}

static void tekenMic() {
  if (!toonMic || modus != MODUS_NORMAAL) return;
  int x = micX(), y = icoonY(), s = ICOON;
  uint16_t k = icoonKleur(0);
  sd->fillRect(x, y, s, s, ACHTERGROND_KLEUR);
  sd->fillRoundRect(x + s * 34 / 100, y, s * 32 / 100, s * 55 / 100, s * 16 / 100, k);
  sd->fillArc(x + s / 2, y + s * 40 / 100, s * 31 / 100, s * 31 / 100 - 3, 0, 180, k);
  sd->fillRect(x + s / 2 - 1, y + s * 71 / 100, 3, s * 17 / 100, k);
  sd->fillRect(x + s * 30 / 100, y + s - 3, s * 40 / 100, 3, k);
}

static void tekenSpk() {
  if (!toonSpk || modus != MODUS_NORMAAL) return;
  int x = spkX(), y = icoonY(), s = ICOON;
  uint16_t k = icoonKleur(1);
  sd->fillRect(x, y, s, s, ACHTERGROND_KLEUR);
  int cy = y + s / 2;
  sd->fillRect(x + s * 6 / 100, cy - s * 15 / 100, s * 20 / 100, s * 30 / 100, k);
  sd->fillTriangle(x + s * 24 / 100, cy, x + s * 52 / 100, y + s * 10 / 100,
                   x + s * 52 / 100, y + s * 90 / 100, k);
  sd->fillRect(x + s * 24 / 100, cy - s * 15 / 100, s * 28 / 100, s * 30 / 100, k);
  sd->fillArc(x + s * 52 / 100, cy, s * 22 / 100, s * 22 / 100 - 3, 300, 60, k);
  sd->fillArc(x + s * 52 / 100, cy, s * 40 / 100, s * 40 / 100 - 3, 300, 60, k);
  if (volumeStil) {                       // geluid uit: streep (wit op een rood pictogram)
    uint16_t streep = activiteit[1] > 0 ? TFT_WHITE : TFT_RED;
    sd->drawWideLine(x + 2, y + 2, x + s - 2, y + s - 2, 3.0f, TFT_BLACK);
    sd->drawWideLine(x + 2, y + 2, x + s - 2, y + s - 2, 1.6f, streep);
  }
}

static void tekenVolume() {
  if (!toonSpk || modus != MODUS_NORMAAL) return;
  int x = pctX(), b = pctBreedte();
  sd->fillRect(x, strookY(), b + 4, strookH(), ACHTERGROND_KLEUR);
  if (volumePct < 0) return;
  char t[8];
  snprintf(t, sizeof(t), "%d%%", volumePct);
  sd->setFont(&fonts::Font4);
  sd->setTextDatum(textdatum_t::middle_left);
  uint16_t k = volumeStil ? sd->color565(110, 116, 128) : TFT_WHITE;
  sd->setTextColor(k, ACHTERGROND_KLEUR);
  sd->drawString(t, x, strookY() + strookH() / 2);
}

// ---------------------------------------------------------------------------
// Titel en artiest. Past een regel niet, dan rolt hij voorbij zoals in
// Spotify: 2 s stil, dan naar links tot het begin er weer staat (met wat
// ruimte ertussen), weer 2 s stil, enzovoort. Titel en artiest rollen los van
// elkaar, en alleen als ze niet passen.
// Zuinig: elke regel wordt één keer getekend in een sprite in PSRAM; bij het
// rollen gaat alleen het zichtbare stuk naar het scherm. Het rollen gebeurt
// helemaal hier, zonder de app of de USB-verbinding.
// ---------------------------------------------------------------------------
struct RolRegel {
  LGFX_Sprite* spr = nullptr;
  int x = 0, y = 0, b = 0, h = 0;   // vak op het scherm
  int periode = 0;                  // tekstbreedte + tussenruimte
  int stap = 0;                     // huidige verschuiving in pixels
  uint32_t pauzeTot = 0;
  bool rolt = false;
};
RolRegel rolTitel, rolArtiest;
static const int      ROL_TUSSENRUIMTE = 48;
static const uint32_t ROL_PAUZE_MS = 2000;
static const uint32_t ROL_FRAME_MS = 33;      // 1 pixel per frame: ~30 pixels per seconde
uint32_t rolVolgende = 0;

static void vergeetRolRegel(RolRegel& r) {
  if (r.spr) { r.spr->deleteSprite(); delete r.spr; r.spr = nullptr; }
  r.rolt = false;
}

static void tekenRolRegel(RolRegel& r) {
  sd->setClipRect(r.x, r.y, r.b, r.h);
  r.spr->pushSprite(sd, r.x - r.stap, r.y);
  if (r.periode - r.stap < r.b)                 // het begin schuift er alweer achteraan
    r.spr->pushSprite(sd, r.x - r.stap + r.periode, r.y);
  sd->clearClipRect();
}

static void maakRolRegel(RolRegel& r, const char* tekst, const lgfx::IFont* font,
                         uint16_t kleur, int x, int y, int b, bool opVerloop = false) {
  vergeetRolRegel(r);
  r.x = x; r.y = y; r.b = b;
  sd->setFont(font);
  r.h = sd->fontHeight();
  if (opVerloop) verloop(x, y, max(0, b), r.h);
  else sd->fillRect(x, y, max(0, b), r.h, ACHTERGROND_KLEUR);
  if (!tekst[0] || b < 20) return;
  sd->setTextDatum(textdatum_t::top_left);
  if (opVerloop) sd->setTextColor(kleur);          // doorzichtig: verloop blijft zichtbaar
  else sd->setTextColor(kleur, ACHTERGROND_KLEUR);
  int tekstB = sd->textWidth(tekst);
  if (tekstB <= b) {                            // past: gewoon tekenen, niets te rollen
    sd->drawString(tekst, x, y);
    return;
  }
  r.periode = min(tekstB + ROL_TUSSENRUIMTE, 4096);
  r.spr = new LGFX_Sprite(&lcd);
  r.spr->setPsram(true);
  r.spr->setColorDepth(16);
  if (!r.spr->createSprite(r.periode, r.h)) {
    // Geen geheugen: dan maar stilstaand en afgekapt.
    delete r.spr; r.spr = nullptr;
    sd->setClipRect(x, y, b, r.h);
    sd->drawString(tekst, x, y);
    sd->clearClipRect();
    return;
  }
  if (opVerloop) {
    for (int i = 0; i < r.h; i++) r.spr->fillRect(0, i, r.periode, 1, verloopKleur(y + i));
  } else {
    r.spr->fillScreen(ACHTERGROND_KLEUR);
  }
  r.spr->setFont(font);
  r.spr->setTextDatum(textdatum_t::top_left);
  if (opVerloop) r.spr->setTextColor(kleur);
  else r.spr->setTextColor(kleur, ACHTERGROND_KLEUR);
  r.spr->drawString(tekst, 0, 0);
  r.stap = 0;
  r.rolt = true;
  r.pauzeTot = millis() + ROL_PAUZE_MS;
  tekenRolRegel(r);
}

// Vanuit loop(): één pixel verder, ~30 keer per seconde, alleen als er iets rolt.
void rolTekst() {
  if (modus == MODUS_LADEN) return;
  if ((!balkAan && modus != MODUS_SPOTIFY) || (!rolTitel.rolt && !rolArtiest.rolt)) return;
  uint32_t nu = millis();
  if ((int32_t)(nu - rolVolgende) < 0) return;
  rolVolgende = nu + ROL_FRAME_MS;
  RolRegel* regels[2] = {&rolTitel, &rolArtiest};
  for (RolRegel* r : regels) {
    if (!r->rolt || (int32_t)(nu - r->pauzeTot) < 0) continue;
    if (++r->stap >= r->periode) {              // weer rond: begin staat er, even pauze
      r->stap = 0;
      r->pauzeTot = nu + ROL_PAUZE_MS;
    }
    tekenRolRegel(*r);
  }
}

// Donker vlak met een muzieknoot: op de plek van de hoes als een nummer geen
// hoes heeft (strook én Spotify-modus). Getekend voor maat 160, geschaald.
static void tekenNootVlak(int x, int y, int maat) {
  sd->fillRect(x, y, maat, maat, sd->color565(34, 36, 42));   // recht, net als een hoes
  uint16_t k = sd->color565(90, 96, 108);
  int cx = x + maat / 2, cy = y + maat / 2;
  auto m = [maat](int v) { return v * maat / 160; };
  sd->fillEllipse(cx - m(12), cy + m(22), m(14), m(10), k);
  sd->fillRect(cx, cy - m(34), max(2, m(5)), m(56), k);
  sd->fillTriangle(cx + m(5), cy - m(34), cx + m(30), cy - m(22), cx + m(5), cy - m(14), k);
}

// Kleine muzieknoot achter "Muziek" (zelf getekend: zit niet in elk lettertype).
static void tekenNoot(int x, int midden, uint16_t k) {
  sd->fillEllipse(x + 4, midden + 5, 4, 3, k);
  sd->fillRect(x + 7, midden - 8, 2, 13, k);
  sd->fillTriangle(x + 9, midden - 8, x + 14, midden - 4, x + 9, midden - 3, k);
}

static void tekenTitel() {
  if (modus != MODUS_NORMAAL) return;
  int x = tekstX(), r = tekstRechts();
  int y = strookY();
  // Muziekdeel leegmaken (zonder de hoesplek als er iets speelt).
  sd->fillRect(x, y, (hoesPlek() ? hoesX() - 2 : rasterRechts()) - x, strookH(), ACHTERGROND_KLEUR);
  if (!titel[0]) {
    vergeetRolRegel(rolTitel);
    vergeetRolRegel(rolArtiest);
    // "Muziek" met een muzieknoot erachter, samen gecentreerd in het muziekvak.
    uint16_t grijs = sd->color565(110, 116, 128);
    const int noot = 15, tussen = 6;
    sd->setFont(&fonts::efontJA_16);
    sd->setTextDatum(textdatum_t::middle_left);
    sd->setTextColor(grijs, ACHTERGROND_KLEUR);
    int tw = sd->textWidth("Muziek");
    int rechts = hoesAan ? hoesX() - 2 : rasterRechts();
    int begin = x + (rechts - x - (tw + tussen + noot)) / 2;
    int midden = y + strookH() / 2;
    sd->drawString("Muziek", begin, midden);
    tekenNoot(begin + tw + tussen, midden, grijs);
    return;
  }
  sd->setFont(&fonts::efontJA_24);
  int hT = sd->fontHeight();
  sd->setFont(&fonts::efontJA_16);
  int hA = sd->fontHeight();
  int blok = artiest[0] ? hT + 4 + hA : hT;
  int boven = y + (strookH() - blok) / 2;
  maakRolRegel(rolTitel, titel, &fonts::efontJA_24, TFT_WHITE, x, boven, r - x);
  maakRolRegel(rolArtiest, titel[0] ? artiest : "", &fonts::efontJA_16,
               sd->color565(150, 156, 168), x, boven + hT + 4, r - x);
}

static void tekenHoes() {
  if (!balkAan || modus != MODUS_NORMAAL || hoesMaat <= 0) return;
  if (hoesAan && hoesBuf) {
    sd->pushImage(hoesX(), hoesY(), hoesMaat, hoesMaat,
                  reinterpret_cast<const lgfx::rgb888_t*>(hoesBuf));
  } else if (titel[0]) {
    tekenNootVlak(hoesX(), hoesY(), hoesMaat);   // speelt, maar zonder hoes
  }
}

// Omlijning van het "nu speelt"-vak: altijd zichtbaar, het is een knop.
// Subtiele scheidingslijnen: één onder de tegels, en één tussen de
// pictogrammen/volume en het muziekdeel (dat hele deel is de knop).
static void tekenVak() {
  if (!balkAan || modus != MODUS_NORMAAL) return;
  uint16_t lijn = sd->color565(48, 52, 60);
  sd->drawFastHLine(tegelX(0), strookY() - TEGEL_AFSTAND / 2, rasterRechts() - tegelX(0), lijn);
  sd->drawFastVLine(vakX(), strookY() + 10, strookH() - 20, lijn);
}


static void wisStrook() {
  if (modus != MODUS_NORMAAL) return;
  int y = strookY();
  sd->fillRect(0, y, sd->width(), sd->height() - y, ACHTERGROND_KLEUR);
}

void tekenBalken() {                      // de hele strook
  if (!balkAan || modus != MODUS_NORMAAL) return;
  tekenVak();
  tekenMic();
  tekenSpk();
  tekenVolume();
  tekenTitel();
  tekenHoes();
}

void wisBalken() { wisStrook(); }

// Hoes erbij of eraf: de tekstruimte wordt smaller/breder.
void zetHoes(bool aan) {
  if (aan == hoesAan) {
    if (aan) tekenHoes();                 // nieuw plaatje, zelfde plek
    return;
  }
  hoesAan = aan;
  if (!balkAan || modus != MODUS_NORMAAL) return;
  if (!aan) sd->fillRect(hoesX(), hoesY(), hoesMaat, hoesMaat, ACHTERGROND_KLEUR);
  tekenTitel();
  tekenHoes();
}

void tekenSpotify();   // Spotify-modus, staat hieronder

void herstartOpbouw();   // laadscherm, staat hieronder

void tekenAlleTegels() {
  if (modus == MODUS_LADEN) {             // laadscherm blijft staan
    if (opbouwStap > 0) herstartOpbouw(); // half opgebouwd en alles veranderd: opnieuw
    return;
  }
  if (modus == MODUS_SPOTIFY) { tekenSpotify(); return; }   // tegels zijn dan niet te zien
  sd->fillScreen(ACHTERGROND_KLEUR);
  for (int i = 0; i < AANTAL_TILES; i++) tekenTegel(i);
  tekenBalken();
}

// Rand verplaatsen naar tegel i (of weghalen met -1). Eerst de oude tegel
// zonder rand hertekenen, zodat er nooit een rand achterblijft, ook niet bij
// snel achter elkaar op verschillende tegels tikken.
void zetMarkering(int i, uint16_t kleur = TFT_WHITE) {
  if (markeerTegel == i && markeerKleur == kleur) return;
  int oud = markeerTegel;
  markeerTegel = i;
  markeerKleur = kleur;
  if (oud >= 0 && oud != i) tekenTegel(oud);
  if (i >= 0) tekenTegel(i);
}

// ===========================================================================
// Spotify-modus: muziekbediening op het hele scherm (zoals CarPlay / Car Thing)
//
//   [<]                                                     (terug)
//   +--------+   Titel (groot, rolt als hij niet past)
//   |  hoes  |   Artiest
//   +--------+
//   1:23  =======o--------------------------------------  3:45
//   [geluid uit] [-]    [vorige] [play/pauze] [volgende]    [+]  45%
//
// Play/pauze, vorige, volgende en het volume gaan als gewone mediatoetsen naar
// de computer (werkt overal, ook direct). Verspringen op de tijdlijn kan
// alleen via de app (SPRING:<ms>). De positie loopt hier zelf door tussen de
// meldingen van de app (POS), dus de app hoeft niet te blijven sturen.
// Alles hieronder doet alleen iets als modus == MODUS_SPOTIFY.
// ===========================================================================
static const int SP_GROOT = 160;          // grote albumhoes 160x160
uint8_t* grootBuf = nullptr;
bool     grootAan = false;
uint32_t posMs = 0, duurMs = 0, posGezetOp = 0;
bool     speelt = false;
bool     spLive = false;                  // livestream (radio): geen tijdlijn, wel "LIVE"
bool     slepen = false;
uint32_t sleepPos = 0, sleepGetekendOp = 0;
int      sleepX = -1;
int      spKnopVast = -1;                 // ingedrukte knop (oplichten / volume herhalen)
uint32_t spHerhaalVolgende = 0;
uint32_t spVolgendeTik = 0;
int      spGetoondeSec = -1;
int      spGetoondePx  = -1;
LGFX_Sprite* tijdSpr = nullptr;           // tijdlijn eerst in geheugen, dan in één keer (geen flikkeren)

static const int SP_HOES_X = 20, SP_HOES_Y = 52;
static const int SP_TEKST_X = 196, SP_TEKST_R = 464;
static const int SP_TIJD_Y = 238;          // midden van de tijdlijn
static const int SP_BALK_X0 = 72, SP_BALK_X1 = 408;
static const int SP_KNOP_Y = 288;          // midden van de knoppenrij
enum SpKnop { K_TERUG = 0, K_STIL, K_ZACHT, K_VORIGE, K_PP, K_VOLGENDE, K_HARD, K_AANTAL };
static const int SP_KNOP_X[K_AANTAL] = {28, 40, 104, 180, 240, 300, 376};

static uint32_t huidigePos() {
  if (!speelt) return posMs;
  uint32_t p = posMs + (millis() - posGezetOp);
  return duurMs ? min(p, duurMs) : p;
}

static void tijdTekst(uint32_t ms, char* uit, size_t n) {
  uint32_t s = ms / 1000;
  if (s >= 3600) snprintf(uit, n, "%u:%02u:%02u", s / 3600, (s / 60) % 60, s % 60);
  else snprintf(uit, n, "%u:%02u", s / 60, s % 60);
}

static void spTerug() {
  if (modus != MODUS_SPOTIFY) return;     // al terug naar de tegels: niets tekenen
  int cx = SP_KNOP_X[K_TERUG], cy = 28;
  verloop(cx - 22, cy - 22, 44, 44);
  uint16_t k = spKnopVast == K_TERUG ? TFT_WHITE : sd->color565(220, 220, 225);
  if (spKnopVast == K_TERUG) sd->fillCircle(cx, cy, 19, sd->color565(80, 80, 90));
  sd->drawCircle(cx, cy, 19, k);
  sd->drawWideLine(cx + 4, cy - 9, cx - 5, cy, 2.0f, k);
  sd->drawWideLine(cx - 5, cy, cx + 4, cy + 9, 2.0f, k);
}

static void spHoes() {
  if (modus != MODUS_SPOTIFY) return;     // al terug naar de tegels: niets tekenen
  if (grootAan && grootBuf) {
    sd->pushImage(SP_HOES_X, SP_HOES_Y, SP_GROOT, SP_GROOT,
                  reinterpret_cast<const lgfx::rgb888_t*>(grootBuf));
    return;
  }
  // Nog geen hoes (of het nummer heeft er geen): donker vlak met een muzieknoot
  verloop(SP_HOES_X, SP_HOES_Y, SP_GROOT, SP_GROOT);
  tekenNootVlak(SP_HOES_X, SP_HOES_Y, SP_GROOT);
}

static void spTekst() {
  if (modus != MODUS_SPOTIFY) return;     // al terug naar de tegels: niets tekenen
  int b = SP_TEKST_R - SP_TEKST_X;
  sd->setFont(&fonts::lgfxJapanGothicP_32);
  int hT = sd->fontHeight();
  maakRolRegel(rolTitel, titel[0] ? titel : "Er speelt niets", &fonts::lgfxJapanGothicP_32,
               titel[0] ? TFT_WHITE : sd->color565(160, 165, 175), SP_TEKST_X, 84, b, true);
  maakRolRegel(rolArtiest, titel[0] ? artiest : "", &fonts::lgfxJapanGothicP_24,
               sd->color565(205, 208, 215), SP_TEKST_X, 84 + hT + 8, b, true);
}

static int spBalkX(uint32_t pos) {
  if (!duurMs) return SP_BALK_X0;
  return SP_BALK_X0 + (int)((uint64_t)min(pos, duurMs) * (SP_BALK_X1 - SP_BALK_X0) / duurMs);
}

// Tijdlijn tekenen op g; dy = verschuiving van schermcoördinaten naar g
// (sprite: -bovenkant van de strook, scherm: 0).
static void tekenTijdlijnOp(lgfx::LovyanGFX& g, int dy, uint32_t pos) {
  const int y0 = SP_TIJD_Y - 14;
  for (int i = 0; i < 28; i++) g.fillRect(0, y0 + i + dy, g.width(), 1, verloopKleur(y0 + i));
  if (spLive) {
    // Livestream: er is geen begin of eind, dus geen tijdlijn maar een LIVE-label.
    int cx = g.width() / 2, cy = SP_TIJD_Y + dy;
    g.fillRoundRect(cx - 34, cy - 11, 68, 22, 11, lcd.color565(225, 45, 45));
    g.fillCircle(cx - 20, cy, 4, TFT_WHITE);
    g.setFont(&fonts::Font2);
    g.setTextDatum(textdatum_t::middle_left);
    g.setTextColor(TFT_WHITE);
    g.drawString("LIVE", cx - 11, cy);
    return;
  }
  char t[12];
  g.setFont(&fonts::Font2);
  g.setTextColor(lcd.color565(225, 225, 230));
  tijdTekst(pos, t, sizeof(t));
  g.setTextDatum(textdatum_t::middle_left);
  g.drawString(t, 18, SP_TIJD_Y + dy);
  tijdTekst(duurMs, t, sizeof(t));
  g.setTextDatum(textdatum_t::middle_right);
  g.drawString(duurMs ? t : "-:--", 462, SP_TIJD_Y + dy);
  int px = spBalkX(pos);
  g.fillRoundRect(SP_BALK_X0, SP_TIJD_Y - 2 + dy, SP_BALK_X1 - SP_BALK_X0, 4, 2,
                  lcd.color565(105, 108, 118));
  if (px > SP_BALK_X0) g.fillRoundRect(SP_BALK_X0, SP_TIJD_Y - 2 + dy, px - SP_BALK_X0, 4, 2, TFT_WHITE);
  g.fillCircle(px, SP_TIJD_Y + dy, slepen ? 9 : 6, TFT_WHITE);
}

static void spTijdlijn(uint32_t pos) {
  if (modus != MODUS_SPOTIFY) return;     // al terug naar de tegels: niets tekenen
  const int y0 = SP_TIJD_Y - 14;
  if (!tijdSpr) {
    tijdSpr = new LGFX_Sprite(&lcd);
    tijdSpr->setColorDepth(16);
    if (!tijdSpr->createSprite(lcd.width(), 28)) { delete tijdSpr; tijdSpr = nullptr; }
  }
  if (tijdSpr) {
    tekenTijdlijnOp(*tijdSpr, -y0, pos);
    tijdSpr->pushSprite(sd, 0, y0);       // in één keer: geen leeg moment, geen flikkeren
  } else {
    tekenTijdlijnOp(*sd, 0, pos);
  }
  spGetoondeSec = pos / 1000;
  spGetoondePx = spBalkX(pos);
}

static void spSpeaker(int cx, int cy, uint16_t k) {
  sd->fillRect(cx - 12, cy - 5, 6, 10, k);
  sd->fillTriangle(cx - 7, cy, cx + 2, cy - 11, cx + 2, cy + 11, k);
  sd->fillRect(cx - 7, cy - 5, 9, 10, k);
  sd->fillArc(cx + 2, cy, 7, 5, 300, 60, k);
  sd->fillArc(cx + 2, cy, 13, 11, 300, 60, k);
}

static void spKnop(int k) {
  if (modus != MODUS_SPOTIFY) return;     // al terug naar de tegels: niets tekenen
  int cx = SP_KNOP_X[k], cy = SP_KNOP_Y;
  bool vast = spKnopVast == k;
  verloop(cx - 30, cy - 30, 60, 60);
  uint16_t wit = TFT_WHITE, zacht = sd->color565(220, 220, 225);
  if (vast && k != K_PP) sd->fillCircle(cx, cy, 24, sd->color565(80, 80, 90));
  switch (k) {
    case K_STIL:
      spSpeaker(cx, cy, zacht);
      if (volumeStil) {
        sd->drawWideLine(cx - 14, cy - 14, cx + 14, cy + 14, 3.0f, TFT_BLACK);
        sd->drawWideLine(cx - 14, cy - 14, cx + 14, cy + 14, 1.6f, TFT_RED);
      }
      break;
    case K_ZACHT:
    case K_HARD:
      sd->drawCircle(cx, cy, 19, zacht);
      sd->fillRect(cx - 9, cy - 1, 19, 3, zacht);
      if (k == K_HARD) sd->fillRect(cx - 1, cy - 9, 3, 19, zacht);
      break;
    case K_VORIGE:
      sd->fillRect(cx - 14, cy - 12, 4, 24, wit);
      sd->fillTriangle(cx + 12, cy - 12, cx + 12, cy + 12, cx - 9, cy, wit);
      break;
    case K_VOLGENDE:
      sd->fillRect(cx + 10, cy - 12, 4, 24, wit);
      sd->fillTriangle(cx - 12, cy - 12, cx - 12, cy + 12, cx + 9, cy, wit);
      break;
    case K_PP: {
      sd->fillCircle(cx, cy, vast ? 24 : 26, wit);
      uint16_t d = sd->color565(18, 18, 22);
      if (speelt) {
        sd->fillRect(cx - 9, cy - 11, 6, 22, d);
        sd->fillRect(cx + 3, cy - 11, 6, 22, d);
      } else {
        sd->fillTriangle(cx - 6, cy - 12, cx - 6, cy + 12, cx + 12, cy, d);
      }
      break;
    }
  }
}

static void spVolume() {
  if (modus != MODUS_SPOTIFY) return;     // al terug naar de tegels: niets tekenen
  verloop(406, SP_KNOP_Y - 16, 70, 32);
  if (volumePct < 0) return;
  char t[8];
  snprintf(t, sizeof(t), "%d%%", volumePct);
  sd->setFont(&fonts::Font4);
  sd->setTextDatum(textdatum_t::middle_left);
  sd->setTextColor(volumeStil ? sd->color565(140, 140, 150) : TFT_WHITE);
  sd->drawString(t, 408, SP_KNOP_Y);
}

bool     spHertekenen = false;            // volledig hertekenen gepland (nieuw nummer)
uint32_t spHertekenOm = 0;

void tekenSpotify() {
  if (modus != MODUS_SPOTIFY) return;
  spHertekenen = false;
  // Eerst het hele scherm opbouwen in PSRAM, dan in één keer laten zien: geen
  // donkere flits meer bij een nieuw nummer. Lukt dat geheugen niet, dan
  // gewoon rechtstreeks (zoals vroeger).
  LGFX_Sprite* scherm = new LGFX_Sprite(&lcd);
  scherm->setPsram(true);
  scherm->setColorDepth(16);
  bool opbouw = scherm->createSprite(lcd.width(), lcd.height()) != nullptr;
  if (opbouw) sd = scherm;
  verloop(0, 0, lcd.width(), lcd.height());
  spTerug();
  spHoes();
  spTekst();
  spTijdlijn(slepen ? sleepPos : huidigePos());
  for (int k = K_STIL; k < K_AANTAL; k++) spKnop(k);
  spVolume();
  sd = &lcd;
  if (opbouw) scherm->pushSprite(&lcd, 0, 0);
  scherm->deleteSprite();
  delete scherm;
}

// Nieuw nummer: titel, kleur en positie komen vlak na elkaar binnen. Even
// wachten en dan alles in één keer tekenen (één beeld i.p.v. drie).
static void planHertekenen() {
  spHertekenen = true;
  spHertekenOm = millis() + 40;
}

static void meldApp(const char* regel) {
  if (appVerbonden && cdc) cdc.print(regel);
}

void vergeetLaden();        // laadscherm, staat hieronder
void toonTegelsNaLaden();

void spotifyAan() {
  if (modus == MODUS_LADEN) vergeetLaden();
  modus = MODUS_SPOTIFY;
  markeerTegel = -1;
  herhaalTegel = -1;
  vingerOpTegel = false;
  slepen = false;
  spKnopVast = -1;
  if (!grootBuf) grootBuf = (uint8_t*)heap_caps_malloc(SP_GROOT * SP_GROOT * 3,
                                                       MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  grootAan = false;                       // de app stuurt de grote hoes
  tekenSpotify();
  char r[24];
  snprintf(r, sizeof(r), "MODUS:1:%d\r\n", SP_GROOT);
  meldApp(r);
}

void spotifyUit(bool melden) {
  if (modus != MODUS_SPOTIFY) return;
  modus = MODUS_NORMAAL;
  slepen = false;
  spKnopVast = -1;
  vergeetRolRegel(rolTitel);
  vergeetRolRegel(rolArtiest);
  free(grootBuf);                         // geheugen terug: de normale modus heeft het niet nodig
  grootBuf = nullptr;
  grootAan = false;
  if (tijdSpr) { tijdSpr->deleteSprite(); delete tijdSpr; tijdSpr = nullptr; }
  toonTegelsNaLaden();                    // laadanimatie, dan in één keer de tegels
  if (melden) meldApp("MODUS:0\r\n");
}

static void drukMediaToets(uint16_t usage) {
  if (!tud_mounted()) return;
  stuurMedia(usage, 100);
  delay(15);
  stuurMedia(0, 100);
  stuurAllesLos();
}

static int spKnopOp(int x, int y) {
  if (x < 64 && y < 60) return K_TERUG;
  if (y >= 256) {
    for (int k = K_STIL; k < K_AANTAL; k++) {
      if (abs(x - SP_KNOP_X[k]) <= 30) return k;
    }
  }
  return -1;
}

static bool opTijdlijn(int x, int y) {
  return y >= 214 && y < 258 && x >= SP_BALK_X0 - 20 && x <= SP_BALK_X1 + 20;
}

static uint32_t posUitX(int x) {
  x = constrain(x, SP_BALK_X0, SP_BALK_X1);
  return duurMs ? (uint32_t)((uint64_t)(x - SP_BALK_X0) * duurMs / (SP_BALK_X1 - SP_BALK_X0)) : 0;
}

static void spDrukKnop(int k) {
  switch (k) {
    case K_STIL:     drukMediaToets(0x00E2); break;
    case K_ZACHT:    drukMediaToets(0x00EA); break;
    case K_HARD:     drukMediaToets(0x00E9); break;
    case K_VORIGE:   drukMediaToets(0x00B6); break;
    case K_VOLGENDE: drukMediaToets(0x00B5); break;
    case K_PP:
      drukMediaToets(0x00CD);
      posMs = huidigePos();               // meteen omzetten; de app bevestigt met POS
      posGezetOp = millis();
      speelt = !speelt;
      break;
  }
}

// Touch in de Spotify-modus (vanuit loop()).
void spotifyTouch(TouchEvent ev, int x, int y) {
  if (ev == DRUK) {
    if (duurMs && opTijdlijn(x, y)) {
      slepen = true;
      sleepX = x;
      sleepPos = posUitX(x);
      sleepGetekendOp = millis();
      spTijdlijn(sleepPos);
      return;
    }
    int k = spKnopOp(x, y);
    if (k < 0) return;
    if (k == K_TERUG) { spotifyUit(true); return; }
    spKnopVast = k;
    spDrukKnop(k);
    spKnop(k);
    if (k == K_ZACHT || k == K_HARD) spHerhaalVolgende = millis() + HERHAAL_START_MS;
  } else if (ev == LOSLATEN) {
    if (slepen) {
      slepen = false;
      posMs = sleepPos;
      posGezetOp = millis();
      char r[32];
      snprintf(r, sizeof(r), "SPRING:%u\r\n", (unsigned)sleepPos);
      meldApp(r);
      spTijdlijn(posMs);
    }
    if (spKnopVast >= 0) {
      int k = spKnopVast;
      spKnopVast = -1;
      spKnop(k);
    }
  } else {
    int vx, vy;
    bool vinger = touch.vingerOp(vx, vy);
    // Vegen over de tijdlijn: bolletje volgt de vinger (max ~25x per seconde)
    if (slepen && vinger && vx != sleepX && millis() - sleepGetekendOp > 30) {
      sleepX = vx;
      sleepPos = posUitX(vx);
      sleepGetekendOp = millis();
      spTijdlijn(sleepPos);
    }
    // Volume: blijven herhalen zolang de vinger op + of - staat
    if ((spKnopVast == K_ZACHT || spKnopVast == K_HARD) && vinger &&
        (int32_t)(millis() - spHerhaalVolgende) >= 0) {
      spDrukKnop(spKnopVast);
      spHerhaalVolgende = millis() + HERHAAL_INTERVAL_MS;
    }
  }
}

// Tijdlijn bijwerken als er een seconde verstreken is (alleen tijdens spelen).
void spotifyTik() {
  if (modus != MODUS_SPOTIFY || slepen || !speelt || !duurMs) return;
  uint32_t nu = millis();
  if ((int32_t)(nu - spVolgendeTik) < 0) return;
  spVolgendeTik = nu + 100;
  // Bijwerken zodra het bolletje een pixel verder moet of de seconde verspringt:
  // vloeiend, en toch alleen als er echt iets verandert.
  uint32_t pos = huidigePos();
  if ((int)(pos / 1000) != spGetoondeSec || spBalkX(pos) != spGetoondePx) spTijdlijn(pos);
}

// ---------------------------------------------------------------------------
// NVS: tegels laden/opslaan
// ---------------------------------------------------------------------------
Preferences nvs;

void laadTiles() {
  char ns[16];
  nvsNaam(actiefProfiel, ns, sizeof(ns));
  nvs.begin(ns, true);      // bestaat de naamruimte nog niet: alles leeg
  for (int i = 0; i < AANTAL_TILES; i++) {
    char keyL[8], keyA[8];
    snprintf(keyL, sizeof(keyL), "l%d", i);
    snprintf(keyA, sizeof(keyA), "a%d", i);
    String lbl = nvs.getString(keyL, "");
    String act = nvs.getString(keyA, "");
    char keyK[8];
    snprintf(keyK, sizeof(keyK), "k%d", i);
    tiles[i].kleur = nvs.getUInt(keyK, GEEN_KLEUR);
    strncpy(tiles[i].label, lbl.c_str(), sizeof(tiles[i].label) - 1);
    strncpy(tiles[i].actionText, act.c_str(), sizeof(tiles[i].actionText) - 1);
    tiles[i].label[sizeof(tiles[i].label) - 1] = 0;
    tiles[i].actionText[sizeof(tiles[i].actionText) - 1] = 0;

    // Een ongeldige oude actie (bijv. "test") doet gewoon niets.
    compileerActie(tiles[i].actionText, tiles[i]);
  }
  nvs.end();
}

// Kleur apart: alleen een sleutel als er een eigen kleur is (scheelt NVS-ruimte).
void bewaarTileKleur(int i) {
  char ns[16], keyK[8];
  nvsNaam(actiefProfiel, ns, sizeof(ns));
  snprintf(keyK, sizeof(keyK), "k%d", i);
  nvs.begin(ns, false);
  if (tiles[i].kleur == GEEN_KLEUR) nvs.remove(keyK);
  else nvs.putUInt(keyK, tiles[i].kleur);
  nvs.end();
}

void bewaarTile(int i) {
  char ns[16];
  nvsNaam(actiefProfiel, ns, sizeof(ns));
  nvs.begin(ns, false);
  char keyL[8], keyA[8];
  snprintf(keyL, sizeof(keyL), "l%d", i);
  snprintf(keyA, sizeof(keyA), "a%d", i);
  nvs.putString(keyL, tiles[i].label);
  nvs.putString(keyA, tiles[i].actionText);
  nvs.end();
}

// ---------------------------------------------------------------------------
// Profielen beheren
// ---------------------------------------------------------------------------
void beeldStopMetFout(const char* reden);   // staat hieronder

void laadProfielTabel() {
  nvs.begin("profielen", true);
  for (int p = 1; p < MAX_PROFIELEN; p++) {
    char kId[8], kNm[8];
    snprintf(kId, sizeof(kId), "id%d", p);
    snprintf(kNm, sizeof(kNm), "nm%d", p);
    snprintf(profielen[p].id, sizeof(profielen[p].id), "%s", nvs.getString(kId, "").c_str());
    snprintf(profielen[p].naam, sizeof(profielen[p].naam), "%s", nvs.getString(kNm, "").c_str());
  }
  nvs.end();
}

void bewaarProfielInfo(int p) {
  nvs.begin("profielen", false);
  char kId[8], kNm[8];
  snprintf(kId, sizeof(kId), "id%d", p);
  snprintf(kNm, sizeof(kNm), "nm%d", p);
  if (profielen[p].id[0]) {
    nvs.putString(kId, profielen[p].id);
    nvs.putString(kNm, profielen[p].naam);
  } else {
    nvs.remove(kId);
    nvs.remove(kNm);
  }
  nvs.end();
}

int zoekProfiel(const char* id) {
  for (int p = 1; p < MAX_PROFIELEN; p++) {
    if (profielen[p].id[0] && !strcmp(profielen[p].id, id)) return p;
  }
  return -1;
}

int vrijProfiel() {
  for (int p = 1; p < MAX_PROFIELEN; p++) {
    if (!profielen[p].id[0]) return p;
  }
  return -1;
}

static void wisProfielOpslag(int p) {
  char ns[16];
  nvsNaam(p, ns, sizeof(ns));
  nvs.begin(ns, false);
  nvs.clear();
  nvs.end();
  for (int i = 0; i < AANTAL_TILES; i++) {
    char pad[24];
    beeldPad(p, i, pad, sizeof(pad));
    if (LittleFS.exists(pad)) LittleFS.remove(pad);
  }
}

// Labels, acties en plaatjes van profiel `van` naar `naar` kopiëren.
void kopieerProfiel(int van, int naar) {
  wisProfielOpslag(naar);
  char ns[16];
  String labels[AANTAL_TILES], acties[AANTAL_TILES];
  uint32_t kleuren[AANTAL_TILES];
  nvsNaam(van, ns, sizeof(ns));
  nvs.begin(ns, true);
  for (int i = 0; i < AANTAL_TILES; i++) {
    char keyL[8], keyA[8], keyK[8];
    snprintf(keyL, sizeof(keyL), "l%d", i);
    snprintf(keyA, sizeof(keyA), "a%d", i);
    snprintf(keyK, sizeof(keyK), "k%d", i);
    labels[i] = nvs.getString(keyL, "");
    acties[i] = nvs.getString(keyA, "");
    kleuren[i] = nvs.getUInt(keyK, GEEN_KLEUR);
  }
  nvs.end();
  nvsNaam(naar, ns, sizeof(ns));
  nvs.begin(ns, false);
  for (int i = 0; i < AANTAL_TILES; i++) {
    char keyL[8], keyA[8], keyK[8];
    snprintf(keyL, sizeof(keyL), "l%d", i);
    snprintf(keyA, sizeof(keyA), "a%d", i);
    snprintf(keyK, sizeof(keyK), "k%d", i);
    nvs.putString(keyL, labels[i]);
    nvs.putString(keyA, acties[i]);
    if (kleuren[i] != GEEN_KLEUR) nvs.putUInt(keyK, kleuren[i]);
  }
  nvs.end();

  if (!beeldenMogelijk) return;
  const size_t verwacht = (size_t)tegelGrootte() * tegelGrootte() * 3;
  for (int i = 0; i < AANTAL_TILES; i++) {
    char bron[24], doel[24];
    beeldPad(van, i, bron, sizeof(bron));
    beeldPad(naar, i, doel, sizeof(doel));
    if (!LittleFS.exists(bron)) continue;
    File in = LittleFS.open(bron, "r");
    if (!in || in.size() != verwacht) { if (in) in.close(); continue; }   // oud formaat: niet kopiëren
    size_t n = in.read(beeldBuf, beeldBufGrootte);   // beeldBuf is precies één tegel groot
    in.close();
    if (n != verwacht) continue;
    File uit = LittleFS.open(doel, "w");
    if (!uit) continue;
    size_t geschreven = uit.write(beeldBuf, n);
    uit.close();
    if (geschreven != n) LittleFS.remove(doel);       // opslag vol: liever geen half plaatje
  }
}

// Ander profiel tonen (en bewerken).
void wisselProfiel(int p) {
  if (beeld.actief) beeldStopMetFout("ERR:BEELD_PROFIELWISSEL");
  actiefProfiel = p;
  memset(tegelStaat, 0, sizeof(tegelStaat));
  markeerTegel = -1;
  herhaalTegel = -1;
  laadTiles();
  tekenAlleTegels();
}

// ---------------------------------------------------------------------------
// Laadscherm: ronddraaiende stippen (zoals een telefoon), alleen dat vlakje
// wordt elk beeld opnieuw getekend.
// ---------------------------------------------------------------------------
static const int      LAAD_PUNTEN   = 12;
static const int      LAAD_STRAAL   = 26;
static const int      LAAD_PUNT     = 5;
static const int      LAAD_VAK      = 2 * (LAAD_STRAAL + LAAD_PUNT + 2);
static const uint32_t LAAD_FRAME_MS = 33;      // ~30 beelden per seconde
static const uint32_t LAAD_RONDE_MS = 1000;    // één rondje per seconde
LGFX_Sprite* laadSpr = nullptr;
uint32_t laadVolgende = 0;

static void laadFrame() {
  if (!laadSpr) {
    laadSpr = new LGFX_Sprite(&lcd);
    laadSpr->setColorDepth(16);
    if (!laadSpr->createSprite(LAAD_VAK, LAAD_VAK)) {
      delete laadSpr;
      laadSpr = nullptr;
      return;
    }
  }
  float fase = (float)(millis() % LAAD_RONDE_MS) * LAAD_PUNTEN / LAAD_RONDE_MS;
  int m = LAAD_VAK / 2;
  laadSpr->fillSprite(ACHTERGROND_KLEUR);
  for (int k = 0; k < LAAD_PUNTEN; k++) {
    float hoek = k * 2.0f * PI / LAAD_PUNTEN - PI / 2;              // bovenaan, met de klok mee
    float leeftijd = fmodf(fase - k + LAAD_PUNTEN, LAAD_PUNTEN);    // 0 = de voorste stip
    float t = 1.0f - leeftijd / LAAD_PUNTEN;
    uint8_t g = 38 + (uint8_t)(217 * t * t);                        // staart vervaagt
    laadSpr->fillSmoothCircle(m + cosf(hoek) * LAAD_STRAAL, m + sinf(hoek) * LAAD_STRAAL,
                              LAAD_PUNT, laadSpr->color565(g, g, g));
  }
  laadSpr->pushSprite(lcd.width() / 2 - m, lcd.height() / 2 - m);
}

static const uint32_t LAAD_MIN_MS = 450;     // animatie minstens zo lang: anders flitst hij
LGFX_Sprite* opbouwSpr = nullptr;            // het tegelscherm, onzichtbaar opgebouwd (PSRAM)

static void tekenLaadscherm() {
  lcd.fillScreen(ACHTERGROND_KLEUR);
  laadSinds = millis();
  laadVolgende = 0;
  laadFrame();
}

static void stopOpbouw() {
  if (opbouwSpr) {
    opbouwSpr->deleteSprite();
    delete opbouwSpr;
    opbouwSpr = nullptr;
  }
  opbouwStap = -1;
  opbouwGemist = 0;
}

void herstartOpbouw() {
  if (opbouwStap > 0 && opbouwSpr) {
    opbouwSpr->fillScreen(ACHTERGROND_KLEUR);
    opbouwStap = 1;
    opbouwGemist = 0;
  }
}

// Laadscherm tonen (of laten staan) en op de app wachten, hooguit `ms`.
void startLaden(uint32_t ms) {
  laadUiterlijk = millis() + ms;
  if (modus == MODUS_SPOTIFY) spotifyUit(false);   // zet zelf het laadscherm neer
  stopOpbouw();                                    // eerst op de app wachten
  if (modus == MODUS_LADEN) return;
  modus = MODUS_LADEN;
  markeerTegel = -1;
  herhaalTegel = -1;
  vingerOpTegel = false;
  tekenLaadscherm();
}

// Laadscherm weg zonder iets te tekenen (er komt meteen iets anders).
void vergeetLaden() {
  wachtOpApp = false;
  stopOpbouw();
  if (laadSpr) {
    laadSpr->deleteSprite();
    delete laadSpr;
    laadSpr = nullptr;
  }
  if (modus == MODUS_LADEN) modus = MODUS_NORMAAL;
}

// Laadanimatie (als die er nog niet staat) en intussen de tegels onzichtbaar
// opbouwen; ze verschijnen in één keer (bouwStap).
void toonTegelsNaLaden() {
  wachtOpApp = false;
  if (modus != MODUS_LADEN) {
    modus = MODUS_LADEN;
    markeerTegel = -1;
    herhaalTegel = -1;
    vingerOpTegel = false;
    tekenLaadscherm();
  }
  if (opbouwStap < 0) opbouwStap = 0;
}

// Klaar met laden (app klaar, vangnet, of getikt).
void stopLaden() {
  if (modus == MODUS_LADEN) toonTegelsNaLaden();
  else wachtOpApp = false;
}

// Eén stap van het opbouwen; tussen de stappen door loopt de animatie door.
static void bouwStap() {
  if (opbouwStap == 0) {
    opbouwSpr = new LGFX_Sprite(&lcd);
    opbouwSpr->setPsram(true);
    opbouwSpr->setColorDepth(16);
    if (!opbouwSpr->createSprite(lcd.width(), lcd.height())) {
      delete opbouwSpr;
      opbouwSpr = nullptr;
      vergeetLaden();                      // geen geheugen: dan maar gewoon tekenen
      tekenAlleTegels();
      return;
    }
    opbouwSpr->fillScreen(ACHTERGROND_KLEUR);
    opbouwGemist = 0;
    opbouwStap = 1;
    return;
  }
  if (opbouwStap <= AANTAL_TILES) {        // één tegel per keer
    sd = opbouwSpr;
    modus = MODUS_NORMAAL;                 // tekenfuncties tekenen alleen in de normale modus
    tekenTegel(opbouwStap - 1);
    sd = &lcd;
    modus = MODUS_LADEN;
    opbouwStap++;
    return;
  }
  if ((int32_t)(millis() - (laadSinds + LAAD_MIN_MS)) < 0) return;   // animatie nog even
  // De strook als laatste (die verandert het vaakst), dan alles in één keer.
  sd = opbouwSpr;
  modus = MODUS_NORMAAL;
  tekenBalken();
  sd = &lcd;
  opbouwSpr->pushSprite(&lcd, 0, 0);
  uint32_t gemist = opbouwGemist;
  vergeetLaden();                          // modus is al normaal; sprites weg
  for (int i = 0; i < AANTAL_TILES; i++) {
    if (gemist & (1u << i)) tekenTegel(i); // veranderde terwijl hij al opgebouwd was
  }
}

void laadTik() {
  if (modus != MODUS_LADEN) return;
  uint32_t nu = millis();
  if (opbouwStap < 0) {
    // Wachten op de app; die is weg, of het duurt te lang: dan de tegels.
    if ((wachtOpApp && !cdc) || (int32_t)(nu - laadUiterlijk) >= 0) toonTegelsNaLaden();
  } else {
    bouwStap();
    if (modus != MODUS_LADEN) return;
  }
  if ((int32_t)(nu - laadVolgende) < 0) return;
  laadVolgende = nu + LAAD_FRAME_MS;
  laadFrame();
}

// USB weg of (opnieuw) aangesloten: terug naar Standaard tot de app zich meldt.
void verwerkUsbWissel() {
  if (!naarStandaard) return;
  naarStandaard = false;
  klaarDoorApp = false;
  wachtOpApp = false;
  startLaden(LAAD_VANGNET_MS);     // nieuwe computer: laadscherm tot zijn app klaar is
  if (actiefProfiel != 0) wisselProfiel(0);
}

// ---------------------------------------------------------------------------
// Beeldupload helpers
// ---------------------------------------------------------------------------
void beeldStopMetFout(const char* reden) {
  if (beeld.bestand) beeld.bestand.close();
  beeld.naarRam = 0;
  bool wasActief = beeld.actief;
  beeld.actief = false;
  int i = beeld.tegel;
  beeld.tegel = -1;
  kadensLen = 0;
  logBoodschap(reden);
  if (wasActief) {
    char melding[32];
    snprintf(melding, sizeof(melding), "ERR:BEELD %s", reden);
    cdc.println(melding);
  }
  tekenAlleTegels();   // eventuele halve bestanden niet meer tonen als ze kapot zijn
}

void zetHoes(bool aan);   // staat hierboven bij de balken

void verwerkKadens() {
  // Kadens volledig binnen (512B) of laatste kadens -> wegschrijven.
  size_t teSchrijven = (size_t)kadensLen;
  if (beeld.naarRam) {
    // Albumhoes (klein voor de strook, groot voor de Spotify-modus): alleen in RAM.
    uint8_t* doel = beeld.naarRam == 1 ? hoesBuf : grootBuf;
    if (!doel) { beeldStopMetFout("ERR:HOES_GEHEUGEN"); return; }
    memcpy(doel + (beeld.ontvangen - teSchrijven), kadensBuff, teSchrijven);
    kadensLen = 0;
    if (beeld.ontvangen >= beeld.totaal) {
      uint8_t soort = beeld.naarRam;
      beeld.actief = false;
      beeld.naarRam = 0;
      if (soort == 1) {
        zetHoes(true);
        cdc.println("OK HOES DONE");
      } else {
        grootAan = true;
        if (modus == MODUS_SPOTIFY) spHoes();
        cdc.println("OK GROOT DONE");
      }
    } else {
      cdc.println("AK");
    }
    return;
  }
  ssize_t geschreven = beeld.bestand.write(kadensBuff, teSchrijven);
  kadensLen = 0;

  if (geschreven != (ssize_t)teSchrijven) {
    beeldStopMetFout("ERR:BEELD_SCHRIJVEN");
    return;
  }

  if (beeld.ontvangen >= beeld.totaal) {
    // Heel beeld binnen: afsluiten en direct op het scherm tonen.
    beeld.bestand.close();
    int i = beeld.tegel;
    beeld.actief = false;
    beeld.tegel = -1;
    tekenAlleTegels();
    char melding[24];
    snprintf(melding, sizeof(melding), "OK IMG DONE:%d", i);
    cdc.println(melding);
  } else {
    cdc.println("AK");   // ack: host mag de volgende kadens sturen
  }
}

void verwerkBeeldByte(uint8_t b) {
  beeld.laatsteByteMs = millis();
  if (kadensLen < KADENGROOTTE) {
    kadensBuff[kadensLen++] = b;
  } else {
    // unexpected: buffer vol voordat de kadenslimiet was bereikt — safety net
    beeldStopMetFout("ERR:BEELD_KADENS_OVERLOOP");
    return;
  }
  beeld.ontvangen++;
  if (beeld.ontvangen >= beeld.totaal || kadensLen == KADENGROOTTE) {
    verwerkKadens();
  }
}

void verwerkRegel(char* regel);   // forward-declaratie (definitie staat hieronder)

// ---------------------------------------------------------------------------
// Plaatjes omschalen na een wijziging van het raster (bijv. 3x2 -> 4x2).
// Vierkante plaatjes van een andere maat worden één keer naar de huidige
// tegelmaat geschaald (gemiddelde van de bronpixels per doelpixel), zodat
// plaatjes, emoji en pictogrammen niet opnieuw geüpload hoeven te worden.
// ---------------------------------------------------------------------------
static bool schaalBeeldOm(const char* pad, int bron, int doel, uint8_t* bronBuf) {
  const size_t bronBytes = (size_t)bron * bron * 3, doelBytes = (size_t)doel * doel * 3;
  File in = LittleFS.open(pad, "r");
  if (!in) return false;
  size_t n = in.read(bronBuf, bronBytes);
  in.close();
  if (n != bronBytes) return false;
  for (int dy = 0; dy < doel; dy++) {
    int sy0 = dy * bron / doel, sy1 = max(sy0 + 1, (dy + 1) * bron / doel);
    for (int dx = 0; dx < doel; dx++) {
      int sx0 = dx * bron / doel, sx1 = max(sx0 + 1, (dx + 1) * bron / doel);
      uint32_t som0 = 0, som1 = 0, som2 = 0, aantal = 0;
      for (int sy = sy0; sy < sy1; sy++) {
        const uint8_t* p = bronBuf + ((size_t)sy * bron + sx0) * 3;
        for (int sx = sx0; sx < sx1; sx++, p += 3) {
          som0 += p[0]; som1 += p[1]; som2 += p[2]; aantal++;
        }
      }
      uint8_t* q = beeldBuf + ((size_t)dy * doel + dx) * 3;
      q[0] = som0 / aantal; q[1] = som1 / aantal; q[2] = som2 / aantal;
    }
  }
  // Eerst naar een tijdelijk bestand: valt de stroom weg, dan blijft het oude staan.
  char tmp[32];
  snprintf(tmp, sizeof(tmp), "%s.tmp", pad);
  File uit = LittleFS.open(tmp, "w");
  if (!uit) return false;
  size_t geschreven = uit.write(beeldBuf, doelBytes);
  uit.close();
  if (geschreven != doelBytes) { LittleFS.remove(tmp); return false; }
  LittleFS.remove(pad);
  return LittleFS.rename(tmp, pad);
}

void pasBeeldenAan() {
  if (!beeldenMogelijk) return;
  const int doel = tegelGrootte();
  uint8_t* bronBuf = nullptr;
  size_t bronGrootte = 0;
  int omgezet = 0, overgeslagen = 0;
  bool meldingGetoond = false;
  uint32_t start = millis();
  for (int p = 0; p < MAX_PROFIELEN; p++) {
    for (int i = 0; i < AANTAL_TILES; i++) {
      char pad[24];
      beeldPad(p, i, pad, sizeof(pad));
      if (!LittleFS.exists(pad)) continue;
      File f = LittleFS.open(pad, "r");
      size_t grootte = f ? f.size() : 0;
      if (f) f.close();
      if (grootte == (size_t)doel * doel * 3) continue;          // past al
      int bron = (int)lroundf(sqrtf(grootte / 3.0f));
      if (bron < 16 || bron > 480 || (size_t)bron * bron * 3 != grootte) {
        overgeslagen++;          // niet vierkant (heel oud formaat): blijft genegeerd
        continue;
      }
      if (!meldingGetoond) {
        lcd.fillScreen(ACHTERGROND_KLEUR);
        lcd.setFont(&fonts::Font2);
        lcd.setTextColor(TFT_WHITE, ACHTERGROND_KLEUR);
        lcd.setTextDatum(textdatum_t::middle_center);
        lcd.drawString("Plaatjes aanpassen aan de nieuwe tegelmaat...", lcd.width() / 2, lcd.height() / 2);
        digitalWrite(PIN_LCD_BL, HIGH);
        meldingGetoond = true;
      }
      size_t nodig = (size_t)bron * bron * 3;
      if (nodig > bronGrootte) {
        free(bronBuf);
        bronBuf = (uint8_t*)heap_caps_malloc(nodig, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        bronGrootte = bronBuf ? nodig : 0;
        if (!bronBuf) { Serial.println("BOOT: geen PSRAM voor omschalen"); return; }
      }
      if (schaalBeeldOm(pad, bron, doel, bronBuf)) omgezet++;
    }
  }
  free(bronBuf);
  if (omgezet || overgeslagen) {
    Serial.printf("BOOT: %d plaatjes omgeschaald naar %dx%d in %lu ms, %d overgeslagen\n",
                  omgezet, doel, doel, (unsigned long)(millis() - start), overgeslagen);
  }
}

// Verwerkt alle binnenkomende CDC-bytes: text-regels of kadens-beelddata.
void verwerkCdc() {
  // Verouderde halve regels weggooien als er een tijd geen bytes binnenkomen:
  // als de app halverwege een regel afgehaakt is (crash, kabel, onderbroken
  // upload), mag die rommel het volgende commando niet besmetten.
  static unsigned long laatsteRxMs = 0;
  if (rxLen > 0 && millis() - laatsteRxMs > 300) {
    rxLen = 0;
    rxRegel[0] = 0;
  }
  while (cdc.available() > 0) {
    int b = cdc.read();
    if (b < 0) break;
    laatsteRxMs = millis();
    if (beeld.actief) {
      verwerkBeeldByte((uint8_t)b);
    } else if (rxLen < (int)sizeof(rxRegel) - 1) {
      rxRegel[rxLen++] = (char)b;
      rxRegel[rxLen] = 0;   // ALTIJD termination: geen oude bytes meer na de regel
      if ((char)b == '\n') {
        verwerkRegel(rxRegel);
        rxLen = 0;
        rxRegel[0] = 0;
      }
    } else {
      // regel te lang: weggooien
      rxLen = 0;
      cdc.println("ERR:REGEL_TE_LANG");
    }
  }

  // Watchdog: host die halverwege is afgehaakt (kabel eruit, app dicht) mag de
  // upload niet voor altijd bevriezen.
  if (beeld.actief && millis() - beeld.laatsteByteMs > 5000) {
    beeldStopMetFout("ERR:BEELD_TIMEOUT");
  }
}

// ---------------------------------------------------------------------------
// Serieel commando's verwerken (aangeroepen bij een complete \\n-regel)
// ---------------------------------------------------------------------------
void verwerkRegel(char* regel) {
  // Trim trailing \r/\n
  int len = strlen(regel);
  while (len > 0 && (regel[len-1] == '\r' || regel[len-1] == '\n')) regel[--len] = 0;
  if (len == 0) return;
  if (wachtOpApp) laadUiterlijk = millis() + LAAD_APP_MAX_MS;   // app is nog bezig

  if (!strncmp(regel, "LICHT:", 6)) {
    verwerkUsbWissel();            // een openstaande USB-wissel eerst
    if (regel[6] == '0') {
      // App gaat laden: laadscherm. Was hij al eerder klaar (bijv. de app
      // herstart op dezelfde computer), dan blijven de tegels gewoon staan.
      if (!klaarDoorApp) startLaden(LAAD_APP_MAX_MS);
      wachtOpApp = modus == MODUS_LADEN;
      cdc.println("OK LICHT:0");
    } else {
      klaarDoorApp = true;
      stopLaden();
      cdc.println("OK LICHT:1");
    }
    return;
  }
  if (!strcmp(regel, "HELLO")) {
    cdc.println("OK STREAMDECK 12");
    return;
  }
  if (!strncmp(regel, "AGENT:", 6)) {
    // AGENT:<os>[:<id>:<naam>] — met ID krijgt deze computer een eigen profiel.
    char* os = regel + 6;
    char* id = strchr(os, ':');
    char* naam = nullptr;
    if (id) {
      *id++ = 0;
      naam = strchr(id, ':');
      if (naam) *naam++ = 0;
      // Ongeldige ID: weigeren i.p.v. stil Standaard geven (dan zou de app
      // per ongeluk Standaard bewerken in de veronderstelling dat het de
      // eigen tegels zijn).
      bool geldig = *id && strlen(id) < sizeof(profielen[0].id);
      for (const char* c = id; geldig && *c; c++) geldig = isalnum((unsigned char)*c);
      if (!geldig) {
        cdc.println("ERR:ONGELDIGE_ID");
        return;
      }
    }
    if      (!strcasecmp(os, "mac"))   hostOS = OS_MAC;
    else if (!strcasecmp(os, "win"))   hostOS = OS_WINDOWS;
    else if (!strcasecmp(os, "linux")) hostOS = OS_LINUX;
    else                               hostOS = OS_ONBEKEND;
    appVerbonden = true;
    verwerkUsbWissel();      // een nog openstaande USB-wissel eerst, dan dit profiel

    int slot = 0;
    const char* extra = "";
    if (id) {
      slot = zoekProfiel(id);
      if (slot < 0) {
        slot = vrijProfiel();
        if (slot < 0) {
          slot = 0;
          extra = ":VOL";                  // al 5 computers: deze krijgt Standaard
        } else {
          snprintf(profielen[slot].id, sizeof(profielen[slot].id), "%s", id);
          snprintf(profielen[slot].naam, sizeof(profielen[slot].naam), "%s", naam ? naam : "");
          bewaarProfielInfo(slot);
          kopieerProfiel(0, slot);         // nieuwe computer begint met Standaard
          extra = ":NIEUW";
        }
      } else if (naam && strncmp(naam, profielen[slot].naam, sizeof(profielen[slot].naam) - 1)) {
        snprintf(profielen[slot].naam, sizeof(profielen[slot].naam), "%s", naam);   // hernoemd
        bewaarProfielInfo(slot);
      }
    }
    if (slot != actiefProfiel) wisselProfiel(slot);
    char ant[32];
    snprintf(ant, sizeof(ant), "OK AGENT:%d%s", slot, extra);
    cdc.println(ant);
    return;
  }
  if (!strncmp(regel, "NIV:", 4)) {
    // NIV:<mic>:<spk>[:x] — activiteit: >0 actief (rood), 0 stil, -1 onbekend (grijs).
    // Geen antwoord: mag geen lopend commando storen.
    int mic = -1, spk = -1;
    if (balkAan && sscanf(regel + 4, "%d:%d", &mic, &spk) >= 2) {
      int8_t m = mic > 0 ? 1 : (mic == 0 ? 0 : -1), sp = spk > 0 ? 1 : (spk == 0 ? 0 : -1);
      if (m != activiteit[0]) { activiteit[0] = m; tekenMic(); }
      if (sp != activiteit[1]) { activiteit[1] = sp; tekenSpk(); }
    }
    return;
  }
  if (!strncmp(regel, "VOL:", 4)) {
    // VOL:<procent>:<0|1 gedempt>  (procent -1 = onbekend); geen antwoord
    int pct = -1, stil = 0;
    if (balkAan && sscanf(regel + 4, "%d:%d", &pct, &stil) >= 1) {
      bool st = stil != 0;
      if (pct != volumePct || st != volumeStil) {
        bool streepWissel = st != volumeStil;
        volumePct = pct;
        volumeStil = st;
        if (modus == MODUS_SPOTIFY) {
          spVolume();
          if (streepWissel) spKnop(K_STIL);
        } else {
          tekenVolume();
          if (streepWissel) tekenSpk();
        }
      }
    }
    return;
  }
  if (!strncmp(regel, "TITEL:", 6)) {
    // TITEL:<titel>\t<artiest> (UTF-8); leeg = niets speelt. Geen antwoord.
    const char* t = regel + 6;
    const char* tab = strchr(t, '\t');
    char nieuw[sizeof(titel)];
    snprintf(nieuw, sizeof(nieuw), "%.*s", tab ? (int)(tab - t) : (int)strlen(t), t);
    bool ander = strcmp(nieuw, titel) != 0;
    snprintf(titel, sizeof(titel), "%s", nieuw);
    snprintf(artiest, sizeof(artiest), "%s", tab ? tab + 1 : "");
    if (modus == MODUS_SPOTIFY) {
      // Nieuw nummer: noot-vlak tot de nieuwe hoes binnen is. Dat zit in
      // hetzelfde beeld als de nieuwe titel en kleur (één keer tekenen).
      if (ander) { grootAan = false; planHertekenen(); }
      else spTekst();
    } else if (balkAan && modus == MODUS_NORMAAL) {
      if (!titel[0] && !hoesAan) lcd.fillRect(hoesX(), hoesY(), hoesMaat, hoesMaat, ACHTERGROND_KLEUR);
      tekenTitel();
      tekenHoes();                        // noot-vlak zolang er (nog) geen hoes is
    }
    return;
  }
  if (!strncmp(regel, "KLEUR:", 6)) {
    // KLEUR:<r>:<g>:<b> — basiskleur van het verloop (uit de albumhoes). Geen antwoord.
    int r = 40, g = 40, b = 48;
    if (sscanf(regel + 6, "%d:%d:%d", &r, &g, &b) == 3) {
      bool anders = spR != r || spG != g || spB != b;
      spR = constrain(r, 0, 255); spG = constrain(g, 0, 255); spB = constrain(b, 0, 255);
      if (modus == MODUS_SPOTIFY && anders) planHertekenen();
    }
    return;
  }
  if (!strncmp(regel, "POS:", 4)) {
    // POS:<positie ms>:<duur ms>:<speelt 0/1>[:<live 0/1>] — de streamdeck loopt zelf
    // door. Live (radio): geen tijdlijn maar "LIVE". Geen antwoord.
    unsigned p = 0, d = 0;
    int sp = 0, live = 0;
    if (sscanf(regel + 4, "%u:%u:%d:%d", &p, &d, &sp, &live) >= 3) {
      bool wasSpeelt = speelt;
      posMs = p; duurMs = live ? 0 : d; speelt = sp != 0; spLive = live != 0; posGezetOp = millis();
      if (modus == MODUS_SPOTIFY && !slepen && !spHertekenen) {   // anders komt het zo mee
        spTijdlijn(huidigePos());
        if (wasSpeelt != speelt) spKnop(K_PP);
      }
    }
    return;
  }
  if (!strcmp(regel, "MODUS:1") || !strcmp(regel, "MODUS:0")) {
    // Spotify-modus openen/sluiten vanuit de app (zelfde als het vak / de terugknop).
    if (regel[6] == '1') {
      if (!balkAan) { cdc.println("ERR:GEEN_STROOK"); return; }
      cdc.println("OK MODUS");
      if (modus != MODUS_SPOTIFY) spotifyAan();
    } else {
      cdc.println("OK MODUS");
      spotifyUit(true);
    }
    return;
  }
  if (!strncmp(regel, "GROOT:", 6)) {
    // GROOT:<bytes> = grote hoes (SP_GROOT² BGR, blokken als IMG), alleen in de Spotify-modus
    uint32_t totaal = 0;
    if (sscanf(regel + 6, "%u", &totaal) == 1 && totaal == 0) {
      // Dit nummer heeft geen hoes: noot-vlak tonen.
      grootAan = false;
      if (modus == MODUS_SPOTIFY && !spHertekenen) spHoes();
      cdc.println("OK GROOT:0");
      return;
    }
    if (modus != MODUS_SPOTIFY || !grootBuf || totaal != (uint32_t)SP_GROOT * SP_GROOT * 3) {
      cdc.println("ERR:HOES");
      return;
    }
    beeld.actief = true;
    beeld.naarRam = 2;
    beeld.tegel = -1;
    beeld.totaal = totaal;
    beeld.ontvangen = 0;
    beeld.laatsteByteMs = millis();
    kadensLen = 0;
    cdc.println("OK GROOT");
    return;
  }
  if (!strncmp(regel, "BALK:", 5)) {
    // BALK:0 | BALK:1 | BALK:1:<m><s>  m = 'M' (microfoon tonen) of '-', s = 'S' of '-'
    // (oudere apps sturen per rij een soort; elke 'M' of 'S' telt dan gewoon mee)
    bool aan = regel[5] == '1';
    if (aan && balkRuimte() < BALK_MIN_RUIMTE) {
      cdc.println("ERR:GEEN_RUIMTE");
      return;
    }
    bool mic = true, spk = true;
    if (aan && regel[6] == ':' && regel[7] && regel[8]) {
      mic = regel[7] == 'M' || regel[8] == 'M';
      spk = regel[7] == 'S' || regel[8] == 'S';
    }
    bool anders = aan != balkAan || (aan && (mic != toonMic || spk != toonSpk));
    // Strook (opnieuw) ingesteld of uit: eerst terug naar de normale modus,
    // zodat app en streamdeck weer gelijk lopen.
    if (modus == MODUS_SPOTIFY) spotifyUit(false);
    if (anders) {
      balkAan = aan;
      toonMic = mic;
      toonSpk = spk;
      activiteit[0] = activiteit[1] = -1;
      volumePct = -1;
      volumeStil = false;
      if (!aan) { hoesAan = false; titel[0] = artiest[0] = 0; vergeetRolRegel(rolTitel); vergeetRolRegel(rolArtiest); }
      hoesMaat = balkHoesMaat();
      markeerTegel = -1;
      tekenAlleTegels();       // tegels schuiven omhoog (aan) of terug naar het midden (uit)
    }
    hoesMaat = balkHoesMaat();
    char ant[24];
    if (aan) snprintf(ant, sizeof(ant), "OK BALK:1:%d", hoesMaat);
    else snprintf(ant, sizeof(ant), "OK BALK:0");
    cdc.println(ant);
    return;
  }
  if (!strncmp(regel, "HOES:", 5)) {
    // HOES:0 = weg; HOES:<bytes> = hoesMaat x hoesMaat BGR, zelfde blokprotocol als IMG
    uint32_t totaal = 0;
    if (sscanf(regel + 5, "%u", &totaal) != 1) { cdc.println("ERR:HOES"); return; }
    if (totaal == 0) {
      zetHoes(false);
      cdc.println("OK HOES:0");
      return;
    }
    if (!balkAan || hoesMaat <= 0 || totaal != (uint32_t)hoesMaat * hoesMaat * 3) {
      cdc.println("ERR:HOES");
      return;
    }
    if (!hoesBuf) hoesBuf = (uint8_t*)heap_caps_malloc(totaal, MALLOC_CAP_8BIT);
    if (!hoesBuf) { cdc.println("ERR:HOES"); return; }
    beeld.actief = true;
    beeld.naarRam = 1;
    beeld.tegel = -1;
    beeld.totaal = totaal;
    beeld.ontvangen = 0;
    beeld.laatsteByteMs = millis();
    kadensLen = 0;
    cdc.println("OK HOES");
    return;
  }
  if (!strncmp(regel, "STAAT:", 6)) {
    int idx = -1, waarde = 0;
    if (sscanf(regel + 6, "%d:%d", &idx, &waarde) != 2 || idx < 0 || idx >= AANTAL_TILES) {
      cdc.println("ERR:ONGELDIGE_STAAT");
      return;
    }
    uint8_t nieuw = waarde ? 1 : 0;
    if (tegelStaat[idx] != nieuw) {
      tegelStaat[idx] = nieuw;
      tekenTegel(idx);
    }
    char ant[20];
    snprintf(ant, sizeof(ant), "OK STAAT:%d", idx);
    cdc.println(ant);
    return;
  }
  if (!strcmp(regel, "PROFIELEN")) {
    // P:<nr>:<actief 0/1>:<naam>   (naam als laatste: mag alles bevatten)
    for (int p = 0; p < MAX_PROFIELEN; p++) {
      if (p != 0 && !profielen[p].id[0]) continue;
      char r[48];
      snprintf(r, sizeof(r), "P:%d:%d:%s", p, p == actiefProfiel ? 1 : 0,
               p == 0 ? "Standaard" : profielen[p].naam);
      cdc.println(r);
    }
    cdc.println("OK PROFIELEN");
    return;
  }
  if (!strncmp(regel, "PROFIEL:", 8) || !strncmp(regel, "PROFIELWEG:", 11)) {
    bool weg = regel[7] == 'W';
    int p = -1;
    if (sscanf(regel + (weg ? 11 : 8), "%d", &p) != 1 || p < 0 || p >= MAX_PROFIELEN ||
        (p != 0 && !profielen[p].id[0]) || (weg && p == 0)) {
      cdc.println("ERR:GEEN_PROFIEL");
      return;
    }
    char ant[24];
    if (weg) {
      if (actiefProfiel == p) wisselProfiel(0);
      wisProfielOpslag(p);
      profielen[p].id[0] = 0;
      profielen[p].naam[0] = 0;
      bewaarProfielInfo(p);
      snprintf(ant, sizeof(ant), "OK PROFIELWEG:%d", p);
    } else {
      if (p != actiefProfiel) wisselProfiel(p);
      snprintf(ant, sizeof(ant), "OK PROFIEL:%d", p);
    }
    cdc.println(ant);
    return;
  }
  if (!strncmp(regel, "TEST:", 5)) {
    // Alleen app-tegels: die sturen niets naar het toetsenbord, dus dit kan
    // geen toetsaanslagen op de pc veroorzaken.
    int idx = -1;
    if (sscanf(regel + 5, "%d", &idx) != 1 || idx < 0 || idx >= AANTAL_TILES ||
        tiles[idx].soort != ACT_APP) {
      cdc.println("ERR:GEEN_APPACTIE");
      return;
    }
    if (!stuurNaarApp(idx)) {
      cdc.println("ERR:GEEN_APP");
      return;
    }
    char ant[20];
    snprintf(ant, sizeof(ant), "OK TEST:%d", idx);
    cdc.println(ant);
    return;
  }
  if (!strcmp(regel, "LIST")) {
    for (int i = 0; i < AANTAL_TILES; i++) stuurTegel(i);
    cdc.println("OK LIST");
    return;
  }
  if (!strncmp(regel, "SET:", 4)) {
    // SET:<i>:<label>:<actie> — label en actie mogen leeg zijn, label mag geen
    // ':' bevatten (app ruimt dat op). Handmatig splitsen i.p.v. sscanf: die
    // weigerde een leeg label en liet `actie` ongeïnitialiseerd bij een te
    // lang label.
    char* p = regel + 4;
    char* eind = nullptr;
    long idx = strtol(p, &eind, 10);
    char* label = (eind != p && *eind == ':') ? eind + 1 : nullptr;
    char* scheiding = label ? strchr(label, ':') : nullptr;
    if (!scheiding || idx < 0 || idx >= AANTAL_TILES) {
      cdc.println("ERR:ONGELDIGE_SET");
      return;
    }
    *scheiding = 0;
    char* actie = scheiding + 1;
    if (strlen(label) >= sizeof(tiles[idx].label) || strlen(actie) >= sizeof(tiles[idx].actionText)) {
      cdc.println("ERR:TE_LANG");
      return;
    }
    Tile nieuw;
    if (!compileerActie(actie, nieuw)) {
      cdc.println("ERR:ONGELDIGE_ACTIE");   // niets opslaan: gebruiker krijgt een melding
      return;
    }
    snprintf(nieuw.label, sizeof(nieuw.label), "%s", label);
    snprintf(nieuw.actionText, sizeof(nieuw.actionText), "%s", actie);
    nieuw.kleur = tiles[idx].kleur;       // kleur gaat apart (TKLEUR)
    tiles[idx] = nieuw;
    tegelStaat[idx] = 0;      // nieuwe actie: de app stuurt de status opnieuw
    if (herhaalTegel == idx) herhaalTegel = -1;

    bewaarTile(idx);
    tekenTegel(idx);     // alleen deze tegel opnieuw tekenen
    char ack[24]; snprintf(ack, sizeof(ack), "OK SET:%d", (int)idx);
    cdc.println(ack);
    return;
  }
  if (!strcmp(regel, "CAL")) {
    cdc.println("OK CAL");   // app ziet bevestiging vóór kalibratiescherm
    delay(200);
    touch.kalibreerDwang();
    if (modus == MODUS_LADEN) vergeetLaden();   // kalibratiescherm overschreef alles
    tekenAlleTegels();
    return;
  }
  if (!strcmp(regel, "GEO")) {
    char ant[64];
    // OK GEO:<schermB>:<schermH>:<tegelB>:<tegelH>:<kolommen>:<rijen>:<afstand>
    snprintf(ant, sizeof(ant), "OK GEO:%d:%d:%d:%d:%d:%d:%d",
             lcd.width(), lcd.height(), tegelGrootte(), tegelGrootte(),
             TILE_KOLOMMEN, TILE_RIJEN, TEGEL_AFSTAND);
    cdc.println(ant);
    return;
  }
  if (!strncmp(regel, "IMG:", 4)) {
    // IMG:<i>:<totaalBytes> — start een kadens-gebaseerde upload
    int idx = -1;
    uint32_t totaal = 0;
    if (sscanf(regel + 4, "%d:%u", &idx, &totaal) != 2 ||
        idx < 0 || idx >= AANTAL_TILES || totaal == 0 || totaal > beeldBufGrootte) {
      cdc.println("ERR:BEELD");
      return;
    }
    if (!beeldenMogelijk) {
      cdc.println("ERR:GEEN_BEELDSGEHEUGEN");
      return;
    }

    char pad[24];
    beeldPad(actiefProfiel, idx, pad, sizeof(pad));
    LittleFS.remove(pad);   // bestaand overschrijven (faalt stil als er niets is)

    File f = LittleFS.open(pad, "w");
    if (!f) {
      cdc.println("ERR:BEELD");
      return;
    }
    beeld.actief    = true;
    beeld.naarRam   = 0;
    beeld.tegel     = idx;
    beeld.totaal    = totaal;
    beeld.ontvangen = 0;
    beeld.laatsteByteMs = millis();
    beeld.bestand   = f;
    kadensLen       = 0;
    cdc.println("OK IMG");
    return;
  }
  if (!strncmp(regel, "IMGD:", 5)) {
    int idx = -1;
    if (sscanf(regel + 5, "%d", &idx) != 1 || idx < 0 || idx >= AANTAL_TILES) {
      cdc.println("ERR:BEELD");
      return;
    }
    char pad[24];
    beeldPad(actiefProfiel, idx, pad, sizeof(pad));
    LittleFS.remove(pad);
    tekenAlleTegels();
    char melding[16];
    snprintf(melding, sizeof(melding), "OK IMGD:%d", idx);
    cdc.println(melding);
    return;
  }
  if (!strncmp(regel, "IMGQ:", 5)) {
    int idx = -1;
    if (sscanf(regel + 5, "%d", &idx) != 1 || idx < 0 || idx >= AANTAL_TILES) {
      cdc.println("ERR:BEELD");
      return;
    }
    char ant[16];
    snprintf(ant, sizeof(ant), "IMG:%d:%d", idx, (int)beeldBestaat(idx));
    cdc.println(ant);
    return;
  }
  if (!strncmp(regel, "TKLEUR:", 7)) {
    // TKLEUR:<i>:<rrggbb> of TKLEUR:<i>:-  -> eigen achtergrondkleur van tegel i
    // (zonder plaatje), of terug naar de standaardkleur.
    int idx = -1;
    char waarde[8] = "";
    if (sscanf(regel + 7, "%d:%7s", &idx, waarde) != 2 || idx < 0 || idx >= AANTAL_TILES) {
      cdc.println("ERR:ONGELDIGE_KLEUR");
      return;
    }
    uint32_t kleur = GEEN_KLEUR;
    if (strcmp(waarde, "-")) {
      char* eind = nullptr;
      kleur = strtoul(waarde, &eind, 16);
      if (strlen(waarde) != 6 || *eind) {
        cdc.println("ERR:ONGELDIGE_KLEUR");
        return;
      }
    }
    tiles[idx].kleur = kleur;
    bewaarTileKleur(idx);
    tekenTegel(idx);
    char ant[20];
    snprintf(ant, sizeof(ant), "OK TKLEUR:%d", idx);
    cdc.println(ant);
    return;
  }
  if (!strcmp(regel, "TKLEUREN")) {
    // TKLEUREN -> TKLEUREN:<rrggbb|->:...  (actief profiel, '-' = standaardkleur)
    String ant = "TKLEUREN";
    for (int i = 0; i < AANTAL_TILES; i++) {
      char stuk[10];
      if (tiles[i].kleur == GEEN_KLEUR) snprintf(stuk, sizeof(stuk), ":-");
      else snprintf(stuk, sizeof(stuk), ":%06lx", (unsigned long)tiles[i].kleur);
      ant += stuk;
    }
    cdc.println(ant);
    return;
  }
  if (!strcmp(regel, "IMGH")) {
    // IMGH -> IMGH:<crc0>:<crc1>:... (CRC-32 zoals zlib, hex; '-' = geen plaatje).
    // Zo ziet de app in één vraag welke plaatjes al kloppen met zijn eigen kopie.
    String ant = "IMGH";
    for (int i = 0; i < AANTAL_TILES; i++) {
      char stuk[12];
      if (leesBeeld(i)) {
        snprintf(stuk, sizeof(stuk), ":%08lx", (unsigned long)crc32(beeldBuf, beeldBufGrootte));
      } else {
        snprintf(stuk, sizeof(stuk), ":-");
      }
      ant += stuk;
    }
    cdc.println(ant);
    return;
  }
  if (!strncmp(regel, "IMGR:", 5)) {
    // IMGR:<i> -> IMGR:<i>:<bytes>, dan D:<base64>-regels, dan OK IMGR:<i>.
    // Plaatje teruglezen, zodat de app er een eigen kopie van kan bewaren.
    int idx = -1;
    if (sscanf(regel + 5, "%d", &idx) != 1 || idx < 0 || idx >= AANTAL_TILES) {
      cdc.println("ERR:BEELD");
      return;
    }
    char kop[24];
    if (!leesBeeld(idx)) {
      snprintf(kop, sizeof(kop), "IMGR:%d:0", idx);
      cdc.println(kop);
      return;
    }
    snprintf(kop, sizeof(kop), "IMGR:%d:%u", idx, (unsigned)beeldBufGrootte);
    cdc.println(kop);
    static const size_t STUK = 384;              // -> 512 tekens base64 per regel
    char lijn[2 + STUK / 3 * 4 + 1];
    for (size_t pos = 0; pos < beeldBufGrootte; pos += STUK) {
      size_t n = beeldBufGrootte - pos < STUK ? beeldBufGrootte - pos : STUK;
      lijn[0] = 'D'; lijn[1] = ':';
      base64(beeldBuf + pos, n, lijn + 2);
      cdc.println(lijn);
    }
    snprintf(kop, sizeof(kop), "OK IMGR:%d", idx);
    cdc.println(kop);
    return;
  }

  cdc.println("ERR:ONBEKEND");
}

// ---------------------------------------------------------------------------
void setup() {
  pinMode(PIN_LCD_BL, OUTPUT);
  digitalWrite(PIN_LCD_BL, LOW);          // donker tot het scherm klaar is

  Serial.begin(115200);                   // UART0 via CH340: alleen voor logboeken
  delay(150);
  Serial.println("BOOT: serial OK");

  USB.productName("StreamDeck");
  cdc.setRxBufferSize(4096);              // ruime commando-buffer vóór begin()
  cdc.onEvent(ARDUINO_USB_CDC_DISCONNECTED_EVENT, bijCdcEvent);
  USB.onEvent(bijUsbEvent);
  USB.begin();                           // TinyUSB start: HID + CDC composite (al geregistreerd)
  keyboard.begin();                        // HID-gereed voor reports
  mediaToetsen.begin();
  cdc.begin(115200);                       // CDC-kanaal gereed; write() blokkeert en flush't per regel
  Serial.println("BOOT: usb gestart");

  Serial.println("BOOT: display init...");
  lcd.init();
  Serial.println("BOOT: display klaar");
  lcd.setRotation(SCHERM_ROTATIE);
  modus = MODUS_LADEN;                     // laadanimatie tot alles geladen is
  tekenLaadscherm();
  digitalWrite(PIN_LCD_BL, HIGH);          // pas nu aan: nooit een wit of half scherm
  Serial.println("Display gestart");

  // LittleFS koppelen (label "spiffs" komt uit de standaard-partitietabel) en
  // DMA-buffer voor een tile-beeld alloceren. Beelden zijn uitgeschakeld als
  // dit mislukt; dan werkt het apparaat verder gewoon zoals vroeger.
  bool lfsOk = LittleFS.begin(true, "/littlefs", 8, "spiffs");
  if (lfsOk) {
    beeldBufGrootte = (size_t)tegelGrootte() * tegelGrootte() * 3;
    beeldBuf = (uint8_t*)heap_caps_malloc(beeldBufGrootte, MALLOC_CAP_DMA | MALLOC_CAP_8BIT);
    beeldenMogelijk = beeldBuf != nullptr;
  }
  Serial.printf("BOOT: littlefs %s, beelden %s (%u bytes)\n",
                lfsOk ? "OK" : "FOUT", beeldenMogelijk ? "OK" : "UITGESCHAKELD",
                (unsigned)beeldBufGrootte);

  pasBeeldenAan();          // na een rasterwijziging: oude plaatjes omschalen
  tekenLaadscherm();        // (pasBeeldenAan kan een melding getoond hebben)
  laadProfielTabel();
  laadTiles();             // na opstarten altijd Standaard, tot de app zich meldt
  tekenAlleTegels();
  // Tegels komen pas als de app klaar is (LICHT:1), of na het vangnet.
  laadUiterlijk = millis() + LAAD_VANGNET_MS;

  if (touch.laadOfKalibreer()) {           // kalibratie overschreef het laadscherm
    vergeetLaden();
    tekenAlleTegels();
  }

  logBoodschap("Streamdeck klaar");
}

// ---------------------------------------------------------------------------
void loop() {
  verwerkUsbWissel();   // KVM/USB gewisseld: terug naar Standaard
  verwerkCdc();   // serieel commando's en eventuele beeldkadens

  // Touch verwerken
  int x, y;
  TouchEvent ev = touch.checkTouch(x, y);
  if (modus == MODUS_LADEN) {
    if (ev == DRUK) stopLaden();           // niet wachten: meteen de tegels
    ev = GEEN;
  }
  if (modus == MODUS_SPOTIFY) {
    spotifyTouch(ev, x, y);
    // Na de terugknop staan de tegels er weer: dan geen tijdlijn meer tekenen.
    if (modus == MODUS_SPOTIFY) {
      if (spHertekenen && (int32_t)(millis() - spHertekenOm) >= 0) tekenSpotify();
      spotifyTik();
    }
  } else if (ev == DRUK && balkAan && inVak(x, y)) {
    spotifyAan();                         // tik op het "nu speelt"-vak
  } else if (ev == DRUK) {
    // Raak-test op het (gecentreerde) raster; een tik in de smalle ruimte
    // tussen tegels telt voor de tegel links/boven, dat vangt kleine
    // kalibratie-afwijkingen op.
    int stap = tegelGrootte() + TEGEL_AFSTAND;
    int rx = x - rasterX0(), ry = y - rasterY0();
    if (rx >= 0 && ry >= 0) {
      int col = rx / stap;
      int rij = ry / stap;
      if (col < TILE_KOLOMMEN && rij < TILE_RIJEN) {
        int i = rij * TILE_KOLOMMEN + col;
        bool afgeleverd = voerActieUit(i);   // eerst de actie: zo snel mogelijk naar de pc
        vingerOpTegel = true;
        markeerTot = millis() + MARKEER_MIN_MS;
        // Rand erop (en van een eventuele vorige tegel af); rood als de
        // actie nergens heen kon (geen app, of geen pc aan de USB).
        zetMarkering(i, afgeleverd ? TFT_WHITE : TFT_RED);
        if (afgeleverd && isVolumeTegel(tiles[i])) {
          herhaalTegel = i;
          herhaalVolgende = millis() + HERHAAL_START_MS;
        } else {
          herhaalTegel = -1;
        }
      }
    }
  } else if (ev == LOSLATEN) {
    vingerOpTegel = false;
    herhaalTegel = -1;
  }

  // Volume: blijven herhalen zolang de vinger op de tegel staat.
  if (herhaalTegel >= 0 && vingerOpTegel && (int32_t)(millis() - herhaalVolgende) >= 0) {
    voerActieUit(herhaalTegel);
    herhaalVolgende = millis() + HERHAAL_INTERVAL_MS;
  }

  // Vangnet naast de USB-events: poort dicht of USB weg.
  if (appVerbonden && !cdc) appVerbonden = false;
  laadTik();            // laadanimatie en het opbouwen erachter
  // Spotify-modus en strook horen bij de app op deze computer: weg als die er
  // niet (meer) is.
  if (modus == MODUS_SPOTIFY && !appVerbonden) spotifyUit(false);
  if (balkAan && !appVerbonden) {
    balkAan = false;
    hoesAan = false;
    titel[0] = artiest[0] = 0;
    vergeetRolRegel(rolTitel);
    vergeetRolRegel(rolArtiest);
    markeerTegel = -1;
    tekenAlleTegels();         // tegels terug naar het midden
  }

  if (hostOS != OS_ONBEKEND && !tud_mounted()) hostOS = OS_ONBEKEND;

  // Rand weg zodra de vinger los is én de minimale tijd voorbij is
  if (markeerTegel >= 0 && !vingerOpTegel && (int32_t)(millis() - markeerTot) >= 0) {
    zetMarkering(-1);
  }

  rolTekst();             // lange titel/artiest laten voorbijrollen
  controleerAllesLos();   // veiligheidsnet: "alles los" herhalen/afmaken

  // Tijdens een upload niet wachten: dan komt elk blok meteen binnen.
  if (!beeld.actief) delay(10);
}
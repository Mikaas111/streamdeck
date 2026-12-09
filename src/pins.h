#pragma once

// Alle GPIO-pinnen van het streamdeck op een plek. Zelfde bekabeling als paal:
// ILI9488 + XPT2046 delen SPI-bus, SDO en PEN niet aangesloten.

// ---- Display (ILI9488) + touch (XPT2046): delen een SPI-bus ----
constexpr int PIN_SCK      = 10;   // SCK + TCK
constexpr int PIN_MOSI     = 11;   // SDI + TDI
constexpr int PIN_MISO     = 18;   // TDO
constexpr int PIN_LCD_CS   = 14;   // CS
constexpr int PIN_LCD_DC   = 12;   // D/C
constexpr int PIN_LCD_RST  = 13;   // RST
constexpr int PIN_TOUCH_CS =  8;   // TCS
constexpr int PIN_LCD_BL   =  9;   // BL, hoog = aan

// ---- Touch-kalibratie ----
// LOW tijdens het opstarten (bijv. jumper of knop naar GND) = scherm opnieuw kalibreren.
// Interne pull-up: los laten = gewoon opstarten.
constexpr int PIN_KALIBREER = 17;

// Let op: GPIO 19 en 20 zijn de USB-D+/D- van de native USB-poort (HID-toetsenbord).
// Die niet gebruiken voor iets anders.

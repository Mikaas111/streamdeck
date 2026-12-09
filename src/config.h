#pragma once

#include <Arduino.h>

// ---- Scherm ----
// 0 = staand (320x480), zoals paal. Wij willen LIGGEND: 1 of 3 (ondersteboven?).
constexpr int SCHERM_ROTATIE = 1;

// ---- Tegelindeling ----
// Tegels zijn altijd vierkant en het raster staat gecentreerd op het scherm.
// De desktop-app leest kolommen/rijen uit via GEO, dus alleen hier aanpassen.
constexpr int TILE_KOLOMMEN = 4;
constexpr int TILE_RIJEN    = 2;
constexpr int AANTAL_TILES  = TILE_KOLOMMEN * TILE_RIJEN;

constexpr int MARGEME       = 6;    // minimale rand rondom het scherm
constexpr int TEGEL_AFSTAND = 6;    // ruimte tussen tegels

// Achtergrondkleur van het hele scherm
#define ACHTERGROND_KLEUR TFT_BLACK

// Kleur per tegel (cyclisch). RGB565, tekst is altijd wit.
static const uint16_t TEGEL_KLEuren[] = {
  0xF800,  // rood
  0x07E0,  // groen
  0x001F,  // blauw
  0xFD20,  // oranje
  0xB934,  // paars
  0x067D,  // cyaan/teal
  0xFFE0,  // geel
  0xF81F,  // magenta
  0x4208   // donkergrijs
};

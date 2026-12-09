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

// Standaardkleur per tegel (cyclisch), als RGB (0xRRGGBB). Rustige tinten
// die passen bij het donkere scherm; de app gebruikt dezelfde lijst. Per
// tegel kan de gebruiker een eigen kleur kiezen (TKLEUR).
static const uint32_t TEGEL_KLEuren[] = {
  0x3B6FD6,  // blauw
  0xC2493F,  // rood
  0x3A9A63,  // groen
  0xC98A2B,  // amber
  0x7D55C7,  // paars
  0x2F9AA0,  // petrol
  0xB0567A,  // roze
  0x5B6B84,  // leisteen
  0x4B5563   // grijs
};

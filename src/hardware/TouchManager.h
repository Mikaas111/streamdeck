#pragma once

#include <LovyanGFX.hpp>
#include <Preferences.h>

enum TouchEvent { GEEN, DRUK, LOSLATEN };

// Leest de touch uit en maakt er DRUK/LOSLATEN-gebeurtenissen van.
// De kalibratie wordt in het flashgeheugen bewaard (Preferences "touch").
class TouchManager {
private:
  // Zo lang geen aanraking = losgelaten (de XPT2046 flikkert soms kort)
  static constexpr uint32_t LOSLAAT_MS = 80;

  lgfx::LGFX_Device* _lcd;
  Preferences _prefs;
  bool _vingerOpScherm;
  uint32_t _laatstAangeraakt;
  int _laatsteX, _laatsteY;   // laatste punt waar het scherm aangeraakt werd

  // Witte Kalibratie-scherm + tik op de hoeken, waarna de calibratiewaarden
  // worden bewaard. Wordt ook afgedwongen door kalibreerDwang().
  void kalibreerScherm();

public:
  explicit TouchManager(lgfx::LGFX_Device* lcd);

  // Laadt de kalibratie, of kalibreert als die er nog niet is of als PIN_KALIBREER
  // (pins.h) tijdens het opstarten LOW is. true = er is gekalibreerd (scherm overschreven).
  bool laadOfKalibreer();

  // Dwingt kalibratie af, ook al is er al een calibratie bewaard (serial-opdracht CAL).
  void kalibreerDwang();

  // DRUK: vinger zojuist op het scherm (x/y = aanraakpunt)
  // LOSLATEN: vinger weg (x/y = laatste aanraakpunt)
  TouchEvent checkTouch(int& x, int& y);

  // Staat er nu een vinger op het scherm? x/y = waar (bij vegen: de huidige
  // plek). Werkt met de waarden van de laatste checkTouch().
  bool vingerOp(int& x, int& y) const {
    x = _laatsteX;
    y = _laatsteY;
    return _vingerOpScherm;
  }
};

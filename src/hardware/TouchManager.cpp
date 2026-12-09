#include "TouchManager.h"
#include "pins.h"

TouchManager::TouchManager(lgfx::LGFX_Device* lcd)
  : _lcd(lcd), _vingerOpScherm(false), _laatstAangeraakt(0), _laatsteX(0), _laatsteY(0) {}

void TouchManager::kalibreerScherm() {
  uint16_t cal[8];
  int x, y;

  _lcd->fillScreen(TFT_WHITE);
  digitalWrite(PIN_LCD_BL, HIGH);   // backlight aan: anders zie je de hoekjes niet
  _lcd->setTextColor(TFT_BLACK, TFT_WHITE);
  _lcd->setTextSize(2);
  _lcd->setTextDatum(textdatum_t::middle_center);
  _lcd->drawString("Tik op de hoekjes", _lcd->width() / 2, _lcd->height() / 2);

  while (_lcd->getTouch(&x, &y)) delay(10);
  delay(300);

  _lcd->calibrateTouch(cal, TFT_BLACK, TFT_WHITE, 20);

  _prefs.begin("touch", false);
  _prefs.putBytes("cal", cal, sizeof(cal));
  _prefs.end();
  _lcd->setTouchCalibrate(cal);

  while (_lcd->getTouch(&x, &y)) delay(10);
}

bool TouchManager::laadOfKalibreer() {
  uint16_t cal[8];

  pinMode(PIN_KALIBREER, INPUT_PULLUP);
  delay(5);   // pull-up even laten instellen
  bool pinLaag = digitalRead(PIN_KALIBREER) == LOW;

  _prefs.begin("touch", false);
  bool heeftKalibratie = _prefs.getBytesLength("cal") == sizeof(cal);
  if (!heeftKalibratie) {
    memset(cal, 0, sizeof(cal));   // onbekend: later overschrijven we het toch
  } else {
    _prefs.getBytes("cal", cal, sizeof(cal));
  }
  bool kalibreren = !heeftKalibratie || pinLaag;
  if (!kalibreren) _lcd->setTouchCalibrate(cal);
  _prefs.end();

  if (kalibreren) kalibreerScherm();
  return kalibreren;
}

void TouchManager::kalibreerDwang() {
  kalibreerScherm();
}

TouchEvent TouchManager::checkTouch(int& x, int& y) {
  int tx, ty;
  if (_lcd->getTouch(&tx, &ty)) {
    _laatstAangeraakt = millis();
    _laatsteX = tx;
    _laatsteY = ty;
    if (!_vingerOpScherm) {
      _vingerOpScherm = true;
      x = tx;
      y = ty;
      return DRUK;
    }
  } else if (_vingerOpScherm && millis() - _laatstAangeraakt > LOSLAAT_MS) {
    _vingerOpScherm = false;
    x = _laatsteX;
    y = _laatsteY;
    return LOSLATEN;
  }
  return GEEN;
}

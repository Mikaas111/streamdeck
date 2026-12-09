#pragma once

#define LGFX_USE_V1
#include <LovyanGFX.hpp>
#include "pins.h"

// ILI9488 3.5" (320x480) met XPT2046-touch op dezelfde SPI-bus.
// Identiek aan paal; de rotatie naar liggend wordt in main.cpp gezet.
class LGFX : public lgfx::LGFX_Device {
  lgfx::Panel_ILI9488 _panel;
  lgfx::Bus_SPI       _bus;
  lgfx::Touch_XPT2046 _touch;

public:
  LGFX() {
    { // SPI-bus
      auto cfg = _bus.config();
      cfg.spi_host    = SPI2_HOST;
      cfg.spi_mode    = 0;
      cfg.freq_write  = 70000000;   // beeldfouten? zet dan lager, bijv. 10000000
      cfg.freq_read   = 70000000;
      cfg.spi_3wire   = false;
      cfg.use_lock    = true;
      cfg.dma_channel = SPI_DMA_CH_AUTO;
      cfg.pin_sclk    = PIN_SCK;
      cfg.pin_mosi    = PIN_MOSI;
      cfg.pin_miso    = PIN_MISO;
      cfg.pin_dc      = PIN_LCD_DC;
      _bus.config(cfg);
      _panel.setBus(&_bus);
    }
    { // Display
      auto cfg = _panel.config();
      cfg.pin_cs       = PIN_LCD_CS;
      cfg.pin_rst      = PIN_LCD_RST;
      cfg.pin_busy     = -1;
      cfg.panel_width  = 320;
      cfg.panel_height = 480;
      cfg.readable     = false;   // SDO is niet aangesloten
      cfg.invert       = false;
      cfg.rgb_order    = false;   // rood en blauw omgewisseld? zet op true
      cfg.bus_shared   = true;    // touch zit op dezelfde SPI-bus
      _panel.config(cfg);
    }
    { // Touch (XPT2046)
      auto cfg = _touch.config();
      cfg.x_min      = 300;       // ruwe waarden, worden vervangen door kalibratie
      cfg.x_max      = 3900;
      cfg.y_min      = 400;
      cfg.y_max      = 3900;
      cfg.pin_int    = -1;        // PEN niet gebruikt
      cfg.bus_shared = true;
      cfg.spi_host   = SPI2_HOST;
      cfg.freq       = 1000000;
      cfg.pin_sclk   = PIN_SCK;
      cfg.pin_mosi   = PIN_MOSI;
      cfg.pin_miso   = PIN_MISO;
      cfg.pin_cs     = PIN_TOUCH_CS;
      _touch.config(cfg);
      _panel.setTouch(&_touch);
    }
    setPanel(&_panel);
  }
};

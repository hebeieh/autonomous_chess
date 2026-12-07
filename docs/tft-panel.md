# ST7789V touchscreen panel

The 240×320 panel connects to the existing Flask chess game. It shows whose turn it is, recent moves, and prompts for illegal moves, captures, and promotion. It lets you choose one of three difficulties, start and end a game, and confirm moves played by hand on the physical board. The browser and the panel share one game.

## Raspberry Pi Zero 2 W wiring

This wiring covers the red **TZT 2.4-inch SPI TFT V1.3 with the 14-pin touch header**. The LCD uses ST7789V. The touch implementation expects an XPT2046-compatible resistive controller on the separately labeled touch pins. [TZT module listing](https://www.tztstore.com/goods/show-6404.html) · [14-pin connector reference](https://manuals.plus/ae/1005008554855905#4_interface_definition).

Connect **12 of the module's 14 header pins**. The drawing below uses **10 Raspberry Pi header contacts** because the two devices share clock and data and the backlight has its own power connection. That uses **7 GPIO lines**. A shared 3.3 V distribution point for module power and backlight reduces this to 9 Pi contacts. Use a splitter or breadboard to connect the two clock wires and the two MOSI wires.

| Module label | BCM | Physical pin | Connection |
|---|---|---|---|
| `SCK` / `SCL` and `T_CLK` | GPIO 11 | 23 | Shared SPI0 clock |
| `SDI` / `SDA` / `MOSI` and `T_DIN` | GPIO 10 | 19 | Shared SPI0 MOSI |
| `T_DO` / `T_MISO` | GPIO 9 | 21 | Touch SPI0 MISO |
| LCD `CS` | GPIO 8 | 24 | SPI0 CE0, `/dev/spidev0.0` |
| `T_CS` | GPIO 7 | 26 | SPI0 CE1, `/dev/spidev0.1` |
| `DC` / `A0` | GPIO 12 | 32 | LCD data/command |
| `RST` / `RES` | GPIO 13 | 33 | LCD reset |
| `VCC` | — | 17 | 3.3 V module supply |
| `LED` | — | 1 | 3.3 V backlight supply. Follow the module's current-limiting specification. |
| `GND` | — | 20 | Common ground |

These GPIOs are available in the project's motor, electromagnet, limit-switch and reed-matrix configuration. Use 3.3 V logic on all signal lines and use a supply pin for the backlight. The `T_IRQ` stays disconnected because the software polls for touch. Leave LCD `SDO(MISO)` and the four SD-card pads disconnected. [Raspberry Pi SPI0 pin table](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#pin-gpio-mappings).

## Install and run

1. Enable **Interfaces → SPI** using `sudo raspi-config`. After enabling SPI, both `/dev/spidev0.0` and `/dev/spidev0.1` should be available. Follow the repository's pigpiod setup first.
2. Install the optional dependencies in the same Python environment as the chess project. The display font comes from the Raspberry Pi OS package `fonts-dejavu-core`.

   ```bash
   sudo apt install fonts-dejavu-core
   python3 -m pip install -r requirements-tft.txt
   ```

3. Verify the display and then calibrate the touchscreen. The display test shows red, green, blue and white bands. Press Ctrl+C to exit it. Tap and release each crosshair during calibration.

   ```bash
   python3 tft_panel.py --display-test
   python3 tft_panel.py --calibrate
   ```

   If the panel needs the opposite inversion setting or swaps red and blue, try `--no-invert` or `--bgr` and keep the working flags when launching the panel.

4. Run the Flask app in one terminal and the touchscreen panel in another.

   ```bash
   python3 web_dashboard.py
   ```

   ```bash
   python3 tft_panel.py
   ```

   Use `--server http://127.0.0.1:PORT` for a different Flask port. Use `--view-only` to display game status without connecting touch. On a PC, `python3 tft_panel.py --preview /tmp/game-panel.png` renders a sample without GPIO or SPI. If you run the web app in its browser-only simulation mode, enter chess moves in the browser.

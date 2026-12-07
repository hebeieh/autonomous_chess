# ST7789V chess status display

The 240×320 display opens with a QR code for the web dashboard. Scan it with a phone on the same network, open **Игра с ботом**, choose a difficulty, and start a game. During play, the display shows whose turn it is, recent moves, illegal-move messages, prompts for captures and promotions, and the result. It reads the same game status as the browser. Start, confirm, and end games in the browser.

## Raspberry Pi Zero 2 W wiring

For the red **TZT 2.4-inch SPI TFT V1.3**, use the LCD portion of the 14-pin header. The display uses five GPIO lines and eight Pi header contacts when `VCC` and `LED` have separate 3.3 V connections.

| Module label | BCM | Physical pin | Connection |
|---|---|---|---|
| LCD `SCK` / `SCL` | GPIO 11 | 23 | SPI0 clock |
| LCD `SDI` / `SDA` / `MOSI` | GPIO 10 | 19 | SPI0 MOSI |
| LCD `CS` | GPIO 8 | 24 | SPI0 CE0, `/dev/spidev0.0` |
| `DC` / `A0` | GPIO 12 | 32 | LCD data/command |
| `RST` / `RES` | GPIO 13 | 33 | LCD reset |
| `VCC` | — | 17 | 3.3 V module supply |
| `LED` | — | 1 | 3.3 V backlight supply. Follow the module's current-limiting specification. |
| `GND` | — | 20 | Common ground |

Use 3.3 V logic. Leave `T_CLK`, `T_CS`, `T_DIN`, `T_DO`, `T_IRQ`, LCD `SDO`, and the SD-card pads disconnected. [TZT module listing](https://www.tztstore.com/goods/show-6404.html) · [Raspberry Pi SPI0 pin table](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#pin-gpio-mappings).

## Install and run

1. Enable **Interfaces → SPI** in `sudo raspi-config` and check that `/dev/spidev0.0` is available. Start `pigpiod` using the repository's Raspberry Pi setup instructions.
2. If using the Raspberry Pi's system Python, install the display dependencies through APT.

   ```bash
   sudo apt install python3-pil python3-spidev python3-qrcode fonts-dejavu-core
   ```

   If the project already runs inside a virtual environment, install the Python dependencies there with `python -m pip install -r requirements-tft.txt`. Install `fonts-dejavu-core` through APT in either case.
3. Run `python3 tft_panel.py --display-test` to check the four color bands. Press Ctrl+C to exit. If the color bands are inverted or red and blue are swapped, try `--no-invert` or `--bgr` respectively and keep the working flags.
4. Run `python3 web_dashboard.py` and `python3 tft_panel.py` in separate terminals. The QR code defaults to `http://<pi-ip>:5000`. If the Pi has multiple network interfaces, use `--dashboard-url http://<pi-ip>:5000` to set the address your phone can reach. If Flask uses a different port, pass `--server http://127.0.0.1:<port>` to the panel.

On a PC, render the startup screen without GPIO using `python3 tft_panel.py --preview /tmp/game-panel.png --dashboard-url http://192.168.1.50:5000`.

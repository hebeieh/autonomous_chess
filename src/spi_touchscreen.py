"""ST7789V display and optional XPT2046 touch on Raspberry Pi SPI0."""

import json
import math
import struct
import time
from contextlib import ExitStack
from dataclasses import dataclass
from statistics import median

from PIL import Image

WIDTH, HEIGHT = 240, 320
DISPLAY_CS, TOUCH_CS = 0, 1
DC_GPIO, RESET_GPIO = 12, 13
CALIBRATION_POINTS = ((24, 30), (215, 30), (24, 288))


@dataclass(frozen=True)
class TouchCalibration:
    # Rows of the affine transform from the raw ADC axes to screen coordinates.
    x: tuple
    y: tuple

    def pixel(self, raw):
        u, v = raw
        x = round(self.x[0] * u + self.x[1] * v + self.x[2])
        y = round(self.y[0] * u + self.y[1] * v + self.y[2])
        return max(0, min(WIDTH - 1, x)), max(0, min(HEIGHT - 1, y))

    @classmethod
    def from_points(cls, samples):
        (u0, v0), (u1, v1), (u2, v2) = samples
        du1, dv1, du2, dv2 = u1 - u0, v1 - v0, u2 - u0, v2 - v0
        determinant = du1 * dv2 - du2 * dv1
        if abs(determinant) < 100_000:
            raise ValueError("Calibration taps are too close or in a line. Tap the three crosshairs.")

        axes = []
        for axis in range(2):
            start, second, third = (point[axis] for point in CALIBRATION_POINTS)
            ds1, ds2 = second - start, third - start
            a = (ds1 * dv2 - ds2 * dv1) / determinant
            b = (ds2 * du1 - ds1 * du2) / determinant
            axes.append((a, b, start - a * u0 - b * v0))
        return cls(*axes)

    @classmethod
    def load(cls, path):
        data = json.loads(path.read_text())
        axes = (tuple(data["x"]), tuple(data["y"]))
        if any(len(axis) != 3 or not all(math.isfinite(value) for value in axis) for axis in axes):
            raise ValueError("Invalid touchscreen calibration file.")
        return cls(*axes)

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"x": self.x, "y": self.y}, indent=2) + "\n")


class ST7789Display:
    def __init__(self, spi, gpio, *, invert=True, bgr=False):
        self.spi = spi
        self.gpio = gpio
        gpio.write(DC_GPIO, 0)
        gpio.write(RESET_GPIO, 0)
        time.sleep(0.02)
        gpio.write(RESET_GPIO, 1)
        time.sleep(0.12)
        self.command(0x11)  # Sleep out
        time.sleep(0.12)
        self.command(0x3A, b"\x55")  # RGB565
        self.command(0x36, bytes((0x08 if bgr else 0x00,)))  # Portrait, optional BGR
        self.command(0x21 if invert else 0x20)
        self.command(0x13)  # Normal display mode
        self.command(0x29)  # Display on

    def command(self, command, data=b""):
        self.gpio.write(DC_GPIO, 0)
        self.spi.writebytes([command])
        if data:
            self.gpio.write(DC_GPIO, 1)
            self.spi.writebytes2(data)

    def show(self, image):
        if image.size != (WIDTH, HEIGHT) or image.mode != "RGB":
            raise ValueError("Display expects a 240×320 RGB image.")
        self.command(0x2A, struct.pack(">HH", 0, WIDTH - 1))
        self.command(0x2B, struct.pack(">HH", 0, HEIGHT - 1))
        self.command(0x2C, rgb565(image))


def rgb565(image):
    """Encode RGB as big-endian 16-bit pixels for the display."""
    rgb = image.tobytes()
    result = bytearray(2 * image.width * image.height)
    for index, (red, green, blue) in enumerate(zip(rgb[::3], rgb[1::3], rgb[2::3])):
        result[2 * index] = (red & 0xF8) | (green >> 5)
        result[2 * index + 1] = ((green & 0x1C) << 3) | (blue >> 3)
    return result


class XPT2046Touch:
    def __init__(self, spi, *, pressure_threshold=300):
        self.spi = spi
        self.pressure_threshold = pressure_threshold
        self.samples = []
        self.released = 0

    def _channel(self, command):
        _, high, low = self.spi.xfer2([command, 0, 0])
        return ((high << 8) | low) >> 3 & 0xFFF

    def tap(self):
        """Return one median raw position after a press and release."""
        pressure = self._channel(0xB0) + 4095 - self._channel(0xC0)
        if pressure >= self.pressure_threshold:
            raw = self._channel(0xD0), self._channel(0x90)
            if all(0 < axis < 4095 for axis in raw):
                self.samples.append(raw)
                del self.samples[:-9]
                self.released = 0
                return None

        if not self.samples:
            return None
        self.released += 1
        if self.released < 2:
            return None
        samples, self.samples = self.samples, []
        if len(samples) >= 2:
            return tuple(round(median(axis)) for axis in zip(*samples))
        return None


def open_touchscreen(stack: ExitStack, *, touch=False, invert=True, bgr=False):
    """Open hardware only when the standalone panel is requested."""
    import pigpio
    import spidev

    gpio = pigpio.pi()
    if not gpio.connected:
        raise ConnectionError("Cannot connect to pigpiod. Start it before launching the panel.")
    stack.callback(gpio.stop)
    display_spi = spidev.SpiDev()
    stack.callback(display_spi.close)
    display_spi.open(0, DISPLAY_CS)
    display_spi.mode = 0
    display_spi.max_speed_hz = 16_000_000
    for pin in (DC_GPIO, RESET_GPIO):
        gpio.set_mode(pin, pigpio.OUTPUT)
    panel = ST7789Display(display_spi, gpio, invert=invert, bgr=bgr)
    if not touch:
        return panel, None
    touch_spi = spidev.SpiDev()
    stack.callback(touch_spi.close)
    touch_spi.open(0, TOUCH_CS)
    touch_spi.mode = 0
    touch_spi.max_speed_hz = 1_000_000
    return panel, XPT2046Touch(touch_spi)


def color_test():
    image = Image.new("RGB", (WIDTH, HEIGHT))
    for index, color in enumerate(("red", "green", "blue", "white")):
        image.paste(color, (0, index * 80, WIDTH, (index + 1) * 80))
    return image

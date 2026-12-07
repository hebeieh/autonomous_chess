from types import SimpleNamespace

import pytest

pytest.importorskip("PIL")
from PIL import Image

from src.spi_touchscreen import (
    CALIBRATION_POINTS, DC_GPIO, HEIGHT, WIDTH, ST7789Display,
    TouchCalibration, XPT2046Touch, rgb565,
)
from tft_panel import GamePanel


def test_display_commands_write_a_full_big_endian_rgb565_frame(monkeypatch):
    frame = Image.new("RGB", (WIDTH, HEIGHT), "white")
    for index, color in enumerate(("red", "lime", "blue")):
        frame.putpixel((index, 0), Image.new("RGB", (1, 1), color).getpixel((0, 0)))
    expected = bytes.fromhex("f80007e0001fffff")
    assert rgb565(frame)[:8] == expected

    monkeypatch.setattr("src.spi_touchscreen.time.sleep", lambda delay: None)
    signals = {}
    writes = []
    gpio = SimpleNamespace(write=lambda pin, value: signals.update({pin: value}))
    spi = SimpleNamespace(
        writebytes=lambda data: writes.append((signals[DC_GPIO], bytes(data))),
        writebytes2=lambda data: writes.append((signals[DC_GPIO], bytes(data))),
    )
    display = ST7789Display(spi, gpio)
    display.show(frame)

    assert writes[-6:-1] == [
        (0, b"\x2a"), (1, b"\x00\x00\x00\xef"),
        (0, b"\x2b"), (1, b"\x00\x00\x01\x3f"),
        (0, b"\x2c"),
    ]
    dc, data = writes[-1]
    assert dc == 1 and len(data) == WIDTH * HEIGHT * 2
    assert data.startswith(expected)


def test_calibration_maps_reversed_and_swapped_raw_axes(tmp_path):
    samples = [(3600 - 9 * y, 600 + 8 * x) for x, y in CALIBRATION_POINTS]
    calibration = TouchCalibration.from_points(samples)
    assert [calibration.pixel(raw) for raw in samples] == list(CALIBRATION_POINTS)
    assert calibration.pixel((3600 - 9 * 157, 600 + 8 * 121)) == (121, 157)
    assert calibration.pixel((3700, 3500)) == (239, 0)
    path = tmp_path / "touch.json"
    calibration.save(path)
    assert TouchCalibration.load(path) == calibration
    with pytest.raises(ValueError):
        TouchCalibration.from_points([(200, 200), (300, 300), (400, 400)])


def test_pressure_polling_emits_one_touch_on_release():
    readings = [
        (600, 3600, 1200, 3100),
        (620, 3580, 1204, 3098),
        (0, 4095, 0, 0),
        (0, 4095, 0, 0),
        (0, 4095, 0, 0),
    ]
    samples = iter(readings)
    values = {}

    def xfer(data):
        command = data[0]
        if command == 0xB0:
            values.update(zip((0xB0, 0xC0, 0xD0, 0x90), next(samples)))
        raw = values[command] << 3
        return [0, raw >> 8, raw & 0xFF]

    touch = XPT2046Touch(SimpleNamespace(xfer2=xfer))
    assert [touch.tap() for _ in readings] == [None, None, None, (1202, 3099), None]


def test_panel_chooses_difficulty_and_confirms_physical_prompts():
    calls = []
    replies = iter([
        {"phase": "player_promotion", "revision": 6},
        {"phase": "bot_capture", "revision": 7},
        {"phase": "player", "revision": 8, "message": "Недопустимый ход."},
        {"phase": "idle"},
    ])

    def request(action, data):
        calls.append((action, data))
        return next(replies)

    panel = GamePanel(SimpleNamespace(request=request))
    panel.update({"phase": "idle"})
    panel.tap((100, 218))
    assert panel.view["phase"] == "player_promotion"
    panel.tap((36, 290))
    assert len(calls) == 1
    panel.tap((145, 227))  # Knight
    panel.tap((36, 290))
    panel.tap((36, 290))
    assert panel.view["message"] == "Недопустимый ход."
    assert panel.draw().size == (240, 320)
    panel.tap((180, 290))
    assert calls == [
        ("/start", {"difficulty": "medium"}),
        ("/advance", {"revision": 6, "phase": "player_promotion", "promotion": "n"}),
        ("/advance", {"revision": 7, "phase": "bot_capture"}),
        ("/end", {}),
    ]
    viewer = GamePanel(None, interactive=False)
    viewer.update({"phase": "player"})
    assert not viewer.controls()

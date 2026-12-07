from types import SimpleNamespace

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw

from src.spi_touchscreen import (
    CALIBRATION_POINTS, DC_GPIO, HEIGHT, WIDTH, ST7789Display,
    TouchCalibration, XPT2046Touch, rgb565,
)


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


def test_panel_shows_qr_then_server_messages_and_returns_to_qr(monkeypatch):
    pytest.importorskip("qrcode")
    from tft_panel import GamePanel, dashboard_qr

    url = "http://10.157.119.101:5000"
    replies = iter([
        {"phase": "idle"},
        {"phase": "player", "message": "Ваш ход. Сделайте ход на доске."},
        {"phase": "player", "message": "Недопустимый ход."},
        {"phase": "bot_capture", "message": "Уберите свою фигуру с клетки d5 и подтвердите."},
        {"phase": "idle"},
    ])
    panel = GamePanel(SimpleNamespace(status=lambda: next(replies)), url)
    qr = dashboard_qr(url)
    left, top = (WIDTH - qr.width) // 2, 65 + (200 - qr.height) // 2
    region = (left, top, left + qr.width, top + qr.height)

    labels = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, position, text, **kwargs):
        labels.append(text)
        draw_text(draw, position, text, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    assert panel.draw().crop(region).tobytes() == qr.tobytes()
    panel.poll()
    idle = panel.draw()
    assert "Начните партию в браузере" in labels
    assert idle.crop(region).tobytes() == qr.tobytes()

    for expected in ("Ваш ход", "Недопустимый ход.", "Взятие бота"):
        labels.clear()
        panel.poll()
        active = panel.draw()
        assert expected in labels
        assert active.crop(region).tobytes() != qr.tobytes()

    panel.poll()
    assert panel.draw().tobytes() == idle.tobytes()


def test_dashboard_url_uses_local_network_address_and_server_port(monkeypatch):
    pytest.importorskip("qrcode")
    from unittest.mock import MagicMock

    from tft_panel import resolve_dashboard_url

    route = MagicMock()
    route.__enter__.return_value.getsockname.return_value = ("192.168.1.23", 1234)
    monkeypatch.setattr("tft_panel.socket.socket", lambda *args: route)
    assert resolve_dashboard_url("http://127.0.0.1:5000") == "http://192.168.1.23:5000"
    assert resolve_dashboard_url("http://127.0.0.1:5001") == "http://192.168.1.23:5001"
    assert resolve_dashboard_url("http://chess.local:5000/") == "http://chess.local:5000"

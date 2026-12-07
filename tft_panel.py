#!/usr/bin/env python3
"""Standalone chess controls for a 240×320 SPI touchscreen."""

import argparse
import json
import sys
import time
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont

from src.spi_touchscreen import (
    CALIBRATION_POINTS, HEIGHT, WIDTH, TouchCalibration, color_test, open_touchscreen,
)

BACKGROUND = "#161b17"
CARD = "#202722"
BORDER = "#39443a"
TEXT = "#f3f2e8"
MUTED = "#b6c1b6"
GOLD = "#e2be7c"
ERROR = "#ffbca7"
TURN_LABELS = {
    "idle": "Новая партия",
    "setup": "Расстановка",
    "busy": "Выполняется",
    "player": "Ваш ход",
    "player_capture": "Ваше взятие",
    "player_promotion": "Превращение пешки",
    "bot_capture": "Взятие бота",
    "bot_ready": "Ход бота",
    "bot_verify": "Проверьте доску",
    "bot_promotion": "Превращение бота",
    "over": "Партия окончена",
    "fault": "Партия остановлена",
}
LEVELS = {"easy": "Лёгкий", "medium": "Средний", "hard": "Сложный"}
PROMOTIONS = {"q": "Ферзь", "r": "Ладья", "b": "Слон", "n": "Конь"}
DEFAULT_CALIBRATION = Path.home() / ".config" / "autonomous-chess" / "touch.json"


@lru_cache
def font(size, bold=False):
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)


def wrap(draw, text, text_font, width, max_lines):
    lines = []
    line = ""
    for word in text.split():
        candidate = f"{line} {word}".strip()
        if line and draw.textlength(candidate, font=text_font) > width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while draw.textlength(lines[-1] + "…", font=text_font) > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines


class GameClient:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def request(self, action="", data=None):
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        request = Request(f"{self.url}/api/game{action}", data=body, headers=headers)
        with urlopen(request, timeout=1.5) as response:
            return json.load(response)


class GamePanel:
    def __init__(self, client, *, interactive=True):
        self.client = client
        self.interactive = interactive
        self.view = {"phase": "idle"}
        self.online = False
        self.error = ""
        self.promotion = None

    def update(self, view):
        if view.get("phase") != self.view.get("phase") or view.get("revision") != self.view.get("revision"):
            self.promotion = None
        self.view = view
        self.online = True

    def poll(self):
        try:
            self.update(self.client.request())
        except (OSError, ValueError):
            self.online = False

    def controls(self):
        if not self.online or not self.interactive:
            return []
        phase = self.view["phase"]
        if phase == "idle":
            return [((12, 164 + index * 45, 227, 203 + index * 45), label, "start", level, True)
                    for index, (level, label) in enumerate(LEVELS.items())]
        if phase == "busy":
            return []
        if phase == "player_promotion" and not self.view.get("simulation"):
            choices = [((12 + (index % 2) * 111, 180 + (index // 2) * 37,
                         116 + (index % 2) * 111, 213 + (index // 2) * 37),
                        label, "promotion", piece, piece == self.promotion)
                       for index, (piece, label) in enumerate(PROMOTIONS.items())]
        else:
            choices = []

        choices.append(((147, 268, 227, 308), "Выйти", "end", None, False))
        if phase not in ("over", "fault") and (
            not self.view.get("simulation") or phase != "player"
        ) and (phase != "player_promotion" or self.promotion is not None):
            choices.append(((12, 268, 139, 308), "Подтвердить", "advance", None, True))
        return choices

    def tap(self, position):
        x, y = position
        for (left, top, right, bottom), _, action, argument, _ in self.controls():
            if left <= x <= right and top <= y <= bottom:
                self.error = ""
                if action == "promotion":
                    self.promotion = argument
                    return
                if action == "start":
                    data = {"difficulty": argument}
                elif action == "advance":
                    data = {"revision": self.view["revision"], "phase": self.view["phase"]}
                    if self.view["phase"] == "player_promotion":
                        data["promotion"] = self.promotion
                else:
                    data = {}
                try:
                    self.update(self.client.request(f"/{action}", data))
                except HTTPError as exc:
                    with exc:
                        try:
                            self.error = json.load(exc).get("message", str(exc))
                        except ValueError:
                            self.error = str(exc)
                except (OSError, ValueError):
                    self.online = False
                return

    def draw(self):
        image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
        draw = ImageDraw.Draw(image)
        draw.text((12, 11), "Автономные шахматы", font=font(17, True), fill=TEXT)
        phase = self.view["phase"]
        level = LEVELS.get(self.view.get("difficulty"))
        subtitle = "Игра с ботом" if level is None else f"Бот  ·  {level}  ·  Вы белые"
        draw.text((12, 36), subtitle, font=font(12), fill=MUTED)

        draw.rounded_rectangle((12, 58, 227, 153 if phase == "idle" else 170), radius=9, fill=CARD, outline=BORDER)
        heading = TURN_LABELS.get(phase, phase) if self.online else "Нет связи с игрой"
        draw.text((23, 68), heading, font=font(15, True), fill=GOLD)
        if not self.online:
            message = "Запустите веб-приложение. Панель подключится автоматически."
        elif self.error:
            message = self.error
        elif phase == "idle":
            message = ("Расставьте фигуры и выберите уровень бота." if self.interactive else
                       "Ожидание партии в веб-приложении.")
        else:
            message = self.view.get("message", "")
            if message.startswith("Ваш ход."):
                message = ("Сделайте ход в браузере." if self.view.get("simulation") else
                           "Сделайте ход на доске и подтвердите. Для взятия сначала снимите фигуру и подтвердите снятие.")
        for index, line in enumerate(wrap(draw, message, font(12), 194, 5 if phase != "idle" else 4)):
            draw.text((23, 94 + index * 14), line, font=font(12), fill=ERROR if self.error else TEXT)

        history = self.view.get("history", [])
        if self.online and phase not in ("idle", "player_promotion"):
            draw.text((12, 187), "Последние ходы", font=font(12, True), fill=MUTED)
            entries = []
            for index in range(max(0, (len(history) - 1) // 2 - 1) * 2, len(history), 2):
                entries.append(f"{index // 2 + 1}.  " + "  ".join(history[index:index + 2]))
            for index, line in enumerate(entries or ["Пока ходов нет"]):
                draw.text((12, 207 + index * 20), line, font=font(14), fill=TEXT)
        for bounds, label, _, _, primary in self.controls():
            left, top, right, bottom = bounds
            draw.rounded_rectangle(bounds, radius=7, fill=GOLD if primary else CARD, outline=BORDER)
            draw.text(((left + right) / 2, (top + bottom) / 2), label, anchor="mm",
                      font=font(13, True), fill=BACKGROUND if primary else TEXT)
        return image


def calibrate(panel, touch, path):
    samples = []
    for index, (x, y) in enumerate(CALIBRATION_POINTS, start=1):
        image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
        draw = ImageDraw.Draw(image)
        draw.text((18, 139), f"Коснитесь метки {index}/3", font=font(16), fill=TEXT)
        draw.line((x - 12, y, x + 12, y), fill=GOLD, width=2)
        draw.line((x, y - 12, x, y + 12), fill=GOLD, width=2)
        panel.show(image)
        while True:
            position = touch.tap()
            if position is not None:
                samples.append(position)
                print(f"Tap {index}: {position}")
                break
            time.sleep(0.025)
    TouchCalibration.from_points(samples).save(path)
    print(f"Saved touch calibration to {path}")


def run(panel, touch, calibration, client):
    game = GamePanel(client, interactive=touch is not None)
    next_poll = 0.0
    frame_state = None
    while True:
        now = time.monotonic()
        if now >= next_poll:
            game.poll()
            next_poll = now + 0.4
        if touch is not None:
            raw = touch.tap()
            if raw is not None:
                game.tap(calibration.pixel(raw))
                next_poll = 0.0
        current = (game.view, game.online, game.error, game.promotion)
        if current != frame_state:
            panel.show(game.draw())
            frame_state = current
        time.sleep(0.025)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--display-test", action="store_true", help="Show red, green, blue and white bands")
    modes.add_argument("--calibrate", action="store_true", help="Calibrate three touch targets")
    modes.add_argument("--preview", type=Path, help="Save a sample panel image without opening hardware")
    modes.add_argument("--view-only", action="store_true", help="Show status without opening the touch controller")
    parser.add_argument("--server", default="http://127.0.0.1:5000", help="Flask server base URL")
    parser.add_argument("--calibration", type=Path, default=DEFAULT_CALIBRATION)
    parser.add_argument("--no-invert", action="store_true", help="Disable display inversion for panels that require it")
    parser.add_argument("--bgr", action="store_true", help="Swap the display's red and blue channels")
    args = parser.parse_args()
    try:
        if args.preview:
            game = GamePanel(None)
            game.update({"phase": "bot_capture", "difficulty": "medium",
                         "message": "Уберите свою фигуру с клетки d5 и подтвердите.",
                         "history": ["e4", "d5", "exd5"], "revision": 3})
            game.draw().save(args.preview)
            return 0
        touch_enabled = not (args.display_test or args.view_only)
        calibration = None
        if touch_enabled and not args.calibrate:
            if not args.calibration.is_file():
                raise ValueError("Run tft_panel.py --calibrate before enabling touch.")
            calibration = TouchCalibration.load(args.calibration)
        with ExitStack() as stack:
            panel, touch = open_touchscreen(stack, touch=touch_enabled,
                                            invert=not args.no_invert, bgr=args.bgr)
            if args.display_test:
                panel.show(color_test())
                print("Display test running. Press Ctrl+C to exit.")
                while True:
                    time.sleep(1)
            elif args.calibrate:
                calibrate(panel, touch, args.calibration)
            else:
                run(panel, touch, calibration, GameClient(args.server))
        return 0
    except KeyboardInterrupt:
        return 0
    except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Touchscreen: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Read-only chess status for a 240×320 SPI display."""

import argparse
import json
import socket
import sys
import time
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

import qrcode
from PIL import Image, ImageDraw, ImageFont

from src.spi_touchscreen import HEIGHT, WIDTH, color_test, open_touchscreen

BACKGROUND = "#161b17"
CARD = "#202722"
BORDER = "#39443a"
TEXT = "#f3f2e8"
MUTED = "#b6c1b6"
GOLD = "#e2be7c"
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


def resolve_dashboard_url(server):
    address = urlsplit(server)
    if address.hostname not in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "::"):
        return server.rstrip("/")

    # Ask the routing table which IPv4 address the Pi uses without sending traffic.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("192.0.2.1", 9))
            ip = route.getsockname()[0]
    except OSError:
        return None
    return address._replace(netloc=f"{ip}:{address.port or 5000}").geturl().rstrip("/")


@lru_cache(maxsize=4)
def dashboard_qr(url):
    qr = qrcode.QRCode(border=4)
    qr.add_data(url)
    qr.make()
    # Keep modules an integer number of pixels wide and preserve the quiet zone.
    qr.box_size = max(1, 196 // (qr.modules_count + 2 * qr.border))
    return qr.make_image().convert("RGB")


class GameClient:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def status(self):
        with urlopen(f"{self.url}/api/game", timeout=1.5) as response:
            return json.load(response)


class GamePanel:
    def __init__(self, client, dashboard_url=None):
        self.client = client
        self.dashboard_url = dashboard_url
        self.view = {"phase": "idle"}
        self.online = False

    def update(self, view):
        self.view = view
        self.online = True

    def poll(self):
        try:
            self.update(self.client.status())
        except (OSError, ValueError):
            self.online = False

    def draw(self):
        image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
        draw = ImageDraw.Draw(image)
        draw.text((12, 11), "Автономные шахматы", font=font(17, True), fill=TEXT)
        phase = self.view["phase"]
        if phase == "idle" or not self.online:
            subtitle = "Начните партию в браузере" if self.online else "Ожидание веб-дашборда"
            draw.text((12, 39), subtitle, font=font(13), fill=MUTED)
            if self.dashboard_url:
                qr = dashboard_qr(self.dashboard_url)
                image.paste(qr, ((WIDTH - qr.width) // 2, 65 + (200 - qr.height) // 2))
                draw.text((120, 273), "Отсканируйте телефоном", anchor="mt", font=font(13, True), fill=TEXT)
                if draw.textlength(self.dashboard_url, font=font(11)) <= 216:
                    draw.text((120, 295), self.dashboard_url, anchor="mt", font=font(11), fill=MUTED)
            else:
                draw.text((12, 80), "Подключите Pi к локальной сети.", font=font(12), fill=TEXT)
            return image

        level = LEVELS.get(self.view.get("difficulty"))
        subtitle = "Игра с ботом" if level is None else f"Бот  ·  {level}  ·  Вы белые"
        draw.text((12, 36), subtitle, font=font(12), fill=MUTED)
        draw.rounded_rectangle((12, 58, 227, 213), radius=9, fill=CARD, outline=BORDER)
        draw.text((23, 68), TURN_LABELS.get(phase, phase), font=font(15, True), fill=GOLD)
        message = self.view.get("message", "")
        if message.startswith("Ваш ход. "):
            message = message.removeprefix("Ваш ход. ")
        for index, line in enumerate(wrap(draw, message, font(13), 194, 7)):
            draw.text((23, 95 + index * 16), line, font=font(13), fill=TEXT)

        history = self.view.get("history", [])
        draw.text((12, 226), "Последние ходы", font=font(12, True), fill=MUTED)
        entries = []
        for index in range(max(0, (len(history) - 1) // 2 - 1) * 2, len(history), 2):
            entries.append(f"{index // 2 + 1}.  " + "  ".join(history[index:index + 2]))
        for index, line in enumerate(entries or ["Пока ходов нет"]):
            draw.text((12, 246 + index * 20), line, font=font(14), fill=TEXT)
        draw.text((12, 297), "Управление в браузере", font=font(12), fill=MUTED)
        return image


def run(panel, client, dashboard_url):
    game = GamePanel(client, dashboard_url or resolve_dashboard_url(client.url))
    panel.show(game.draw())
    frame_state = (game.view, game.online, game.dashboard_url)
    while True:
        game.poll()
        game.dashboard_url = dashboard_url or resolve_dashboard_url(client.url)
        current = (game.view, game.online, game.dashboard_url)
        if current != frame_state:
            panel.show(game.draw())
            frame_state = current
        time.sleep(0.4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--display-test", action="store_true", help="Show red, green, blue and white bands")
    modes.add_argument("--preview", type=Path, help="Save a panel image without opening hardware")
    parser.add_argument("--view-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--server", default="http://127.0.0.1:5000", help="Flask server base URL")
    parser.add_argument("--dashboard-url", help="Override the browser URL encoded in the startup QR code")
    parser.add_argument("--no-invert", action="store_true", help="Disable display inversion for panels that require it")
    parser.add_argument("--bgr", action="store_true", help="Swap the display's red and blue channels")
    args = parser.parse_args()
    try:
        if args.preview:
            url = args.dashboard_url or resolve_dashboard_url(args.server)
            game = GamePanel(None, url)
            game.update({"phase": "idle"})
            game.draw().save(args.preview)
            return 0
        with ExitStack() as stack:
            panel, _ = open_touchscreen(stack, invert=not args.no_invert, bgr=args.bgr)
            if args.display_test:
                panel.show(color_test())
                print("Display test running. Press Ctrl+C to exit.")
                while True:
                    time.sleep(1)
            else:
                run(panel, GameClient(args.server), args.dashboard_url)
        return 0
    except KeyboardInterrupt:
        return 0
    except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"TFT panel: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

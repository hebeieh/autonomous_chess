#!/usr/bin/env python3
"""
Консольная утилита тестирования двух механических концевых выключателей V-156-1C25 (оси X и Y).

Подключение к Raspberry Pi Zero 2W:
- Контакт COM -> GND (Pin 34 / Pin 39)
- Контакт NO  -> GPIO 16 (Pin 36) для X=0 и GPIO 26 (Pin 37) для Y=0

Использование:
    python3 test_limit_switches.py            # Мониторинг нажатий в реальном времени
    python3 test_limit_switches.py --once     # Однократный опрос состояния
    python3 test_limit_switches.py --home     # Тест автопоиска нуля (X, затем Y)
    python3 test_limit_switches.py --home --axis x --max-travel-mm 20 --speed 5
    python3 test_limit_switches.py --dry-run  # Режим эмуляции без Raspberry Pi
"""

import argparse
import math
import sys
import time
from typing import Optional

from src.corexy_wave import MockWaveController, PigpioWaveController
from src.limit_switches import LimitSwitchController


C_RESET = "\033[0m"
C_BOLD = "\033[1m"
C_GREEN = "\033[92m"
C_CYAN = "\033[96m"
C_YELLOW = "\033[93m"
C_RED = "\033[91m"


def format_switch_badge(triggered: bool) -> str:
    if triggered:
        return f"{C_RED}{C_BOLD}[НАЖАТ / CLOSED]{C_RESET}"
    return f"{C_GREEN}[ОТПУЩЕН / OPEN]{C_RESET}"


def run_monitor(switches: LimitSwitchController, once: bool = False):
    """Отображение состояния концевиков X и Y в реальном времени."""
    print(f"\n{C_BOLD}{C_CYAN}=== ТЕСТ КОНЦЕВЫХ ВЫКЛЮЧАТЕЛЕЙ V-156-1C25 (X и Y) ==={C_RESET}")
    print(f"  Концевик X (X=0): GPIO {switches.x_pin} (Pin 36) | Активный уровень: {switches.active_state}")
    print(f"  Концевик Y (Y=0): GPIO {switches.y_pin} (Pin 37) | Активный уровень: {switches.active_state}")
    print(f"  Режим:            {'ЭМУЛЯЦИЯ (--dry-run)' if switches.dry_run else 'АППАРАТНЫЙ (pigpio)'}")

    if once:
        st = switches.get_states()
        print(f"\n  X: {format_switch_badge(st['x'])}")
        print(f"  Y: {format_switch_badge(st['y'])}\n")
        return

    print(f"\n{C_YELLOW}Нажимайте рычаги концевиков X и Y вручную — статус обновится мгновенно.{C_RESET}")
    print("Нажмите Ctrl+C для выхода.\n")

    count_x = 0
    count_y = 0
    prev_x = switches.is_x_triggered()
    prev_y = switches.is_y_triggered()

    try:
        while True:
            cur_x = switches.is_x_triggered()
            cur_y = switches.is_y_triggered()

            if cur_x and not prev_x:
                count_x += 1
            if cur_y and not prev_y:
                count_y += 1
            prev_x, prev_y = cur_x, cur_y

            sys.stdout.write(
                f"\r  X (GPIO {switches.x_pin}): {format_switch_badge(cur_x)} (нажатий: {count_x})  |  "
                f"Y (GPIO {switches.y_pin}): {format_switch_badge(cur_y)} (нажатий: {count_y})   "
            )
            sys.stdout.flush()
            time.sleep(0.05)
    except KeyboardInterrupt:
        print(f"\n\n{C_CYAN}Мониторинг концевиков остановлен.{C_RESET}")


def run_homing(
    dry_run: bool, axis: str, max_travel_mm: Optional[float], speed: Optional[float]
) -> int:
    """Тест автопоиска нуля по механическим концевикам."""
    controller = MockWaveController() if dry_run else PigpioWaveController()
    try:
        switches = controller.limit_switches
        if switches is None or switches.dry_run != dry_run:
            raise RuntimeError("Контроллер концевиков недоступен.")

        mode = "ЭМУЛЯЦИЯ (--dry-run)" if dry_run else "АППАРАТНЫЙ (pigpio DMA)"
        print(f"\n{C_BOLD}{C_CYAN}=== АВТОПОИСК НУЛЯ ПО КОНЦЕВИКАМ V-156-1C25 ==={C_RESET}")
        print(f"Режим: {mode}. Активный уровень GPIO: {switches.active_state}.")
        initial = switches.get_states()
        print(f"До поиска: X (GPIO {switches.x_pin}) {format_switch_badge(initial['x'])}, "
              f"Y (GPIO {switches.y_pin}) {format_switch_badge(initial['y'])}")

        controller.enable_motors()
        axes = ("x", "y") if axis == "both" else (axis,)
        for name in axes:
            ok = switches.home_axis(name, controller, speed_mm_s=speed, max_travel_mm=max_travel_mm)
            still_pressed = switches.is_triggered(name)
            print(f"После поиска {name.upper()}: {format_switch_badge(still_pressed)}")
            if not ok or (still_pressed and not dry_run):
                print(f"{C_RED}Ось {name.upper()}: поиск нуля не пройден.{C_RESET}", file=sys.stderr)
                return 1

        result = "Имитация поиска нуля завершена" if dry_run else "Аппаратный поиск нуля пройден"
        print(f"{C_GREEN}{C_BOLD}{result}: {', '.join(axes).upper()}.{C_RESET}")
        return 0
    finally:
        controller.cleanup()


def positive_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("ожидается положительное конечное число")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description="Тест концевых выключателей V-156-1C25 (X и Y)")
    parser.add_argument("--dry-run", action="store_true", help="Режим эмуляции без подключения к pigpiod")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--once", action="store_true", help="Однократно вывести состояние концевиков и выйти")
    modes.add_argument("--home", action="store_true", help="Запустить механический поиск нуля по концевикам")
    parser.add_argument("--axis", choices=("x", "y", "both"), help="Ось для --home (по умолчанию обе)")
    parser.add_argument("--max-travel-mm", type=positive_float, help="Предел хода к концевику на ось для --home, мм")
    parser.add_argument("--speed", type=positive_float, help="Скорость поиска для --home, мм/с")
    args = parser.parse_args()
    if not args.home and any(value is not None for value in (args.axis, args.max_travel_mm, args.speed)):
        parser.error("--axis, --max-travel-mm и --speed требуют --home")

    try:
        if args.home:
            return run_homing(args.dry_run, args.axis or "both", args.max_travel_mm, args.speed)

        switches = LimitSwitchController(dry_run=args.dry_run)
        try:
            if switches.dry_run and not args.dry_run:
                raise RuntimeError("Концевики недоступны. Проверьте модуль pigpio и запуск pigpiod.")
            run_monitor(switches, once=args.once)
        finally:
            switches.cleanup()
        return 0
    except KeyboardInterrupt:
        print("\nТест прерван (Ctrl+C).", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"{C_RED}Ошибка: {exc}{C_RESET}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

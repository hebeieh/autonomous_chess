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
    python3 test_limit_switches.py --dry-run  # Режим эмуляции без Raspberry Pi
"""

import argparse
import sys
import time

import config
from src.corexy_wave import create_wave_controller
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


def run_homing(switches: LimitSwitchController, dry_run: bool = False):
    """Тест автопоиска нуля по механическим концевикам."""
    print(f"\n{C_BOLD}{C_CYAN}=== АВТОПОИСК НУЛЯ ПО КОНЦЕВИКАМ V-156-1C25 ==={C_RESET}")
    print("Каретка поедет к упорам X=0 и Y=0 до срабатывания концевиков.")

    controller = create_wave_controller(dry_run=dry_run)
    try:
        controller.enable_motors()
        ok = switches.home_all(controller)
        if ok:
            print(f"\n{C_GREEN}{C_BOLD}✓ Homing по концевикам завершен! Позиция: X={controller.current_x:.1f}, Y={controller.current_y:.1f}{C_RESET}")
        else:
            print(f"\n{C_RED}✗ Ошибка поиска нуля! Проверьте подключение концевиков и направление моторов.{C_RESET}")
    finally:
        controller.cleanup()


def main():
    parser = argparse.ArgumentParser(description="Тест концевых выключателей V-156-1C25 (X и Y)")
    parser.add_argument("--dry-run", action="store_true", help="Режим эмуляции без подключения к pigpiod")
    parser.add_argument("--once", action="store_true", help="Однократно вывести состояние концевиков и выйти")
    parser.add_argument("--home", action="store_true", help="Запустить механический поиск нуля по концевикам")
    args = parser.parse_args()

    switches = LimitSwitchController(dry_run=args.dry_run)
    try:
        if args.home:
            run_homing(switches, dry_run=args.dry_run)
        else:
            run_monitor(switches, once=args.once)
    finally:
        switches.cleanup()


if __name__ == "__main__":
    main()

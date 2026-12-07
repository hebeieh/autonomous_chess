"""
Модуль работы с двумя механическими концевыми выключателями (V-156-1C25) для осей X и Y.

Схема подключения по умолчанию (Нормально разомкнутый контакт NO + Pull-Up):
- Контакт COM концевика -> GND Raspberry Pi (Pin 34 / Pin 39)
- Контакт NO  концевика -> GPIO 16 (Pin 36) для X=0 и GPIO 26 (Pin 37) для Y=0
- Контакт NC  концевика -> не используется

При срабатывании контакт замыкается на землю, и на GPIO читается LOW (0).
"""

import time
from typing import Dict, Optional

try:
    import pigpio
    PI_INPUT = pigpio.INPUT
    PI_PUD_UP = pigpio.PUD_UP
    PI_PUD_DOWN = pigpio.PUD_DOWN
except ImportError:
    pigpio = None
    PI_INPUT = 0
    PI_PUD_UP = 2
    PI_PUD_DOWN = 1

import config


class LimitSwitchController:
    """Драйвер чтения концевых выключателей X/Y и механического поиска нуля (Homing)."""

    def __init__(self, pi=None, dry_run: bool = False):
        self.dry_run = dry_run
        self._owns_pi = False
        self.pi = pi

        self.x_pin: int = getattr(config, "LIMIT_SWITCH_X_PIN", 16)
        self.y_pin: int = getattr(config, "LIMIT_SWITCH_Y_PIN", 26)
        self.active_state: int = getattr(config, "LIMIT_SWITCH_ACTIVE_STATE", 0)

        self._mock_states: Dict[str, bool] = {"x": False, "y": False}
        self._setup_pins()

    def _setup_pins(self):
        """Инициализация GPIO-пинов концевиков с внутренней подтяжкой и фильтром дребезга."""
        if self.dry_run:
            return

        if self.pi is None:
            if pigpio is None:
                print("[LimitSwitches] Модуль pigpio не найден — переключение в режим эмуляции.")
                self.dry_run = True
                return
            self.pi = pigpio.pi()
            if not getattr(self.pi, "connected", False):
                print("[LimitSwitches] Демон pigpiod не запущен — переключение в режим эмуляции.")
                self.dry_run = True
                self.pi = None
                return
            self._owns_pi = True

        pud = PI_PUD_UP if self.active_state == 0 else PI_PUD_DOWN
        for pin in (self.x_pin, self.y_pin):
            self.pi.set_mode(pin, PI_INPUT)
            if hasattr(self.pi, "set_pull_up_down"):
                self.pi.set_pull_up_down(pin, pud)
            if hasattr(self.pi, "set_glitch_filter"):
                # Фильтр дребезга контактов 5 мс (5000 мкс)
                self.pi.set_glitch_filter(pin, 5000)

    def _read_pin_triggered(self, pin: int, axis: str) -> bool:
        if self.dry_run or self.pi is None:
            return self._mock_states.get(axis, False)
        return self.pi.read(pin) == self.active_state

    def is_x_triggered(self) -> bool:
        """Возвращает True, если концевик оси X (X=0) нажат."""
        return self._read_pin_triggered(self.x_pin, "x")

    def is_y_triggered(self) -> bool:
        """Возвращает True, если концевик оси Y (Y=0) нажат."""
        return self._read_pin_triggered(self.y_pin, "y")

    def is_triggered(self, axis: str) -> bool:
        """Возвращает состояние концевика для указанной оси ('x' или 'y')."""
        axis_norm = axis.strip().lower()
        if axis_norm == "x":
            return self.is_x_triggered()
        if axis_norm == "y":
            return self.is_y_triggered()
        raise ValueError(f"Неизвестная ось концевика: {axis}")

    def get_states(self) -> Dict[str, bool]:
        """Возвращает словарь текущего состояния обоих концевиков: {'x': bool, 'y': bool}."""
        return {
            "x": self.is_x_triggered(),
            "y": self.is_y_triggered(),
        }

    def set_mock_state(self, axis: str, triggered: bool):
        """Установка тестового состояния концевика в режиме dry-run."""
        axis_norm = axis.strip().lower()
        if axis_norm not in ("x", "y"):
            raise ValueError(f"Неизвестная ось концевика: {axis}")
        self._mock_states[axis_norm] = bool(triggered)

    @staticmethod
    def _set_controller_axis_zero(controller, axis: str):
        """Сброс координаты оси в 0.0 для любого типа контроллера (BaseWaveController / CoreXYController)."""
        if axis == "x":
            if hasattr(controller, "current_x"):
                controller.current_x = 0.0
            if hasattr(controller, "pos_x"):
                controller.pos_x = 0.0
        else:
            if hasattr(controller, "current_y"):
                controller.current_y = 0.0
            if hasattr(controller, "pos_y"):
                controller.pos_y = 0.0

    def home_axis(
        self,
        axis: str,
        controller,
        speed_mm_s: Optional[float] = None,
        max_travel_mm: Optional[float] = None,
        backoff_mm: Optional[float] = None,
        step_mm: float = 1.0,
        mock_hit_distance_mm: Optional[float] = 5.0,
    ) -> bool:
        """
        Механический поиск нуля для оси ('X' или 'Y') по концевому выключателю.

        1. Если концевик уже нажат — отъезжает на backoff_mm, затем подъезжает снова.
        2. Двигается шагами по -step_mm до срабатывания концевика.
        3. Отъезжает от концевика на backoff_mm и устанавливает координату в 0.0.
        """
        axis_norm = axis.strip().lower()
        if axis_norm not in ("x", "y"):
            raise ValueError(f"Неизвестная ось: {axis}")

        if speed_mm_s is None:
            speed_mm_s = getattr(config, "HOMING_SPEED_MM_S", 20.0)
        if backoff_mm is None:
            backoff_mm = getattr(config, "HOMING_BACKOFF_MM", 5.0)
        if max_travel_mm is None:
            max_travel_mm = (
                getattr(config, "WORK_AREA_X_MM", 420.0)
                if axis_norm == "x"
                else getattr(config, "WORK_AREA_Y_MM", 360.0)
            ) + 30.0

        print(f"[Homing] Старт поиска нуля по концевику оси {axis_norm.upper()}...")

        # Временно отключаем программные лимиты и защитный блокиратор, чтобы ехать в -X/-Y
        had_soft_limits = hasattr(controller, "soft_limits")
        prev_soft_limits = getattr(controller, "soft_limits", False)
        if had_soft_limits:
            controller.soft_limits = False

        had_limit_guard = hasattr(controller, "limit_guard_enabled")
        prev_limit_guard = getattr(controller, "limit_guard_enabled", True)
        if had_limit_guard:
            controller.limit_guard_enabled = False

        try:
            def move_delta(delta: float):
                dx = delta if axis_norm == "x" else 0.0
                dy = delta if axis_norm == "y" else 0.0
                controller.move_cartesian(dx, dy, speed_mm_s)

            # Если концевик уже замкнут — отъезжаем в + сторону перед точным подходом
            if self.is_triggered(axis_norm):
                print(f"[Homing] Концевик {axis_norm.upper()} уже нажат, отъезд на +{backoff_mm:.1f} мм...")
                move_delta(backoff_mm)
                time.sleep(0.05)
                if not self.dry_run and self.is_triggered(axis_norm):
                    print(f"[Homing] ОШИБКА: концевик {axis_norm.upper()} не отпустился после отъезда!")
                    return False

            traveled = 0.0
            hit = False
            while traveled < max_travel_mm:
                if self.is_triggered(axis_norm):
                    hit = True
                    break
                distance = min(step_mm, max_travel_mm - traveled)
                move_delta(-distance)
                traveled += distance

                # В режиме эмуляции имитируем касание концевика (если не отключено для теста)
                if self.dry_run and mock_hit_distance_mm is not None and traveled >= mock_hit_distance_mm:
                    hit = True
                    break

            if not hit and not self.is_triggered(axis_norm):
                print(f"[Homing] ОШИБКА: концевик {axis_norm.upper()} не сработал за {max_travel_mm:.1f} мм!")
                return False

            print(f"[Homing] Концевик {axis_norm.upper()} сработал после хода {traveled:.1f} мм. "
                  f"Отъезд на +{backoff_mm:.1f} мм...")
            move_delta(backoff_mm)
            if not self.dry_run and self.is_triggered(axis_norm):
                print(f"[Homing] ОШИБКА: концевик {axis_norm.upper()} не отпустился после отъезда!")
                return False
            self._set_controller_axis_zero(controller, axis_norm)
            print(f"[Homing] Ось {axis_norm.upper()} обнулена (0.0 мм).")
            return True
        finally:
            if had_soft_limits:
                controller.soft_limits = prev_soft_limits
            if had_limit_guard:
                controller.limit_guard_enabled = prev_limit_guard

    def home_all(self, controller, speed_mm_s: Optional[float] = None, backoff_mm: Optional[float] = None) -> bool:
        """Последовательный поиск нуля по осям X и Y."""
        if not self.home_axis("x", controller, speed_mm_s=speed_mm_s, backoff_mm=backoff_mm):
            return False
        return self.home_axis("y", controller, speed_mm_s=speed_mm_s, backoff_mm=backoff_mm)

    def cleanup(self):
        """Освобождение собственного экземпляра pigpio (если создавался внутри класса)."""
        if self._owns_pi and self.pi is not None:
            try:
                self.pi.stop()
            except Exception:
                pass
            self.pi = None
            self._owns_pi = False

"""
Высокоуровневый физический манипулятор шахматными фигурами.

Управляет захватом (электромагнит), перемещением по доске со сниженной скоростью
и эвакуацией сбитых фигур в соответствующие зоны кладбища.
"""

from typing import Tuple
import config
from src.coordinates import square_to_xy, get_graveyard_xy
from src.corexy_wave import BaseWaveController


def knight_waypoints(source, target):
    """Точки маршрута коня по межклеточному шву, включая цель."""
    x1, y1 = source
    x2, y2 = target
    if abs(x2 - x1) < abs(y2 - y1):
        seam_x = (x1 + x2) / 2
        return ((seam_x, y1), (seam_x, y2), target)
    seam_y = (y1 + y2) / 2
    return ((x1, seam_y), (x2, seam_y), target)


class PieceMover:
    """Манипулятор фигурами на шахматной доске CoreXY."""

    def __init__(
        self,
        controller: BaseWaveController,
        speed_empty_mm_s: float = 40.0,
        speed_piece_mm_s: float = 20.0
    ):
        self.controller = controller
        self.speed_empty = speed_empty_mm_s
        self.speed_piece = speed_piece_mm_s

        # Счетчики занятых слотов на кладбищах (от 0 до 15)
        self.white_graveyard_count = 0
        self.black_graveyard_count = 0

    def move_to_coords(self, target_x: float, target_y: float, speed: float):
        """Переместить каретку в абсолютные координаты (X, Y) в мм."""
        dx = target_x - self.controller.current_x
        dy = target_y - self.controller.current_y

        if abs(dx) < 0.1 and abs(dy) < 0.1:
            return  # Уже в нужной точке

        self.controller.move_cartesian(dx, dy, speed)
        if (abs(target_x - self.controller.current_x) >= 0.1 or
                abs(target_y - self.controller.current_y) >= 0.1):
            raise RuntimeError("Каретка не дошла до заданной координаты.")

    def move_to_square(self, square_str: str, speed: float):
        """Переместить каретку в центр указанной клетки (например, 'e4')."""
        tx, ty = square_to_xy(square_str)
        self.move_to_coords(tx, ty, speed)

    def pickup_piece(self, square_str: str):
        """
        Переместиться к фигуре с выключенным магнитом (на скорости холостого хода)
        и включить электромагнит для захвата.
        """
        self.move_to_square(square_str, self.speed_empty)
        self.controller.set_electromagnet(True)

    def drop_piece(self):
        """Отпустить фигуру, отключив электромагнит."""
        self.controller.set_electromagnet(False)

    def transfer_between_coords(self, source, waypoints):
        """Перенос фигуры по заданному маршруту, в том числе вне центра клетки."""
        self.move_to_coords(*source, self.speed_empty)
        self.controller.set_electromagnet(True)
        try:
            for point in waypoints:
                self.move_to_coords(*point, self.speed_piece)
        finally:
            self.drop_piece()

    def move_knight_via_seams(self, from_sq: str, to_sq: str):
        """
        Перемещение коня по межклеточным швам (Seam Routing) для предотвращения
        столкновения со стоящими рядом фигурами.

        Траектория разбивается на 3 прямолинейных отрезка:
        1. Смещение на 17 мм (половина клетки) из центра начальной клетки на шов.
        2. Движение строго по межклеточному шву на 2 клетки мимо стоящих фигур.
        3. Смещение на 17 мм со шва в центр целевой клетки.
        """
        print(f"[MANIPULATOR] Перенос коня по швам: {from_sq} -> {to_sq}")
        source = square_to_xy(from_sq)
        self.transfer_between_coords(source, knight_waypoints(source, square_to_xy(to_sq)))

    def transfer_piece(self, from_sq: str, to_sq: str, is_knight: bool = False):
        """
        Полный цикл перемещения фигуры:
        1. Холостой ход к исходной клетке.
        2. Захват электромагнитом.
        3. Транспортировка к целевой клетке (по швам для коня, прямо для остальных).
        4. Отпускание фигуры.
        """
        if is_knight:
            self.move_knight_via_seams(from_sq, to_sq)
            return

        print(f"[MANIPULATOR] Перенос фигуры: {from_sq} -> {to_sq}")
        self.pickup_piece(from_sq)
        target_x, target_y = square_to_xy(to_sq)
        self.move_to_coords(target_x, target_y, self.speed_piece)
        self.drop_piece()

    def capture_piece_to_graveyard(self, square_str: str, is_white_piece: bool) -> Tuple[float, float]:
        """
        Эвакуация сбитой фигуры с поля на соответствующее кладбище:
        - Белые сбитые фигуры -> Левое кладбище (колонки 0-1)
        - Черные сбитые фигуры -> Правое кладбище (колонки 10-11)
        """
        if is_white_piece:
            slot = min(self.white_graveyard_count, 15)
            self.white_graveyard_count += 1
            side_str = "Белая фигура -> Левое кладбище"
        else:
            slot = min(self.black_graveyard_count, 15)
            self.black_graveyard_count += 1
            side_str = "Черная фигура -> Правое кладбище"

        gx, gy = get_graveyard_xy(is_white_piece, slot)
        print(f"[MANIPULATOR] Взятие: {square_str} ({side_str}, слот #{slot})")

        self.pickup_piece(square_str)
        self.move_to_coords(gx, gy, self.speed_piece)
        self.drop_piece()
        return gx, gy

    def return_to_origin(self):
        """Возврат каретки в исходную точку (0, 0) на холостой скорости."""
        print("[MANIPULATOR] Возврат каретки в исходную точку (0, 0)...")
        self.controller.set_electromagnet(False)
        self.move_to_coords(0.0, 0.0, self.speed_empty)

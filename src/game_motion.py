"""Маршруты физических ходов и временный отступ соседних фигур."""

import math

import chess

import config
from src.coordinates import square_to_xy
from src.piece_mover import knight_waypoints


KNIGHT_TEST_MOVE = chess.Move.from_uci("d4e6")
KNIGHT_TEST_BLOCKERS = ("e4", "d5", "e5", "d6")
MAX_KNIGHT_CLEARANCE_MM = config.SQUARE_SIZE_MM / 2 - 1


def captured_square(board, move):
    if board.is_en_passant(move):
        return move.to_square - 8 if board.turn == chess.WHITE else move.to_square + 8
    if board.is_capture(move):
        return move.to_square
    return None


def nearby_piece_offsets(route, occupied, clearance_mm=5.0):
    """Вернуть центры фигур и их новые координаты дальше от маршрута."""
    segments = tuple(zip(route, route[1:]))
    offsets = []
    for square in sorted(occupied):
        x, y = square_to_xy(chess.square_name(square))
        nearest = None
        for (ax, ay), (bx, by) in segments:
            dx, dy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
            away_x, away_y = x - (ax + t * dx), y - (ay + t * dy)
            distance = math.hypot(away_x, away_y)
            if nearest is None or distance < nearest[0]:
                nearest = distance, away_x, away_y
        distance, away_x, away_y = nearest
        if distance <= config.SQUARE_SIZE_MM / 2 + 0.001:
            if distance < 0.001:
                raise RuntimeError(f"Путь каретки перекрыт фигурой на {chess.square_name(square)}.")
            shifted = (x + clearance_mm * away_x / distance, y + clearance_mm * away_y / distance)
            if not (0 <= shifted[0] <= config.MAX_X_MM and 0 <= shifted[1] <= config.MAX_Y_MM):
                raise RuntimeError(f"Нельзя освободить путь рядом с {chess.square_name(square)}.")
            offsets.append(((x, y), shifted))
    return offsets


def transfer_with_clearance(mover, source, waypoints, offsets):
    for center, shifted in offsets:
        mover.transfer_between_coords(center, (shifted,))
    mover.transfer_between_coords(source, waypoints)
    for center, shifted in reversed(offsets):
        mover.transfer_between_coords(shifted, (center,))


def validate_knight_clearance(clearance_mm):
    if not 1 <= clearance_mm <= MAX_KNIGHT_CLEARANCE_MM:
        raise ValueError(f"Отступ должен быть от 1 до {MAX_KNIGHT_CLEARANCE_MM:g} мм.")


def execute_knight_move(mover, move, occupied, clearance_mm=None):
    """Отодвинуть соседние фигуры, провести коня по шву и вернуть фигуры."""
    clearance_mm = config.KNIGHT_CLEARANCE_MM if clearance_mm is None else clearance_mm
    validate_knight_clearance(clearance_mm)
    source = square_to_xy(chess.square_name(move.from_square))
    target = square_to_xy(chess.square_name(move.to_square))
    waypoints = knight_waypoints(source, target)
    neighbors = occupied - {move.from_square, move.to_square}
    offsets = nearby_piece_offsets((source, *waypoints), neighbors, clearance_mm)
    transfer_with_clearance(mover, source, waypoints, offsets)


def execute_board_move(mover, board, move):
    """Выполнить ход после того, как игрок снимет взятую фигуру."""
    occupied = set(board.piece_map())
    occupied.discard(captured_square(board, move))
    if board.piece_type_at(move.from_square) == chess.KNIGHT:
        execute_knight_move(mover, move, occupied)
        return
    transfers = [(move.from_square, move.to_square, False)]
    if board.is_castling(move):
        rank = chess.square_rank(move.from_square)
        kingside = board.is_kingside_castling(move)
        transfers.append((chess.square(7 if kingside else 0, rank),
                          chess.square(5 if kingside else 3, rank), True))

    plan = []
    for origin, destination, castle_rook in transfers:
        occupied.remove(origin)
        source = square_to_xy(chess.square_name(origin))
        target = square_to_xy(chess.square_name(destination))
        if castle_rook:
            # Внешний шов может оказаться за пределами хода после калибровки поля.
            offset = (1 if board.turn == chess.WHITE else -1) * config.SQUARE_SIZE_MM / 2
            seam = source[1] + offset
            if not 0 <= seam <= config.MAX_Y_MM:
                seam = source[1] - offset
            waypoints = ((source[0], seam), (target[0], seam), target)
        else:
            waypoints = (target,)
        offsets = nearby_piece_offsets((source, *waypoints), occupied)
        plan.append((source, waypoints, offsets))
        occupied.add(destination)

    for source, waypoints, offsets in plan:
        transfer_with_clearance(mover, source, waypoints, offsets)

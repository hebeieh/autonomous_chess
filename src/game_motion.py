"""Маршруты физических ходов и временный отступ соседних фигур."""

import math

import chess

import config
from src.coordinates import square_to_xy
from src.piece_mover import knight_waypoints


CLEARANCE_MM = 5.0


def captured_square(board, move):
    if board.is_en_passant(move):
        return move.to_square - 8 if board.turn == chess.WHITE else move.to_square + 8
    if board.is_capture(move):
        return move.to_square
    return None


def nearby_piece_offsets(route, occupied):
    """Вернуть центры фигур и их новые координаты на 5 мм дальше от маршрута."""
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
            shifted = (x + CLEARANCE_MM * away_x / distance, y + CLEARANCE_MM * away_y / distance)
            if not (0 <= shifted[0] <= config.MAX_X_MM and 0 <= shifted[1] <= config.MAX_Y_MM):
                raise RuntimeError(f"Нельзя освободить путь рядом с {chess.square_name(square)}.")
            offsets.append(((x, y), shifted))
    return offsets


def execute_board_move(mover, board, move):
    """Выполнить ход после того, как игрок снимет взятую фигуру."""
    occupied = set(board.piece_map())
    occupied.discard(captured_square(board, move))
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
        elif board.piece_type_at(origin) == chess.KNIGHT:
            waypoints = knight_waypoints(source, target)
        else:
            waypoints = (target,)
        offsets = nearby_piece_offsets((source, *waypoints), occupied)
        plan.append((source, waypoints, offsets))
        occupied.add(destination)

    for source, waypoints, offsets in plan:
        for center, shifted in offsets:
            mover.transfer_between_coords(center, (shifted,))
        mover.transfer_between_coords(source, waypoints)
        for center, shifted in reversed(offsets):
            mover.transfer_between_coords(shifted, (center,))

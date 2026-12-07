"""Уровни встроенного бота для веб-игры."""

import random

import chess

from src.chess_game import BuiltinHeuristicBot, PIECE_VALUES


DIFFICULTIES = ("easy", "medium", "hard")


def _evaluate(board):
    score = sum(
        (1 if piece.color == board.turn else -1) * (
            PIECE_VALUES[piece.piece_type]
            + (0 if piece.piece_type == chess.KING else
               14 - 2 * (abs(chess.square_file(square) - 3.5) + abs(chess.square_rank(square) - 3.5)))
        )
        for square, piece in board.piece_map().items()
    )
    return score


def _search(board, depth, alpha, beta):
    if board.is_checkmate():
        return -100000 - depth
    if board.is_stalemate() or board.is_insufficient_material():
        return 0
    if depth == 0:
        return _evaluate(board)

    moves = sorted(board.legal_moves, key=lambda move: board.is_capture(move) or bool(move.promotion),
                   reverse=True)
    best = -float("inf")
    for move in moves:
        board.push(move)
        score = -_search(board, depth - 1, -beta, -alpha)
        board.pop()
        best = max(best, score)
        alpha = max(alpha, score)
        if alpha >= beta:
            break
    return best


def choose_bot_move(board, difficulty):
    moves = list(board.legal_moves)
    if not moves:
        return None
    if difficulty == "easy":
        return random.choice(moves)
    if difficulty == "medium":
        return BuiltinHeuristicBot("Бот").select_move(board)

    random.shuffle(moves)
    best_move = moves[0]
    best_score = -float("inf")
    for move in moves:
        board.push(move)
        score = -_search(board, 2, -float("inf"), -best_score)
        board.pop()
        if score > best_score:
            best_move, best_score = move, score
    return best_move

"""Партия с ботом для веб-интерфейса и физической доски."""

import chess

from src.game_motion import captured_square, execute_board_move
from src.web_bot import choose_bot_move


PROMOTIONS = {"q": "ферзя", "r": "ладью", "b": "слона", "n": "коня"}


def occupancy(board):
    return set(board.piece_map())


def occupancy_after(board, move):
    board.push(move)
    try:
        return occupancy(board)
    finally:
        board.pop()


class GameActionError(ValueError):
    """Действие игрока еще не выполнено или противоречит правилам."""


class WebChessGame:
    """Состояние одной партии. Действия выполняются последовательно."""

    def __init__(self, difficulty, mover, read_squares=None):
        self.difficulty = difficulty
        self.mover = mover
        self.read_squares = read_squares
        self.board = chess.Board()
        self.history = []
        self.pending_capture = None
        self.bot_move = None
        self.player_promotions = {}
        self.worker = None
        self.publish("setup", "Расставьте фигуры в начальной позиции.")

    @property
    def simulation(self):
        return self.read_squares is None

    def publish(self, phase, message):
        # Полная копия для запросов статуса во время расчёта или движения.
        self.view = {
            "phase": phase,
            "message": message,
            "difficulty": self.difficulty,
            "simulation": self.simulation,
            "pieces": {chess.square_name(square): piece.symbol()
                       for square, piece in self.board.piece_map().items()},
            "history": self.history.copy(),
            "revision": len(self.history),
            "result": self.board.result(),
        }

    def require_squares(self, expected, message):
        observed = self.read_squares()
        if observed != expected:
            missing = ", ".join(chess.square_name(sq) for sq in sorted(expected - observed))
            extra = ", ".join(chess.square_name(sq) for sq in sorted(observed - expected))
            details = []
            if missing:
                details.append(f"пустые клетки {missing}")
            if extra:
                details.append(f"лишние фигуры на {extra}")
            raise GameActionError(f"{message} ({'; '.join(details)}).")

    def setup(self):
        if not self.simulation:
            controller = self.mover.controller
            controller.set_electromagnet(False)
            self.require_squares(occupancy(self.board), "Восстановите начальную расстановку")
            self.publish("busy", "Калибровка каретки по концевикам.")
            if not controller.motors_enabled:
                controller.enable_motors()
            if not controller.limit_switches.home_all(controller):
                raise RuntimeError("Не удалось откалибровать каретку по концевикам.")
        self.player_turn()

    def player_turn(self):
        if not self.finish_if_over():
            message = ("Ваш ход. Выберите фигуру и клетку назначения." if self.simulation else
                       "Ваш ход. Сделайте ход на доске и подтвердите его. Для взятия сначала снимите фигуру соперника и подтвердите снятие.")
            self.publish("player", message)

    def finish_if_over(self):
        outcome = self.board.outcome()
        if outcome is None:
            return False
        if outcome.winner is None:
            message = "Партия окончена. Ничья."
        else:
            message = "Мат. Вы победили!" if outcome.winner == chess.WHITE else "Мат. Бот победил."
        self.publish("over", message)
        return True

    def record(self, move):
        self.history.append(self.board.san(move))
        self.board.push(move)

    def confirm_player(self):
        observed = self.read_squares()
        previous = occupancy(self.board)
        legal_moves = list(self.board.legal_moves)
        if self.pending_capture is None:
            removed = previous - observed
            if len(removed) == 1 and observed <= previous:
                square = next(iter(removed))
                if any(captured_square(self.board, move) == square for move in legal_moves):
                    self.pending_capture = square
                    self.publish("player_capture", f"Фигура снята с {chess.square_name(square)}. Выполните взятие и подтвердите ход.")
                    return

        candidates = [move for move in legal_moves
                      if captured_square(self.board, move) == self.pending_capture
                      and occupancy_after(self.board, move) == observed]
        if not candidates:
            if self.pending_capture is not None and observed == previous:
                self.pending_capture = None
                self.player_turn()
                return
            raise GameActionError("Положение на доске не совпадает с допустимым ходом. Проверьте расстановку и подтвердите снова.")

        if candidates[0].promotion:
            self.player_promotions = {chess.piece_symbol(move.promotion): move for move in candidates}
            self.publish("player_promotion", "Выберите фигуру для превращения пешки и замените её на доске.")
            return
        self.finish_player_move(candidates[0])

    def finish_player_move(self, move):
        self.pending_capture = None
        self.player_promotions = {}
        self.record(move)
        if self.finish_if_over():
            return

        self.publish("busy", "Бот обдумывает ход.")
        self.bot_move = choose_bot_move(self.board, self.difficulty)
        if self.simulation:
            self.finish_bot_move()
            return

        capture = captured_square(self.board, self.bot_move)
        if capture is not None:
            self.publish("bot_capture", f"Уберите свою фигуру с клетки {chess.square_name(capture)} и подтвердите.")
            return
        self.move_bot("bot_ready")

    def move_bot(self, waiting_phase):
        capture = captured_square(self.board, self.bot_move)
        expected = occupancy(self.board) - {capture}
        try:
            self.require_squares(expected, "Проверьте расстановку перед ходом бота")
        except GameActionError as exc:
            self.publish(waiting_phase, str(exc))
            return
        self.publish("busy", "Каретка выполняет ход бота.")
        execute_board_move(self.mover, self.board, self.bot_move)
        self.verify_bot_move()

    def verify_bot_move(self):
        expected = occupancy_after(self.board, self.bot_move)
        try:
            self.require_squares(expected, "Проверьте положение фигур после хода бота")
        except GameActionError as exc:
            self.publish("bot_verify", str(exc))
            return
        if self.bot_move.promotion:
            piece = PROMOTIONS[chess.piece_symbol(self.bot_move.promotion)]
            square = chess.square_name(self.bot_move.to_square)
            self.publish("bot_promotion", f"Замените пешку бота на {square} на {piece} и подтвердите.")
        else:
            self.finish_bot_move()

    def finish_bot_move(self):
        self.record(self.bot_move)
        self.bot_move = None
        self.player_turn()

    def advance(self, phase, data):
        if phase == "setup":
            self.setup()
        elif phase == "player" and self.simulation:
            try:
                move = self.board.parse_uci(data.get("move", ""))
            except (ValueError, TypeError):
                raise GameActionError("Недопустимый ход.") from None
            if not move:
                raise GameActionError("Недопустимый ход.")
            self.finish_player_move(move)
        elif phase in ("player", "player_capture"):
            self.confirm_player()
        elif phase == "player_promotion":
            move = self.player_promotions.get(data.get("promotion"))
            if move is None:
                raise GameActionError("Выберите фигуру для превращения пешки.")
            self.require_squares(occupancy_after(self.board, move), "Проверьте положение фигур")
            self.finish_player_move(move)
        elif phase in ("bot_capture", "bot_ready"):
            self.move_bot(phase)
        elif phase == "bot_verify":
            self.verify_bot_move()
        elif phase == "bot_promotion":
            self.require_squares(occupancy_after(self.board, self.bot_move), "Проверьте положение фигур")
            self.finish_bot_move()

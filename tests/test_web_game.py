import math
import threading

import chess
import pytest

import web_dashboard
from src.coordinates import square_to_xy
from src.game_motion import execute_board_move
from src.web_bot import DIFFICULTIES, choose_bot_move
from src.web_game import WebChessGame


def test_web_game_accepts_web_moves_in_simulation(monkeypatch):
    state = web_dashboard.DashboardState()
    state.running = False
    monkeypatch.setattr(web_dashboard, "state", state)
    monkeypatch.setattr("src.web_game.choose_bot_move", lambda board, difficulty: board.parse_uci("e7e5"))
    app = web_dashboard.create_app(mock_mcp=True, dry_run=True)

    with app.test_client() as client:
        page = client.get("/game")
        assert page.status_code == 200
        assert page.data.count(b'data-square=') == 64
        for difficulty in DIFFICULTIES:
            assert client.post("/api/game/start", json={"difficulty": difficulty}).status_code == 202
            state.game.worker.join(timeout=2)
            assert client.get("/api/game").json["phase"] == "player"
            assert client.post("/api/motor/jog").status_code == 409
            assert client.post("/api/game/advance", json={"revision": 0, "move": "e2e4"}).status_code == 202
            state.game.worker.join(timeout=2)
            game = client.get("/api/game").json
            assert game["history"] == ["e4", "e5"]
            assert game["pieces"]["e4"] == "P"
            assert game["pieces"]["e5"] == "p"
            assert client.post("/api/game/advance", json={"revision": 0, "move": "g1f3"}).status_code == 409
            assert client.post("/api/game/end").json == {"phase": "idle"}


@pytest.mark.parametrize("difficulty", DIFFICULTIES)
def test_each_bot_level_makes_a_legal_move(difficulty):
    board = chess.Board()
    original = board.fen()
    assert choose_bot_move(board, difficulty) in board.legal_moves
    assert board.fen() == original


def test_physical_player_and_bot_captures_wait_for_manual_removal(monkeypatch):
    game = WebChessGame("easy", object(), lambda: set(observed))
    observed = set(game.board.piece_map())
    game.publish("player", "")
    moves = iter(["d7d5", "d8d5"])
    executed = []

    monkeypatch.setattr("src.web_game.choose_bot_move", lambda board, difficulty: board.parse_uci(next(moves)))

    def execute(mover, board, move):
        executed.append(move.uci())
        observed.remove(move.from_square)
        observed.add(move.to_square)

    monkeypatch.setattr("src.web_game.execute_board_move", execute)

    observed.remove(chess.E2)
    observed.add(chess.E4)
    game.advance("player", {})
    assert game.view["history"] == ["e4", "d5"]

    observed.remove(chess.D5)
    game.advance("player", {})
    assert game.view["phase"] == "player_capture"
    assert game.view["revision"] == 2
    observed.remove(chess.E4)
    observed.add(chess.D5)
    game.advance("player_capture", {})
    assert game.view["phase"] == "bot_capture"
    assert executed == ["d7d5"]
    assert game.view["history"] == ["e4", "d5", "exd5"]

    game.advance("bot_capture", {})
    assert game.view["phase"] == "bot_capture"
    assert executed == ["d7d5"]
    observed.remove(chess.D5)
    game.advance("bot_capture", {})
    assert game.view["phase"] == "player"
    assert executed == ["d7d5", "d8d5"]
    assert game.view["history"] == ["e4", "d5", "exd5", "Qxd5"]


@pytest.mark.parametrize("clearance_mm", [5.0, 8.0])
def test_knight_route_offsets_nearby_pieces_and_restores_them(monkeypatch, clearance_mm):
    monkeypatch.setattr("config.KNIGHT_CLEARANCE_MM", clearance_mm)
    board = chess.Board()
    calls = []

    class Mover:
        def transfer_between_coords(self, source, waypoints):
            calls.append((source, waypoints))

    execute_board_move(Mover(), board, chess.Move.from_uci("b1c3"))

    centers = {square_to_xy(name) for name in ("c1", "b2", "c2")}
    shifts = calls[:len(centers)]
    assert {source for source, _ in shifts} == centers
    seam_x = (square_to_xy("b1")[0] + square_to_xy("c3")[0]) / 2
    for (x, y), ((shift_x, shift_y),) in shifts:
        assert math.hypot(x - shift_x, y - shift_y) == pytest.approx(clearance_mm)
        assert abs(shift_x - seam_x) > abs(x - seam_x)
    assert calls[len(centers)][0] == square_to_xy("b1")
    assert calls[len(centers)][1][-1] == square_to_xy("c3")
    assert calls[len(centers) + 1:] == [
        (shifted, (source,)) for source, (shifted,) in reversed(shifts)
    ]


def test_bot_waits_for_captured_en_passant_pawn(monkeypatch):
    game = WebChessGame("easy", object(), lambda: set(observed))
    game.board = chess.Board("4k3/8/8/8/3pP3/8/8/4K3 b - e3 0 1")
    observed = set(game.board.piece_map())
    game.bot_move = game.board.parse_uci("d4e3")
    calls = []

    def execute(mover, board, move):
        calls.append(move)
        observed.remove(chess.D4)
        observed.add(chess.E3)

    monkeypatch.setattr("src.web_game.execute_board_move", execute)
    game.advance("bot_capture", {})
    assert not calls
    assert "e4" in game.view["message"]
    observed.remove(chess.E4)
    game.advance("bot_capture", {})
    assert game.view["phase"] == "player"
    assert game.view["history"] == ["dxe3"]


def test_physical_promotion_requires_confirmation():
    game = WebChessGame("easy", object(), lambda: set(observed))
    game.board = chess.Board("4k3/P7/8/8/8/8/8/4K3 w - - 0 1")
    observed = {chess.E1, chess.E8, chess.A8}

    game.advance("player", {})
    assert game.view["phase"] == "player_promotion"
    assert game.view["history"] == []
    game.advance("player_promotion", {"promotion": "n"})
    assert game.view["pieces"]["a8"] == "N"
    assert game.view["phase"] == "over"


def test_castling_rook_uses_seam_around_the_king():
    board = chess.Board("4k3/8/8/8/8/8/8/4K2R w K - 0 1")
    calls = []

    class Mover:
        def transfer_between_coords(self, source, waypoints):
            calls.append((source, waypoints))

    execute_board_move(Mover(), board, board.parse_uci("e1g1"))

    king_center = square_to_xy("g1")
    assert calls[0] == (square_to_xy("e1"), (king_center,))
    assert calls[1][0] == king_center
    assert calls[1][1][0][1] == pytest.approx(king_center[1] - 5)
    assert calls[2][0] == square_to_xy("h1")
    assert calls[2][1][-1] == square_to_xy("f1")
    assert calls[3] == (calls[1][1][0], (king_center,))


def test_black_castling_uses_the_inside_seam_when_the_outer_seam_is_above_zero():
    board = chess.Board("4k2r/8/8/8/8/8/8/4K3 b k - 0 1")
    calls = []

    class Mover:
        def transfer_between_coords(self, source, waypoints):
            calls.append((source, waypoints))

    execute_board_move(Mover(), board, board.parse_uci("e8g8"))

    rook_source, waypoints = calls[2]
    assert rook_source == square_to_xy("h8")
    assert waypoints[:2] == ((314.0, 28.0), (246.0, 28.0))
    assert waypoints[-1] == square_to_xy("f8")
    assert all(y >= 0 for source, path in calls for _, y in (source, *path))


def test_dashboard_knight_test_checks_placement_and_excludes_other_motion(monkeypatch):
    from src.corexy_wave import MockWaveController

    state = web_dashboard.DashboardState()
    monkeypatch.setattr(web_dashboard, "state", state)
    state.wave_controller = MockWaveController()
    observed = {"d4", "a1"}
    state.matrix = type("Matrix", (), {"get_active_squares": lambda self: sorted(observed)})()
    started = threading.Event()
    finish = threading.Event()

    def execute(mover, move, occupied, clearance):
        assert mover.controller.motors_enabled
        assert move.uci() == "d4e6"
        assert clearance == 7.5
        assert {chess.square_name(square) for square in occupied} == {"d4", "e4", "d5", "e5", "d6"}
        started.set()
        assert finish.wait(timeout=3)
        observed.remove("d4")
        observed.add("e6")

    monkeypatch.setattr(web_dashboard, "execute_knight_move", execute)

    with web_dashboard.app.test_client() as client:
        page = client.get("/test/knight").get_data(as_text=True)
        for square, marker in (("d4", "source"), ("e6", "target"), ("e4", "blocker"),
                               ("d5", "blocker"), ("e5", "blocker"), ("d6", "blocker")):
            assert f'data-square="{square}" data-marker="{marker}"' in page
        assert client.post("/api/test/knight", json={"clearance_mm": 17}).status_code == 400
        result = client.post("/api/test/knight")
        assert result.status_code == 409 and "a1" in result.json["message"]
        assert not state.wave_controller.motors_enabled

        observed.clear()
        observed.update(web_dashboard.KNIGHT_TEST_SETUP)
        assert client.post("/api/test/knight", json={"clearance_mm": 7.5}).status_code == 202
        try:
            assert started.wait(timeout=2)
            assert client.get("/api/test/knight").json["phase"] == "running"
            for url in ("/api/test/knight", "/api/motor/jog", "/api/motor/homing", "/api/motor/power", "/api/magnet"):
                assert client.post(url).status_code == 409
            assert client.post("/api/game/start", json={"difficulty": "medium"}).status_code == 409
        finally:
            finish.set()
            state.knight_test_worker.join(timeout=3)
        assert client.get("/api/test/knight").json["phase"] == "done"


def test_web_physical_game_waits_for_setup_then_homes_and_reads_player_move(monkeypatch):
    from src.corexy_wave import MockWaveController

    state = web_dashboard.DashboardState()
    monkeypatch.setattr(web_dashboard, "state", state)
    observed = set()
    homed = []
    moved = []
    controller = MockWaveController()
    controller.limit_switches.dry_run = False

    class Matrix:
        def get_active_squares(self):
            return [chess.square_name(square) for square in observed]

    def home(device):
        assert device.motors_enabled
        homed.append(device)
        return True

    def move_bot(mover, board, move):
        moved.append(move)
        observed.remove(chess.E7)
        observed.add(chess.E5)

    state.matrix = Matrix()
    state.wave_controller = controller
    state.limit_switches = controller.limit_switches
    monkeypatch.setattr(controller.limit_switches, "home_all", home)
    monkeypatch.setattr("src.web_game.choose_bot_move", lambda board, difficulty: board.parse_uci("e7e5"))
    monkeypatch.setattr("src.web_game.execute_board_move", move_bot)

    with web_dashboard.app.test_client() as client:
        assert client.post("/api/game/start", json={"difficulty": "medium"}).status_code == 202
        state.game.worker.join(timeout=2)
        assert client.get("/api/game").json["phase"] == "setup"
        assert not homed

        observed.update(chess.Board().piece_map())
        assert client.post("/api/game/advance", json={"revision": 0}).status_code == 202
        state.game.worker.join(timeout=2)
        assert client.get("/api/game").json["phase"] == "player"
        assert homed == [controller]

        observed.remove(chess.E2)
        observed.add(chess.E4)
        assert client.post("/api/game/advance", json={"revision": 0}).status_code == 202
        state.game.worker.join(timeout=2)
        assert moved == [chess.Move.from_uci("e7e5")]
        assert client.get("/api/game").json["history"] == ["e4", "e5"]

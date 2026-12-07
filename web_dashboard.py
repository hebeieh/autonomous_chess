#!/usr/bin/env python3
"""
Веб-интерфейс реального времени для тестирования матрицы 64 герконов (MCP23017),
концевых выключателей V-156-1C25 и драйверов шаговых двигателей DRV8825.

Запуск:
    python3 web_dashboard.py                      # Аппаратный режим на Raspberry Pi
    python3 web_dashboard.py --mock-mcp --dry-run # Режим эмуляции на ПК (без оборудования)
"""

import argparse
import json
import logging
import math
import os
import sys
import threading
import time
from typing import Dict, List, Optional, Set

import chess
from flask import Flask, Response, jsonify, render_template, request

import config
from src.coordinates import square_to_xy
from src.corexy_wave import BaseWaveController, MockWaveController, create_wave_controller
from src.game_motion import (
    KNIGHT_TEST_BLOCKERS, KNIGHT_TEST_MOVE, MAX_KNIGHT_CLEARANCE_MM,
    execute_knight_move, validate_knight_clearance,
)
from src.limit_switches import LimitSwitchController
from src.mcp23017_matrix import CHESS_FILES, CHESS_RANKS, MCP23017ReedMatrix, ReedDebouncer
from src.piece_mover import PieceMover
from src.web_bot import DIFFICULTIES
from src.web_game import GameActionError, WebChessGame


# Отключаем лишний шум логов Werkzeug
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

app = Flask(__name__, template_folder="templates", static_folder="static")

KNIGHT_TEST_START = chess.square_name(KNIGHT_TEST_MOVE.from_square)
KNIGHT_TEST_END = chess.square_name(KNIGHT_TEST_MOVE.to_square)
KNIGHT_TEST_SETUP = frozenset((*KNIGHT_TEST_BLOCKERS, KNIGHT_TEST_START))
KNIGHT_TEST_RESULT = frozenset((*KNIGHT_TEST_BLOCKERS, KNIGHT_TEST_END))
REED_SCAN_INTERVAL_S = 0.05

# Глобальное состояние
class DashboardState:
    def __init__(self):
        self.matrix: Optional[MCP23017ReedMatrix] = None
        self.wave_controller: Optional[BaseWaveController] = None
        self.limit_switches: Optional[LimitSwitchController] = None
        
        self.mock_mcp: bool = False
        self.dry_run: bool = False
        
        self.lock = threading.Lock()
        self.matrix_lock = threading.Lock()
        self.game: Optional[WebChessGame] = None
        self.game_simulation = False
        self.active_squares: List[str] = []
        self.active_set: Set[str] = set()
        self.limit_states: Dict[str, bool] = {"x": False, "y": False}
        self.last_update_ts: float = time.time()
        self.scan_hz: float = 0.0
        self.motors_enabled: bool = False
        self.magnet_active: bool = False
        
        # Позиция
        self.x_mm: float = 0.0
        self.y_mm: float = 0.0
        self.position_known: bool = True
        self.homing_in_progress: bool = False
        self.knight_test = {"phase": "idle"}
        self.knight_test_worker: Optional[threading.Thread] = None
        
        # Слушатели SSE
        self.subscribers = []
        self.running = True

    def motion_conflict(self):
        if self.knight_test["phase"] == "running":
            return "Выполняется проверка коня."
        if self.homing_in_progress:
            return "Выполняется поиск нуля."
        return None


state = DashboardState()


def read_matrix():
    with state.matrix_lock:
        return state.matrix.get_active_squares()


class UnstableReedRead(ValueError):
    """Матрица не дала устойчивой расстановки для автоматического действия."""


def read_stable_matrix():
    required = max(1, config.MCP23017.debounce_scans)
    previous = set(read_matrix())
    if required == 1:
        return previous

    matches = 1
    changing = set()
    for _ in range(2 * required):
        time.sleep(REED_SCAN_INTERVAL_S)
        observed = set(read_matrix())
        if observed == previous:
            matches += 1
            if matches >= required:
                return observed
        else:
            changing.update(previous ^ observed)
            matches = 1
        previous = observed

    squares = ", ".join(square.upper() for square in sorted(changing))
    raise UnstableReedRead(f"Нестабильный сигнал герконов на клетках {squares}. Повторите проверку.")


def background_matrix_scanner(poll_interval: float = REED_SCAN_INTERVAL_S):
    """Фоновый поток непрерывного сканирования матрицы герконов."""
    count_cycles = 0
    start_time = time.time()
    debouncer = ReedDebouncer(config.MCP23017.debounce_scans)
    
    while state.running:
        t0 = time.time()
        try:
            if state.matrix:
                raw_active = read_matrix()
                raw_limits = state.limit_switches.get_states() if state.limit_switches else {"x": False, "y": False}
                new_set = set(raw_active) if state.mock_mcp else debouncer.update(raw_active)
                with state.lock:
                    if new_set != state.active_set:
                        state.active_set = new_set
                        state.active_squares = sorted(list(new_set))
                        state.last_update_ts = time.time()
                    state.limit_states = raw_limits
                    
                    count_cycles += 1
                    elapsed = time.time() - start_time
                    if elapsed >= 1.0:
                        state.scan_hz = count_cycles / elapsed
                        count_cycles = 0
                        start_time = time.time()
        except Exception as e:
            debouncer.reset_pending()
            print(f"[Scanner] Ошибка опроса матрицы: {e}")
            time.sleep(0.5)

        spent = time.time() - t0
        time.sleep(max(0.01, poll_interval - spent))


@app.route("/")
def index():
    """Главная страница дашборда."""
    calibration_x, calibration_y = square_to_xy("a8")
    return render_template(
        "index.html",
        files=CHESS_FILES,
        ranks=list(reversed(CHESS_RANKS)),
        mock_mcp=state.mock_mcp,
        dry_run=state.dry_run,
        calibration_x=calibration_x,
        calibration_y=calibration_y,
        jog_script_version=os.stat(os.path.join(app.static_folder, "app.js")).st_mtime_ns,
    )


@app.route("/game")
def game_page():
    return render_template("game.html", files=CHESS_FILES, ranks=reversed(CHESS_RANKS),
                           simulation=state.game_simulation)


@app.get("/test/knight")
def knight_test_page():
    return render_template(
        "knight_test.html", files=CHESS_FILES, ranks=reversed(CHESS_RANKS),
        source=KNIGHT_TEST_START, target=KNIGHT_TEST_END, blockers=KNIGHT_TEST_BLOCKERS,
        clearance=config.KNIGHT_CLEARANCE_MM, max_clearance=MAX_KNIGHT_CLEARANCE_MM,
        simulation=state.game_simulation,
    )


def knight_test_mismatch(expected, observed):
    details = []
    if expected - observed:
        details.append("пустые клетки " + ", ".join(sorted(expected - observed)))
    if observed - expected:
        details.append("лишние фигуры на " + ", ".join(sorted(observed - expected)))
    return "; ".join(details)


def run_knight_test(controller, clearance, simulation):
    mover = PieceMover(controller)
    result = {"phase": "done", "message": "Конь перемещён, соседние фигуры возвращены. "
                                          "Проверьте выравнивание фигур по центрам клеток."}
    try:
        if not controller.motors_enabled:
            controller.enable_motors()
        occupied = {chess.parse_square(square) for square in KNIGHT_TEST_SETUP}
        execute_knight_move(mover, KNIGHT_TEST_MOVE, occupied, clearance)
        if not simulation:
            mismatch = knight_test_mismatch(KNIGHT_TEST_RESULT, read_stable_matrix())
            if mismatch:
                result = {"phase": "mismatch", "message": "Датчики обнаружили расхождение после проверки. " + mismatch}
    except UnstableReedRead as exc:
        result = {"phase": "mismatch", "message": f"Ход выполнен. {exc} Проверьте расстановку визуально."}
    except Exception as exc:
        app.logger.exception("Knight movement test failed")
        try:
            controller.set_electromagnet(False)
        except Exception:
            app.logger.exception("Failed to turn off the test electromagnet")
        result = {"phase": "error", "message": f"Проверка прервана. {exc} Восстановите расстановку и выполните поиск нуля."}
    finally:
        with state.lock:
            state.x_mm, state.y_mm = controller.current_x, controller.current_y
            state.motors_enabled = controller.motors_enabled
            state.magnet_active = controller.magnet_active
            if result["phase"] == "error":
                state.position_known = False
            state.knight_test = result


@app.get("/api/test/knight")
def knight_test_status():
    with state.lock:
        return jsonify(state.knight_test)


@app.post("/api/test/knight")
def knight_test_start():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(message="Некорректные параметры проверки."), 400
    try:
        clearance = float(data.get("clearance_mm", config.KNIGHT_CLEARANCE_MM))
        validate_knight_clearance(clearance)
    except (TypeError, ValueError):
        return jsonify(message=f"Укажите отступ от 1 до {MAX_KNIGHT_CLEARANCE_MM:g} мм."), 400

    with state.lock:
        if state.game:
            return jsonify(message="Завершите партию перед проверкой коня."), 409
        if conflict := state.motion_conflict():
            return jsonify(message=conflict), 409
        controller = state.wave_controller
        simulation = state.game_simulation
        if controller is None or state.matrix is None or (not simulation and (state.mock_mcp or state.dry_run)):
            return jsonify(message="Для проверки нужны приводы и матрица герконов. "
                                   "Для эмуляции запустите с --mock-mcp --dry-run."), 503
        if not state.position_known:
            return jsonify(message="Выполните поиск нуля в панели диагностики."), 409
        if controller.magnet_active:
            return jsonify(message="Отключите электромагнит в панели диагностики."), 409

        if not simulation:
            try:
                observed = read_stable_matrix()
            except UnstableReedRead as exc:
                return jsonify(message=str(exc)), 409
            except Exception:
                app.logger.exception("Knight test could not read the reed matrix")
                return jsonify(message="Не удалось опросить матрицу герконов."), 503
            mismatch = knight_test_mismatch(KNIGHT_TEST_SETUP, observed)
            if mismatch:
                return jsonify(message="Расстановка отличается от схемы. " + mismatch), 409

        state.knight_test = {"phase": "running", "message": "Каретка выполняет проверку. Дождитесь её остановки."}
        state.knight_test_worker = threading.Thread(target=run_knight_test,
                                                   args=(controller, clearance, simulation), daemon=True)
        state.knight_test_worker.start()
        return jsonify(state.knight_test), 202


@app.get("/api/game")
def game_status():
    with state.lock:
        return jsonify(state.game.view if state.game else {"phase": "idle"})


def run_game_action(game, phase, data):
    controller = game.mover.controller
    try:
        game.advance(phase, data)
    except GameActionError as exc:
        game.publish(phase, str(exc))
    except Exception as exc:
        app.logger.exception("Web game action failed")
        if not game.simulation:
            try:
                try:
                    controller.set_electromagnet(False)
                finally:
                    controller.disable_motors()
            except Exception:
                app.logger.exception("Failed to power down game hardware")
        with state.lock:
            state.position_known = False
        game.publish("fault", f"Партия остановлена. {exc} Восстановите расстановку и начните новую партию.")
    finally:
        with state.lock:
            state.x_mm, state.y_mm = controller.current_x, controller.current_y
            state.motors_enabled = controller.motors_enabled
            state.magnet_active = controller.magnet_active
            if not game.simulation and phase == "setup" and game.view["phase"] == "player":
                state.position_known = True


def start_game_action(game, phase, data):
    game.publish("busy", "Проверка доски.")
    game.worker = threading.Thread(target=run_game_action, args=(game, phase, data), daemon=True)
    game.worker.start()
    return jsonify(game.view), 202


@app.post("/api/game/start")
def game_start():
    data = request.get_json(silent=True)
    difficulty = data.get("difficulty") if isinstance(data, dict) else None
    if difficulty not in DIFFICULTIES:
        return jsonify(message="Выберите уровень сложности."), 400
    with state.lock:
        if state.motion_conflict() or (state.game and state.game.worker.is_alive()):
            return jsonify(message="Дождитесь окончания текущего действия."), 409
        controller = state.wave_controller
        if controller is None or state.matrix is None or (
            not state.game_simulation and (
                state.dry_run or state.mock_mcp or state.limit_switches is None or state.limit_switches.dry_run
            )
        ):
            return jsonify(message="Для игры нужны моторы, концевики и матрица герконов. "
                                   "Для эмуляции запустите с --mock-mcp --dry-run."), 503

        def read_squares():
            try:
                return {chess.parse_square(square) for square in read_stable_matrix()}
            except UnstableReedRead as exc:
                raise GameActionError(str(exc)) from exc

        read_board = None if state.game_simulation else read_squares
        state.game = WebChessGame(difficulty, PieceMover(controller), read_board)
        return start_game_action(state.game, "setup", {})


@app.post("/api/game/advance")
def game_advance():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or any(not isinstance(data.get(key, ""), str) for key in ("move", "promotion")):
        return jsonify(message="Некорректные данные хода."), 400
    with state.lock:
        game = state.game
        if game is None or game.worker.is_alive():
            return jsonify(message="Действие сейчас недоступно."), 409
        phase = game.view["phase"]
        if (phase in ("busy", "over", "fault") or data.get("revision") != game.view["revision"]
                or data.get("phase", phase) != phase):
            return jsonify(message="Состояние партии изменилось."), 409
        return start_game_action(game, phase, data)


@app.post("/api/game/end")
def game_end():
    with state.lock:
        if state.game and state.game.worker.is_alive():
            return jsonify(message="Дождитесь окончания текущего действия."), 409
        state.game = None
        return jsonify(phase="idle")


@app.route("/api/status")
def api_status():
    """Текущий статус оборудования в формате JSON."""
    with state.lock:
        return jsonify({
            "status": "ok",
            "active_squares": state.active_squares,
            "active_count": len(state.active_squares),
            "scan_hz": round(state.scan_hz, 1),
            "last_update": round(time.time() - state.last_update_ts, 1),
            "mock_mcp": state.mock_mcp,
            "dry_run": state.dry_run,
            "motors_enabled": state.motors_enabled,
            "magnet_active": state.magnet_active,
            "limit_switches": dict(state.limit_states),
            "position_known": state.position_known,
            "position": {
                "x_mm": round(state.x_mm, 2),
                "y_mm": round(state.y_mm, 2)
            }
        })


@app.route("/api/stream")
def api_stream():
    """Server-Sent Events (SSE) поток состояния матрицы и контроллера."""
    def event_stream():
        last_sent_squares = None
        last_sent_x = None
        last_sent_y = None
        last_sent_magnet = None
        last_sent_power = None
        last_sent_limits = None
        last_sent_position_known = None
        last_heartbeat = time.time()
        
        while state.running:
            now = time.time()
            with state.lock:
                current_squares = list(state.active_squares)
                cur_x = round(state.x_mm, 2)
                cur_y = round(state.y_mm, 2)
                cur_magnet = state.magnet_active
                cur_power = state.motors_enabled
                cur_limits = dict(state.limit_states)
                position_known = state.position_known
                scan_hz = round(state.scan_hz, 1)

            changed = (
                current_squares != last_sent_squares or
                cur_x != last_sent_x or
                cur_y != last_sent_y or
                cur_magnet != last_sent_magnet or
                cur_power != last_sent_power or
                cur_limits != last_sent_limits or
                position_known != last_sent_position_known or
                (now - last_heartbeat > 0.5)
            )

            if changed:
                payload = {
                    "active_squares": current_squares,
                    "active_count": len(current_squares),
                    "scan_hz": scan_hz,
                    "motors_enabled": cur_power,
                    "magnet_active": cur_magnet,
                    "limit_switches": cur_limits,
                    "position_known": position_known,
                    "position": {"x": cur_x, "y": cur_y},
                    "timestamp": now
                }
                yield f"data: {json.dumps(payload)}\n\n"
                last_sent_squares = current_squares
                last_sent_x = cur_x
                last_sent_y = cur_y
                last_sent_magnet = cur_magnet
                last_sent_power = cur_power
                last_sent_limits = cur_limits
                last_sent_position_known = position_known
                last_heartbeat = now

            time.sleep(0.04)  # ~25 Гц частота обновления для плавного отклика UI

    return Response(
        event_stream(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive"
        }
    )


@app.route("/api/motor/jog", methods=["POST"])
def api_jog():
    """Шаговое перемещение от верхнего левого нуля: +X вправо, +Y вниз."""
    data = request.get_json(silent=True) or {}
    dx = float(data.get("dx", 0.0))
    dy = float(data.get("dy", 0.0))
    default_spd = getattr(config, "DEFAULT_TEST_SPEED_MM_S", 25.0)
    speed = float(data.get("speed", default_spd))
    return move_dashboard_carriage(speed, dx=dx, dy=dy)


@app.post("/api/motor/test-a8")
def api_test_a8():
    """Переместить каретку к измеренному центру A8 для проверки калибровки."""
    return move_dashboard_carriage(config.DEFAULT_TEST_SPEED_MM_S, target=square_to_xy("a8"))


@app.post("/api/motor/pickup-a8")
def api_pickup_a8():
    """Включить электромагнит после перемещения каретки к центру A8."""
    return move_dashboard_carriage(config.DEFAULT_TEST_SPEED_MM_S, target=square_to_xy("a8"),
                                   engage_magnet=True)


def move_dashboard_carriage(speed, *, dx=0.0, dy=0.0, target=None, engage_magnet=False):
    with state.lock:
        if state.game:
            return jsonify(status="error", message="Завершите партию для ручного управления."), 409
        if conflict := state.motion_conflict():
            return jsonify(status="error", message=conflict), 409
        if not state.position_known:
            return jsonify({"status": "error", "message": "Позиция неизвестна. Выполните поиск нуля."}), 409

        controller = state.wave_controller
        if controller is None:
            return jsonify(status="error", message="Контроллер движения недоступен."), 503

        if target is None:
            new_x = controller.current_x + dx
            new_y = controller.current_y + dy
        else:
            if controller.magnet_active:
                return jsonify(status="error", message="Отключите электромагнит перед перемещением к A8."), 409
            new_x, new_y = target
            dx = new_x - controller.current_x
            dy = new_y - controller.current_y

        # Проверка программных концевиков
        if not (0.0 <= new_x <= config.MAX_X_MM and 0.0 <= new_y <= config.MAX_Y_MM):
            return jsonify({
                "status": "error",
                "message": f"Выход за габариты! Цель: X={new_x:.1f}, Y={new_y:.1f}. Пределы: [0..{config.MAX_X_MM}, 0..{config.MAX_Y_MM}]"
            }), 400

        try:
            if not controller.motors_enabled:
                controller.enable_motors()
                state.motors_enabled = True

            controller.move_cartesian(dx, dy, speed)
        except Exception as e:
            state.position_known = False
            return jsonify({"status": "error", "message": str(e)}), 500

        state.x_mm, state.y_mm = controller.current_x, controller.current_y
        if not (math.isclose(state.x_mm, new_x, abs_tol=1e-8) and
                math.isclose(state.y_mm, new_y, abs_tol=1e-8)):
            state.position_known = False
            return jsonify(status="error", message="Контроллер не выполнил перемещение. Выполните поиск нуля."), 409

        position = {"x": round(state.x_mm, 2), "y": round(state.y_mm, 2)}
        if engage_magnet:
            try:
                controller.set_electromagnet(True)
            except Exception as e:
                return jsonify(status="error", message=str(e)), 500
            state.magnet_active = controller.magnet_active
            return jsonify(status="ok", position=position, magnet_active=state.magnet_active)
        return jsonify(status="ok", position=position)


@app.route("/api/motor/homing", methods=["POST"])
def api_homing():
    """Запуск поиска нуля по концевикам X/Y."""
    with state.lock:
        if state.game:
            return jsonify(status="error", message="Завершите партию для ручного управления."), 409
        if conflict := state.motion_conflict():
            return jsonify(status="error", message=conflict), 409

        controller = state.wave_controller
        switches = state.limit_switches
        dry_run = state.dry_run
        if controller is None or switches is None or switches.dry_run != dry_run:
            return jsonify({"status": "error", "message": "Контроллер или концевики недоступны."}), 503

        state.homing_in_progress = True
        state.position_known = False

    try:
        if not controller.motors_enabled:
            controller.enable_motors()
        with state.lock:
            state.motors_enabled = controller.motors_enabled

        if not switches.home_all(controller):
            return jsonify({
                "status": "error",
                "message": "Поиск нуля прерван: концевик не сработал или не отпустился."
            }), 500

        with state.lock:
            state.x_mm = controller.current_x
            state.y_mm = controller.current_y
            state.position_known = True
            position = {"x": state.x_mm, "y": state.y_mm}

        mode = " (эмуляция)" if dry_run else ""
        return jsonify({
            "status": "ok",
            "message": f"Поиск нуля по концевикам X/Y завершён{mode}.",
            "position": position,
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        with state.lock:
            state.homing_in_progress = False


@app.route("/api/motor/power", methods=["POST"])
def api_motor_power():
    """Включение/выключение питания обмоток шаговых двигателей."""
    data = request.get_json(silent=True) or {}
    with state.lock:
        if state.game:
            return jsonify(status="error", message="Завершите партию для ручного управления."), 409
        if conflict := state.motion_conflict():
            return jsonify(status="error", message=conflict), 409

        target_state = data.get("state")
        if target_state is None:
            # Переключение тумблера
            target_state = not state.motors_enabled

        try:
            if state.wave_controller:
                if target_state:
                    state.wave_controller.enable_motors()
                else:
                    state.wave_controller.disable_motors()
            state.motors_enabled = bool(target_state)
            if not state.dry_run and not state.motors_enabled:
                state.position_known = False
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500

    return jsonify({
        "status": "ok",
        "motors_enabled": state.motors_enabled
    })


@app.route("/api/magnet", methods=["POST"])
def api_magnet():
    """Включение/выключение электромагнита захвата фигур."""
    data = request.get_json(silent=True) or {}
    with state.lock:
        if state.game:
            return jsonify(status="error", message="Завершите партию для ручного управления."), 409
        if conflict := state.motion_conflict():
            return jsonify(status="error", message=conflict), 409
        target_state = data.get("state")
        if target_state is None:
            target_state = not state.magnet_active

        try:
            if state.wave_controller:
                state.wave_controller.set_electromagnet(bool(target_state))
            state.magnet_active = bool(target_state)
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500

    return jsonify({
        "status": "ok",
        "magnet_active": state.magnet_active
    })


@app.route("/api/mock/toggle", methods=["POST"])
def api_mock_toggle():
    """Переключение состояния клетки в режиме эмуляции (по клику на доску)."""
    if not state.mock_mcp:
        return jsonify({"status": "error", "message": "Работает только в режиме --mock-mcp"}), 400

    data = request.get_json(silent=True) or {}
    sq = str(data.get("square", "")).lower().strip()
    if not sq:
        return jsonify({"status": "error", "message": "Не указана клетка (square)"}), 400

    with state.lock:
        is_active = sq in state.active_set
        new_active = not is_active
        if state.matrix:
            state.matrix.set_mock_square(sq, new_active)
        if new_active:
            state.active_set.add(sq)
        else:
            state.active_set.discard(sq)
        state.active_squares = sorted(list(state.active_set))
        state.last_update_ts = time.time()

    return jsonify({
        "status": "ok",
        "square": sq,
        "active": new_active,
        "active_squares": state.active_squares
    })


@app.route("/api/mock/reset", methods=["POST"])
def api_mock_reset():
    """Сброс/расстановка стартовой позиции в режиме эмуляции."""
    if not state.mock_mcp:
        return jsonify({"status": "error", "message": "Работает только в режиме --mock-mcp"}), 400

    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "clear")  # "clear" или "standard"

    with state.lock:
        if state.matrix:
            state.matrix._mock_active_squares.clear()
            if mode == "standard":
                # Стандартная расстановка 32 фигур (ряды 1, 2, 7, 8)
                for r in ["1", "2", "7", "8"]:
                    for f in CHESS_FILES:
                        state.matrix.set_mock_square(f"{f}{r}", True)

        state.active_squares = state.matrix.get_active_squares() if state.matrix else []
        state.active_set = set(state.active_squares)
        state.last_update_ts = time.time()

    return jsonify({
        "status": "ok",
        "mode": mode,
        "active_count": len(state.active_squares),
        "active_squares": state.active_squares
    })


def create_app(mock_mcp: bool = False, dry_run: bool = False):
    """Инициализация приложения и оборудования."""
    state.mock_mcp = mock_mcp
    state.game_simulation = mock_mcp and dry_run

    # Инициализация матрицы MCP23017
    try:
        state.matrix = MCP23017ReedMatrix(
            bus_num=getattr(config, "MCP23017_I2C_BUS", 1),
            address=getattr(config, "MCP23017_I2C_ADDRESS", 0x20),
            mock=mock_mcp
        )
    except Exception as e:
        print(f"[Dashboard] Ошибка связи с MCP23017: {e}")
        print("[Dashboard] АВТОМАТИЧЕСКИЙ переход в режим эмуляции матрицы (--mock-mcp)!")
        state.mock_mcp = True
        state.matrix = MCP23017ReedMatrix(mock=True)

    # В режиме mock добавим начальные фигуры e2, d2 для наглядности
    if state.mock_mcp:
        state.matrix.set_mock_square("e2", True)
        state.matrix.set_mock_square("d2", True)
        state.active_squares = state.matrix.get_active_squares()
        state.active_set = set(state.active_squares)

    # Инициализация контроллера CoreXY
    state.wave_controller = create_wave_controller(dry_run=dry_run)
    state.dry_run = isinstance(state.wave_controller, MockWaveController)
    state.motors_enabled = state.wave_controller.motors_enabled
    state.x_mm = state.wave_controller.current_x
    state.y_mm = state.wave_controller.current_y
    state.position_known = state.dry_run

    # Инициализация механических концевиков V-156-1C25 (GPIO 16 / GPIO 26)
    state.limit_switches = state.wave_controller.limit_switches

    # Запуск фонового потока опроса матрицы
    scanner_thread = threading.Thread(target=background_matrix_scanner, daemon=True)
    scanner_thread.start()

    return app


def main():
    parser = argparse.ArgumentParser(description="Веб-дашборд тестирования герконовой матрицы, концевиков и DRV8825")
    parser.add_argument("--mock-mcp", action="store_true", help="Эмуляция матрицы MCP23017 без физического чипа I2C")
    parser.add_argument("--dry-run", action="store_true", help="Эмуляция моторов без физического подключения pigpio")
    parser.add_argument("--host", default="0.0.0.0", help="Хост для запуска (по умолчанию 0.0.0.0)")
    parser.add_argument("--port", type=int, default=5000, help="Порт веб-сервера (по умолчанию 5000)")
    args = parser.parse_args()

    app_instance = create_app(mock_mcp=args.mock_mcp, dry_run=args.dry_run)

    print("\n" + "=" * 65)
    print("  АВТОНОМНЫЕ ШАХМАТЫ: ВЕБ-ПАНЕЛЬ ТЕСТИРОВАНИЯ МАТРИЦЫ И DRV8825")
    print("=" * 65)
    print(f"  Веб-интерфейс запущен на:  http://localhost:{args.port}")
    print(f"  Партия с ботом:            http://localhost:{args.port}/game")
    print(f"  В локальной сети:           http://0.0.0.0:{args.port} (или IP Raspberry Pi)")
    print(f"  Матрица MCP23017:           {'ЭМУЛЯЦИЯ' if state.mock_mcp else 'АППАРАТНАЯ (I2C-1, 0x20)'}")
    print(f"  Драйверы DRV8825:           {'ЭМУЛЯЦИЯ' if state.dry_run else 'АППАРАТНЫЕ (pigpio DMA)'}")
    print(f"  Концевики V-156-1C25:       GPIO {config.LIMIT_SWITCH_X_PIN} (X), GPIO {config.LIMIT_SWITCH_Y_PIN} (Y)")
    print("=" * 65 + "\n")

    try:
        app_instance.run(host=args.host, port=args.port, threaded=True)
    except KeyboardInterrupt:
        print("\nОстановка сервера...")
    finally:
        state.running = False
        if state.game:
            state.game.worker.join()
        if state.knight_test_worker:
            state.knight_test_worker.join()
        if state.matrix:
            with state.matrix_lock:
                state.matrix.close()
        if state.wave_controller:
            state.wave_controller.cleanup()


if __name__ == "__main__":
    main()

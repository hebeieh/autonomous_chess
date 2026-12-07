"""
Тесты драйвера матрицы MCP23017, концевых выключателей V-156-1C25, DRV8825 и веб-интерфейса Flask.
"""

import json
import subprocess
import sys
import pytest
from src.corexy_wave import BaseWaveController, MockWaveController
from src.limit_switches import LimitSwitchController
from src.mcp23017_matrix import MCP23017ReedMatrix, CHESS_FILES, CHESS_RANKS, REG_GPIOA, REG_GPIOB, ReedDebouncer
from test_motors import CoreXYController
from web_dashboard import create_app, state
import config
import test_limit_switches as limit_switch_cli
import web_dashboard


# ==============================================================================
# 1. Тесты MCP23017ReedMatrix
# ==============================================================================
def test_mcp23017_mock_initialization():
    matrix = MCP23017ReedMatrix(mock=True)
    assert matrix.mock is True
    # По умолчанию матрица пуста
    assert matrix.get_active_squares() == []
    matrix.close()


def test_mcp23017_mapping_and_toggle():
    matrix = MCP23017ReedMatrix(mock=True)
    matrix.set_mock_square("e4", True)
    matrix.set_mock_square("d5", True)

    active = matrix.get_active_squares()
    assert "e4" in active
    assert "d5" in active
    assert len(active) == 2

    # Проверка полного словаря 64 клеток
    full_scan = matrix.scan()
    assert len(full_scan) == 64
    assert full_scan["e4"] is True
    assert full_scan["d5"] is True
    assert full_scan["a1"] is False
    assert full_scan["h8"] is False

    # Снятие фигуры
    matrix.set_mock_square("e4", False)
    assert "e4" not in matrix.get_active_squares()
    assert len(matrix.get_active_squares()) == 1
    matrix.close()


def test_chess_files_and_ranks_structure():
    assert len(CHESS_FILES) == 8
    assert CHESS_FILES == ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h']
    assert len(CHESS_RANKS) == 8
    assert CHESS_RANKS == ['1', '2', '3', '4', '5', '6', '7', '8']


def test_mcp23017_hardware_columns_run_from_h_to_a(monkeypatch):
    class DiagonalBus:
        row_mask = 0xFF

        def write_byte_data(self, address, register, value):
            assert register == REG_GPIOA
            self.row_mask = value

        def read_byte_data(self, address, register):
            assert register == REG_GPIOB
            # При активном GPA0 замкнут GPB0, при GPA1 замкнут GPB1 и т. д.
            return self.row_mask

    bus = DiagonalBus()

    def init_bus(matrix):
        matrix.bus = bus

    monkeypatch.setattr(MCP23017ReedMatrix, "_init_hardware", init_bus)
    matrix = MCP23017ReedMatrix()

    assert matrix.get_active_squares() == ["h1", "g2", "f3", "e4", "d5", "c6", "b7", "a8"]
    assert bus.row_mask == 0xFF


def test_reed_debounce_filters_h5_while_accepting_a_stable_piece():
    reed = ReedDebouncer(scans=3)
    assert reed.update({"h5", "e4"}) == set()
    assert reed.update({"e4"}) == set()
    assert reed.update({"h5", "e4"}) == {"e4"}
    assert reed.update({"h5", "e4"}) == {"e4"}
    assert reed.update({"h5", "e4"}) == {"h5", "e4"}
    assert reed.update({"e4"}) == {"h5", "e4"}
    assert reed.update({"e4"}) == {"h5", "e4"}
    assert reed.update({"e4"}) == {"e4"}


def test_confirmation_uses_fresh_stable_scans(monkeypatch):
    monkeypatch.setattr(web_dashboard, "REED_SCAN_INTERVAL_S", 0)
    frames = iter([{"h5", "e4"}, {"e4"}, {"e4"}, {"e4"}])
    monkeypatch.setattr(web_dashboard, "read_matrix", lambda: next(frames))
    assert web_dashboard.read_stable_matrix() == {"e4"}

    frames = iter([{"h5"}, set()] * 4)
    with pytest.raises(web_dashboard.UnstableReedRead, match="H5"):
        web_dashboard.read_stable_matrix()


# ==============================================================================
# 2. Тесты защиты по концевикам в MockWaveController и src/main.py
# ==============================================================================
def test_wave_controller_limit_guard_blocks_negative_only():
    ctrl = MockWaveController()
    ctrl.current_x = 10.0
    ctrl.current_y = 10.0

    # Имитация сработавшего концевика X=0
    ctrl.limit_switches.set_mock_state("x", True)
    ctrl.move_cartesian(-5.0, 0.0, 20.0)
    assert ctrl.current_x == 10.0  # Блокировано

    # Положительный отъезд (в сторону от концевика) разрешен
    ctrl.move_cartesian(5.0, 0.0, 20.0)
    assert ctrl.current_x == 15.0


def test_motor_cli_reverses_x_motor_directions_without_changing_y(monkeypatch):
    controller = CoreXYController(dry_run=True, soft_limits=False)
    monkeypatch.setattr(controller, "_step_pulse", lambda **kwargs: None)
    left = config.MOTOR_LEFT.dir_pin
    right = config.MOTOR_RIGHT.dir_pin

    for dx, dy, expected in [(1.0, 0.0, (0, 0)), (-1.0, 0.0, (1, 1)), (0.0, 1.0, (1, 0))]:
        controller.move_cartesian(dx, dy, 5.0)
        assert (controller.pi.read(left), controller.pi.read(right)) == expected

    assert (controller.pos_x, controller.pos_y) == (0.0, 1.0)


def test_switch_cli_hardware_failure_has_no_simulated_success(monkeypatch, capsys):
    def unavailable():
        raise ConnectionError("pigpiod unavailable")

    monkeypatch.setattr(limit_switch_cli, "PigpioWaveController", unavailable)
    monkeypatch.setattr(sys, "argv", ["test_limit_switches.py", "--home"])

    assert limit_switch_cli.main() == 1
    output = capsys.readouterr()
    assert "pigpiod unavailable" in output.err
    assert "завершена" not in output.out


def test_main_dry_run_auto_homing_and_skip_home():
    res_auto = subprocess.run(
        [sys.executable, "src/main.py", "--dry-run", "--no-stockfish", "--max-moves", "2"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[HOMING] Калибровка нуля (0, 0) по концевикам V-156-1C25" in res_auto.stdout
    assert "[Homing] Ось X обнулена (0.0 мм)." in res_auto.stdout
    assert "[Homing] Ось Y обнулена (0.0 мм)." in res_auto.stdout

    res_skip = subprocess.run(
        [sys.executable, "src/main.py", "--dry-run", "--no-stockfish", "--max-moves", "2", "--skip-home"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Пропущен (--skip-home)" in res_skip.stdout
    assert "[HOMING] Калибровка нуля" not in res_skip.stdout


# ==============================================================================
# 3. Тесты Flask Web Dashboard API
# ==============================================================================
@pytest.fixture
def client():
    app = create_app(mock_mcp=True, dry_run=True)
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client


def test_web_index_page(client):
    response = client.get("/")
    assert response.status_code == 200
    html = response.data.decode("utf-8")
    assert "Autonomous Chess Dashboard" in html
    assert 'data-square="e4"' in html
    assert 'data-square="a1"' in html
    assert 'data-square="h8"' in html
    assert 'src="/static/app.js?v=' in html
    assert "Проверить A8 (76, 11 мм)" in html
    assert "Включить электромагнит на A8" in html


def test_web_status_endpoint(client):
    response = client.get("/api/status")
    assert response.status_code == 200
    data = json.loads(response.data)
    assert data["status"] == "ok"
    assert "active_squares" in data
    assert "position" in data
    assert "limit_switches" in data
    assert data["limit_switches"] == {"x": False, "y": False}
    assert data["mock_mcp"] is True
    assert data["dry_run"] is True


def test_web_hardware_position_stays_unknown_until_homing(monkeypatch):
    dashboard = web_dashboard.DashboardState()
    dashboard.running = False
    monkeypatch.setattr(web_dashboard, "state", dashboard)
    monkeypatch.setattr(web_dashboard, "create_wave_controller", lambda dry_run: BaseWaveController())
    app = create_app(mock_mcp=True)

    with app.test_client() as hardware_client:
        assert hardware_client.get("/api/status").json["position_known"] is False
        assert hardware_client.post("/api/motor/jog", json={"dy": 10}).status_code == 409
        assert hardware_client.post("/api/motor/test-a8").status_code == 409


def test_web_jog_endpoint(client):
    # Начальный сброс в (0, 0)
    client.post("/api/motor/homing")

    # Перемещение на +10 мм по X и +20 мм по Y
    response = client.post("/api/motor/jog", json={"dx": 10.0, "dy": 20.0, "speed": 40.0})
    assert response.status_code == 200
    data = json.loads(response.data)
    assert data["status"] == "ok"
    assert data["position"]["x"] == 10.0
    assert data["position"]["y"] == 20.0

    # Проверка защиты от выхода за пределы (отрицательные координаты)
    resp_invalid = client.post("/api/motor/jog", json={"dx": -50.0, "dy": 0.0})
    assert resp_invalid.status_code == 400
    err_data = json.loads(resp_invalid.data)
    assert "Выход за габариты" in err_data["message"]

    # Движение вверх от положительной Y возвращает каретку к верхней границе.
    assert client.post("/api/motor/jog", json={"dy": -20}).json["position"] == {"x": 10.0, "y": 0.0}
    assert client.post("/api/motor/jog", json={"dy": -1}).status_code == 400


def test_web_jog_preserves_position_when_limit_blocks_move(client):
    assert client.post("/api/motor/homing").status_code == 200
    assert client.post("/api/motor/jog", json={"dy": 34}).status_code == 200

    switches = state.wave_controller.limit_switches
    switches.set_mock_state("y", True)
    try:
        assert client.post("/api/motor/jog", json={"dy": -34}).status_code == 409
        status = client.get("/api/status").json
        assert status["position"] == {"x_mm": 0.0, "y_mm": 34.0}
        assert status["position_known"] is False
    finally:
        switches.set_mock_state("y", False)


def test_web_a8_calibration_move_is_absolute_and_requires_magnet_off(client):
    assert client.post("/api/motor/homing").status_code == 200
    assert client.post("/api/motor/jog", json={"dx": 10, "dy": 20}).status_code == 200
    assert client.post("/api/magnet", json={"state": True}).status_code == 200
    assert client.post("/api/motor/test-a8").status_code == 409
    assert client.post("/api/magnet", json={"state": False}).status_code == 200

    response = client.post("/api/motor/test-a8")
    assert response.status_code == 200
    assert response.json["position"] == {"x": 76.0, "y": 11.0}
    assert (state.wave_controller.current_x, state.wave_controller.current_y) == (76.0, 11.0)


def test_web_a8_pickup_enables_magnet_at_destination(client, monkeypatch):
    assert client.post("/api/motor/homing").status_code == 200
    controller = state.wave_controller
    set_electromagnet = controller.set_electromagnet
    activations = []

    def record_magnet(active):
        if active:
            activations.append((controller.current_x, controller.current_y))
        set_electromagnet(active)

    monkeypatch.setattr(controller, "set_electromagnet", record_magnet)

    response = client.post("/api/motor/pickup-a8")
    assert response.status_code == 200
    assert response.json["position"] == {"x": 76.0, "y": 11.0}
    assert response.json["magnet_active"] is True
    assert activations == [(76.0, 11.0)]
    assert client.get("/api/status").json["magnet_active"] is True
    assert client.post("/api/magnet", json={"state": False}).status_code == 200


def test_web_a8_pickup_keeps_magnet_off_when_motion_is_blocked(client):
    assert client.post("/api/motor/homing").status_code == 200
    assert client.post("/api/motor/jog", json={"dx": 100, "dy": 20}).status_code == 200
    switches = state.wave_controller.limit_switches
    switches.set_mock_state("x", True)
    try:
        assert client.post("/api/motor/pickup-a8").status_code == 409
        assert state.wave_controller.magnet_active is False
        assert client.get("/api/status").json["magnet_active"] is False
    finally:
        switches.set_mock_state("x", False)


def test_web_magnet_endpoint(client):
    # Включение электромагнита
    resp1 = client.post("/api/magnet", json={"state": True})
    assert resp1.status_code == 200
    data1 = json.loads(resp1.data)
    assert data1["magnet_active"] is True

    # Переключение тумблера без указания state
    resp2 = client.post("/api/magnet", json={})
    assert resp2.status_code == 200
    data2 = json.loads(resp2.data)
    assert data2["magnet_active"] is False


def test_web_power_endpoint(client):
    resp = client.post("/api/motor/power", json={"state": True})
    assert resp.status_code == 200
    assert json.loads(resp.data)["motors_enabled"] is True

    resp_off = client.post("/api/motor/power", json={"state": False})
    assert resp_off.status_code == 200
    assert json.loads(resp_off.data)["motors_enabled"] is False


def test_web_mock_toggle_and_reset(client):
    # Сброс матрицы
    client.post("/api/mock/reset", json={"mode": "clear"})
    status = json.loads(client.get("/api/status").data)
    assert status["active_count"] == 0

    # Переключение клетки e4
    resp_toggle = client.post("/api/mock/toggle", json={"square": "e4"})
    assert resp_toggle.status_code == 200
    data_toggle = json.loads(resp_toggle.data)
    assert data_toggle["square"] == "e4"
    assert data_toggle["active"] is True
    assert "e4" in data_toggle["active_squares"]

    # Расстановка стандартной позиции (32 фигуры)
    resp_std = client.post("/api/mock/reset", json={"mode": "standard"})
    assert resp_std.status_code == 200
    data_std = json.loads(resp_std.data)
    assert data_std["active_count"] == 32
    assert "e1" in data_std["active_squares"]
    assert "e8" in data_std["active_squares"]
    assert "e4" not in data_std["active_squares"]


def test_web_homing_endpoint(client):
    resp = client.post("/api/motor/homing")
    assert resp.status_code == 200
    data = json.loads(resp.data)
    assert data["status"] == "ok"
    assert data["position"]["x"] == 0.0
    assert data["position"]["y"] == 0.0
    assert "эмуляция" in data["message"]


@pytest.mark.parametrize("x_switch", ["working", "stuck_pressed", "stuck_after_hit", "missing"])
def test_web_homing_uses_physical_switches(monkeypatch, x_switch):
    dashboard = web_dashboard.DashboardState()
    monkeypatch.setattr(web_dashboard, "state", dashboard)

    controller = MockWaveController()
    switches = controller.limit_switches
    switches.dry_run = False
    dashboard.wave_controller = controller
    dashboard.limit_switches = switches
    dashboard.x_mm = controller.current_x = 2.0
    dashboard.y_mm = controller.current_y = 3.0
    physical = {"x": 2.0, "y": 3.0}
    moves = []

    def read_switch(axis):
        if axis == "x" and x_switch == "missing":
            return False
        if axis == "x" and x_switch == "stuck_pressed":
            return True
        if axis == "x" and x_switch == "stuck_after_hit" and any(dx > 0 for dx, _ in moves):
            return True
        return physical[axis] <= 0.0

    def move(dx, dy, speed):
        assert controller.motors_enabled
        physical["x"] += dx
        physical["y"] += dy
        controller.current_x += dx
        controller.current_y += dy
        moves.append((dx, dy))

    monkeypatch.setattr(switches, "is_triggered", read_switch)
    monkeypatch.setattr(controller, "move_cartesian", move)

    with web_dashboard.app.test_client() as hardware_client:
        response = hardware_client.post("/api/motor/homing")
        status = hardware_client.get("/api/status").get_json()

        if x_switch == "working":
            assert response.status_code == 200
            assert response.get_json()["position"] == {"x": 0.0, "y": 0.0}
            assert status["position_known"] is True
            assert physical == {"x": config.HOMING_BACKOFF_MM, "y": config.HOMING_BACKOFF_MM}
            first_y_move = next(i for i, (_, dy) in enumerate(moves) if dy)
            assert moves[first_y_move - 1] == (config.HOMING_BACKOFF_MM, 0.0)
        else:
            assert response.status_code == 500
            assert status["position_known"] is False
            assert status["position"] == {"x_mm": 2.0, "y_mm": 3.0}
            assert all(dy == 0.0 for _, dy in moves)
            assert hardware_client.post("/api/motor/jog", json={"dx": 1}).status_code == 409

    assert controller.limit_guard_enabled is True
    assert dashboard.homing_in_progress is False


# ==============================================================================
# 4. Тесты механических концевых выключателей V-156-1C25 (X и Y)
# ==============================================================================
def test_limit_switches_pullup_and_reading():
    class SpyPi:
        def __init__(self):
            self.connected = True
            self.modes = {}
            self.puds = {}
            self.glitch = {}
            self.levels = {
                config.LIMIT_SWITCH_X_PIN: 1,
                config.LIMIT_SWITCH_Y_PIN: 1,
            }

        def set_mode(self, pin, mode):
            self.modes[pin] = mode

        def set_pull_up_down(self, pin, pud):
            self.puds[pin] = pud

        def set_glitch_filter(self, pin, steady):
            self.glitch[pin] = steady

        def read(self, pin):
            return self.levels[pin]

    pi = SpyPi()
    switches = LimitSwitchController(pi=pi, dry_run=False)
    assert pi.glitch[config.LIMIT_SWITCH_X_PIN] == 5000
    assert pi.glitch[config.LIMIT_SWITCH_Y_PIN] == 5000
    assert switches.get_states() == {"x": False, "y": False}

    # Замыкание NO-контакта X на GND (LOW = 0)
    pi.levels[config.LIMIT_SWITCH_X_PIN] = 0
    assert switches.is_x_triggered() is True
    assert switches.is_y_triggered() is False

    # Замыкание Y
    pi.levels[config.LIMIT_SWITCH_Y_PIN] = 0
    assert switches.get_states() == {"x": True, "y": True}


def test_limit_switches_homing_and_backoff():
    ctrl = MockWaveController()
    ctrl.current_x = 120.0
    ctrl.current_y = 85.0

    switches = LimitSwitchController(dry_run=True)
    ok = switches.home_all(ctrl, speed_mm_s=20.0, backoff_mm=5.0)
    assert ok is True
    assert ctrl.current_x == 0.0
    assert ctrl.current_y == 0.0

    # Проверка таймаута при отключенной авто-имитации касания
    ok_fail = switches.home_axis("x", ctrl, max_travel_mm=3.0, mock_hit_distance_mm=None)
    assert ok_fail is False


def test_corexy_controller_has_limit_switches():
    ctrl = CoreXYController(dry_run=True, soft_limits=True)
    try:
        assert hasattr(ctrl, "limit_switches")
        ctrl.pos_x = 40.0
        ctrl.pos_y = 30.0
        ok = ctrl.limit_switches.home_all(ctrl)
        assert ok is True
        assert ctrl.pos_x == 0.0
        assert ctrl.pos_y == 0.0
        assert ctrl.soft_limits is True
    finally:
        ctrl.cleanup()


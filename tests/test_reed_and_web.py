"""
Тесты драйвера матрицы MCP23017, драйвера TMC2209 и веб-интерфейса Flask.
"""

import json
import pytest
from src.corexy_wave import MockWaveController
from src.limit_switches import LimitSwitchController
from src.mcp23017_matrix import MCP23017ReedMatrix, CHESS_FILES, CHESS_RANKS
from src.tmc2209_driver import calc_crc, SensorlessHomingHelper, TMC2209Manager
from test_motors import CoreXYController
from test_tmc2209 import TMC2209CLITester
from web_dashboard import create_app, state
import config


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


# ==============================================================================
# 2. Тесты TMC2209 (CRC8 и Homing)
# ==============================================================================
def test_tmc2209_crc_calculation():
    # Проверка CRC8 на базовых тестовых байтах
    # Полином TMC: x^8 + x^2 + x^1 + x^0
    data = bytes([0x05, 0x00, 0x80, 0x00, 0x00, 0x00, 0x00])
    crc = calc_crc(data)
    assert isinstance(crc, int)
    assert 0 <= crc <= 255


def test_tmc2209_homing_helper_dry_run():
    helper = SensorlessHomingHelper(pi=None, dry_run=True)
    assert helper.use_uart is False
    assert helper.manager.left_uart is None
    assert helper.manager.right_uart is None
    res_x = helper.home_axis("X")
    assert res_x is True
    res_y = helper.home_axis("Y")
    assert res_y is True

    with pytest.raises(ValueError):
        helper.home_axis("Z")


def test_tmc2209_manager_skips_uart_by_default():
    class SpyPi:
        def __init__(self):
            self.modes = []
            self.wave_calls = 0

        def set_mode(self, pin, mode):
            self.modes.append((pin, mode))

        def wave_clear(self):
            self.wave_calls += 1

        def wave_add_serial(self, *args, **kwargs):
            self.wave_calls += 1

        def read(self, pin):
            return 0

    spy_pi = SpyPi()
    mgr = TMC2209Manager(pi=spy_pi, dry_run=False)
    assert mgr.use_uart is False
    assert mgr.left_uart is None
    assert mgr.right_uart is None
    assert spy_pi.wave_calls == 0
    touched_pins = {pin for pin, _ in spy_pi.modes}
    assert config.MOTOR_LEFT.uart_pin not in touched_pins
    assert config.MOTOR_RIGHT.uart_pin not in touched_pins


def test_tmc2209_cli_tester_no_uart():
    tester = TMC2209CLITester(dry_run=True)
    assert tester.use_uart is False
    assert tester.tmc_manager.left_uart is None
    assert tester.tmc_manager.right_uart is None

    # Тест переключения питания
    assert tester.controller.motors_enabled is False
    tester.toggle_power()
    assert tester.controller.motors_enabled is True
    tester.toggle_power()
    assert tester.controller.motors_enabled is False

    # Тест одиночного мотора (должен вернуть каретку в 0, 0)
    tester.test_single_motor("left", distance_mm=20.0)
    assert round(tester.controller.current_x, 2) == 0.0
    assert round(tester.controller.current_y, 2) == 0.0
    tester.controller.cleanup()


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


"""
Файл конфигурации аппаратной части и параметров поля автономной шахматной доски.
Драйверы шаговых двигателей: DRV8825 (1/16 микрошаг).
Концевые выключатели: 2x V-156-1C25 (X=0, Y=0).
Матрица герконов: MCP23017 (I2C 0x20).
"""

from dataclasses import dataclass
from typing import Optional


@dataclass
class StepperPinConfig:
    """Конфигурация пинов шагового привода DRV8825."""
    step_pin: int
    dir_pin: int
    enable_pin: int
    invert_dir: bool = False


# ==========================================
# 1. Распиновка GPIO (BCM нумерация выводов)
# ==========================================

# Левый шаговый мотор (Left / Motor A / X-диагональ)
# Расположен в нижнем левом углу стола
MOTOR_LEFT = StepperPinConfig(
    step_pin=17,    # Pin 11: STEP Purple
    dir_pin=27,     # Pin 13: DIR Blue
    enable_pin=22,  # Pin 15: ENABLE Gray
    invert_dir=False,
)

# Правый шаговый мотор (Right / Motor B / Y-диагональ)
# Расположен в нижнем правом углу стола
MOTOR_RIGHT = StepperPinConfig(
    step_pin=23,    # Pin 16: STEP Purple
    dir_pin=24,     # Pin 18: DIR Blue
    enable_pin=25,  # Pin 22: ENABLE Gray
    invert_dir=False,
)

# Управление затвором транзистора IRLZ44N для электромагнита
ELECTROMAGNET_PIN = 18  # Pin 12: PWM0 / GPIO

# Логика работы пина Enable для DRV8825:
# 0 (LOW) = драйвер включен (мотор под током)
# 1 (HIGH) = драйвер выключен (обмотки обесточены)
DRV8825_ENABLE_ACTIVE_STATE = 0

# Механические концевые выключатели V-156-1C25 (X=0, Y=0)
# Схема подключения (NO + внутренняя подтяжка PULL_UP):
#   Контакт COM -> GND (Pin 34 / Pin 39)
#   Контакт NO  -> GPIO пин RPi (при нажатии замыкается на GND = LOW / 0)
LIMIT_SWITCH_X_PIN = 16       # Pin 36: Концевик оси X (левый упор, X=0)
LIMIT_SWITCH_Y_PIN = 26       # Pin 37: Концевик оси Y (верхний упор, Y=0)
LIMIT_SWITCH_ACTIVE_STATE = 0 # 0 = LOW при срабатывании (схема NO); 1 = HIGH (схема NC)
HOMING_SPEED_MM_S = 20.0      # Скорость движения при поиске нуля (мм/с)
HOMING_BACKOFF_MM = 5.0       # Отъезд от сработавшего концевика после касания (мм)


# ==========================================
# 2. Модуль расширения портов MCP23017 (I2C)
#    для матрицы 64 герконов шахматного поля
# ==========================================

@dataclass
class MCP23017Config:
    """Конфигурация микросхемы MCP23017 на шине I2C."""
    i2c_bus: int = 1                     # Номер шины I2C (/dev/i2c-1)
    i2c_address: int = 0x20              # Базовый адрес I2C (A0=GND, A1=GND, A2=GND)
    sda_pin: int = 2                     # Pin 3:  I2C SDA
    scl_pin: int = 3                     # Pin 5:  I2C SCL
    interrupt_pin: Optional[int] = 6     # Pin 31: Прерывание INTA/B (Active LOW)
    matrix_rows: int = 8                 # Port A (GPA0..GPA7) — строки 8x8 матрицы (выходы)
    matrix_cols: int = 8                 # Port B (GPB0..GPB7) — столбцы 8x8 матрицы (входы с pull-up)
    pullup_enabled: bool = True          # Включение внутренних подтягивающих резисторов (GPPU)
    debounce_scans: int = 3              # Одинаковые измерения перед сменой состояния геркона


MCP23017 = MCP23017Config()


# ==========================================
# 3. Кинематика CoreXY и механические параметры
# ==========================================

# Знак оси X в координатах приводов. В координатах доски +X направлен вправо.
COREXY_X_DIRECTION = -1

# Шаговые двигатели NEMA 17 (1.8° на шаг -> 200 шагов/оборот)
STEPS_PER_REV = 200

# Микрошаг драйверов DRV8825 (M0=LOW, M1=LOW, M2=HIGH -> 1/16)
MICROSTEPPING = 16

# Шкив GT2: 20 зубьев, шаг зуба 2.0 мм -> 40.0 мм за один полный оборот
PULLEY_TEETH = 20
BELT_PITCH_MM = 2.0
MM_PER_REV = PULLEY_TEETH * BELT_PITCH_MM  # 40.0 мм

# Количество микрошагов на 1 мм линейного перемещения:
# (200 * 16) / 40.0 = 80.0 шагов/мм
STEPS_PER_MM = (STEPS_PER_REV * MICROSTEPPING) / MM_PER_REV  # 80.0

# Скорость перемещения по умолчанию для тестовых режимов (мм/с)
DEFAULT_TEST_SPEED_MM_S = 25.0

# Минимальная ширина импульса STEP в микросекундах (DRV8825 требует мин. 1.9 мкс)
STEP_PULSE_DURATION_US = 5


# ==========================================
# 4. Геометрия шахматного поля и рабочей зоны
# ==========================================

# Размер одной клетки поля (мм)
SQUARE_SIZE_MM = 34.0

# Отступ соседних фигур от траектории коня. Фигуры остаются в своих клетках.
KNIGHT_CLEARANCE_MM = 11.0

# Разметка сетки:
# По горизонтали: 12 клеток (2 кладбище слева + 8 шахматная доска A-H + 2 кладбище справа)
GRID_COLS = 12
# По вертикали: 8 клеток (линии 1-8)
GRID_ROWS = 8

GRID_WIDTH_MM = GRID_COLS * SQUARE_SIZE_MM   # 12 * 34 = 408.0 мм
GRID_HEIGHT_MM = GRID_ROWS * SQUARE_SIZE_MM  # 8 * 34 = 272.0 мм

# Полная зона перемещения каретки механики (мм)
# X: от левого края до правого (0 -> 420 мм)
# Y: от верхнего края до нижнего (0 -> 360 мм)
WORK_AREA_X_MM = 420.0
WORK_AREA_Y_MM = 360.0
MAX_X_MM = WORK_AREA_X_MM
MAX_Y_MM = WORK_AREA_Y_MM
DEFAULT_SPEED_MM_S = DEFAULT_TEST_SPEED_MM_S

# Измеренный центр A8 относительно нуля каретки после поиска концевиков.
A8_CENTER_X_MM = 76.0
A8_CENTER_Y_MM = 11.0

# A8 находится в третьей колонке и первой строке полной сетки.
OFFSET_X_MM = A8_CENTER_X_MM - 2.5 * SQUARE_SIZE_MM
OFFSET_Y_MM = A8_CENTER_Y_MM - 0.5 * SQUARE_SIZE_MM

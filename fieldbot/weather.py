from dataclasses import dataclass
from decimal import Decimal
from statistics import mean

@dataclass(frozen=True)
class Hour:
    hour: int
    temperature: float
    wind: float
    gust: float
    rain: float
    snow_water: float  # mm water equivalent per hour, never snow depth
    thunder: bool = False

@dataclass(frozen=True)
class Decision:
    working: bool
    late: bool
    reasons: tuple[str, ...]
    warnings: tuple[str, ...]

def evaluate(hours: list[Hour]) -> Decision:
    by_hour = {x.hour: x for x in hours}
    if len(by_hour) != len(hours) or not set(range(6, 18)).issubset(by_hour):
        raise ValueError('Неполный или неоднозначный почасовой прогноз')
    work = [by_hour[h] for h in range(9, 18)]
    values = [v for x in hours for v in (x.temperature,x.wind,x.gust,x.rain,x.snow_water)]
    import math
    if not all(math.isfinite(v) for v in values):
        raise ValueError('Некорректный прогноз')
    if any(min(x.wind,x.gust,x.rain,x.snow_water)<0 for x in hours):
        raise ValueError('Отрицательные осадки или ветер')
    morning = sum(Decimal(str(by_hour[h].rain)) for h in range(6,12))
    afternoon = sum(Decimal(str(by_hour[h].rain)) for h in range(12,18))
    reasons = []
    t = mean(x.temperature for x in work)
    if t <= -10: reasons.append('Средняя температура ≤−10 °C')
    if t >= 35: reasons.append('Средняя температура ≥35 °C')
    if mean(x.wind for x in work) >= 10: reasons.append('Средний ветер ≥10 м/с')
    if max(x.gust for x in work) >= 10: reasons.append('Порывы ≥10 м/с')
    if mean(x.snow_water for x in work) >= 2: reasons.append('Средний снегопад ≥2 мм/ч')
    if morning >= 5: reasons.append('Утренний дождь ≥5 мм')
    if afternoon >= Decimal('0.1'): reasons.append('Дневной дождь ≥0,1 мм')
    return Decision(not reasons, not reasons and morning >= Decimal('0.1'),tuple(reasons),
                    ('Возможна гроза',) if any(x.thunder for x in work) else ())

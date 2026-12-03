from dataclasses import dataclass
from enum import IntEnum

import numpy as np


class Sweep(IntEnum):
    AUTO = 0
    NORMAL = 1
    SINGLE = 2
    FREE = 3


class TriggerKind(IntEnum):
    RISING = 0
    FALLING = 1
    EITHER = 2
    ENTER_WINDOW = 3
    EXIT_WINDOW = 4
    POSITIVE_WIDTH = 5
    NEGATIVE_WIDTH = 6
    RUNT = 7


@dataclass(frozen=True)
class Trigger:
    sweep: Sweep = Sweep.AUTO
    kind: TriggerKind = TriggerKind.RISING
    source: int = 0
    level: float = 0.0
    upper: float = 0.4
    hysteresis: float = 0.01
    pulse_min_ms: float = 0.1
    pulse_max_ms: float = 10
    holdoff_ms: float = 0
    pretrigger: int = 25
    arm: int = 0

    def __post_init__(self):
        if (self.sweep not in Sweep.__members__.values() or self.kind not in TriggerKind.__members__.values() or
                self.source not in (0, 1) or not -1 <= self.level <= 1 or not -1 <= self.upper <= 1 or
                not 0 <= self.hysteresis <= 0.25 or not 0.02 <= self.pulse_min_ms <= self.pulse_max_ms <= 1000 or
                not 0 <= self.holdoff_ms <= 1000 or not 0 <= self.pretrigger <= 90 or not 0 <= self.arm <= 65535):
            raise ValueError('触发参数超出范围')
        if self.kind in (TriggerKind.ENTER_WINDOW, TriggerKind.EXIT_WINDOW, TriggerKind.RUNT):
            if self.upper - self.level < max(0.001, self.hysteresis):
                raise ValueError('触发上限应高于下限，并留出迟滞带')

    def pre_columns(self, columns):
        return round(columns * self.pretrigger / 100)


def _schmitt(values, level, half_hysteresis, previous):
    # Propagate the most recent sample outside the dead band. Zero means the
    # acquired data has yet to establish either state.
    state = np.where(values >= level + half_hysteresis, 1,
                     np.where(values <= level - half_hysteresis, -1, 0))
    index = np.maximum.accumulate(np.where(state, np.arange(1, len(state) + 1), 0))
    return np.concatenate(([previous], state))[index]


class TriggerDetector:
    def __init__(self, config, rate):
        self.config = config
        self.lower = self.upper = 0
        self.width_min = round(rate * config.pulse_min_ms / 1000)
        self.width_max = round(rate * config.pulse_max_ms / 1000)
        self.pulse = None
        self.above_runt = False

    def events(self, data, start):
        config = self.config
        kind = config.kind
        half_hysteresis = config.hysteresis / 2
        lower = _schmitt(data, config.level, half_hysteresis, self.lower)
        last = np.concatenate(([self.lower], lower[:-1]))
        rising = (last == -1) & (lower == 1)
        falling = (last == 1) & (lower == -1)
        self.lower = lower[-1]
        if kind == TriggerKind.RISING:
            return np.flatnonzero(rising) + start
        if kind == TriggerKind.FALLING:
            return np.flatnonzero(falling) + start
        if kind == TriggerKind.EITHER:
            return np.flatnonzero(rising | falling) + start
        if kind in (TriggerKind.POSITIVE_WIDTH, TriggerKind.NEGATIVE_WIDTH):
            begins = rising if kind == TriggerKind.POSITIVE_WIDTH else falling
            return self._pulses(begins, rising | falling, start)

        upper = _schmitt(data, config.upper, half_hysteresis, self.upper)
        prior_upper = np.concatenate(([self.upper], upper[:-1]))
        self.upper = upper[-1]
        if kind in (TriggerKind.ENTER_WINDOW, TriggerKind.EXIT_WINDOW):
            inside = (lower == 1) & (upper == -1)
            prior_inside = (last == 1) & (prior_upper == -1)
            known = (last != 0) & (prior_upper != 0)
            events = inside if kind == TriggerKind.ENTER_WINDOW else prior_inside
            return np.flatnonzero(known & events & (inside != prior_inside)) + start

        events = []
        for index in np.flatnonzero(rising | falling | ((prior_upper != 1) & (upper == 1))):
            if rising[index]:
                self.pulse, self.above_runt = start + index, False
            if upper[index] == 1:
                self.above_runt = True
            if falling[index] and self.pulse is not None:
                width = start + index - self.pulse
                if not self.above_runt and self.width_min <= width <= self.width_max:
                    events.append(start + index)
                self.pulse = None
        return np.asarray(events, dtype=np.int64)

    def _pulses(self, begins, edges, start):
        events = []
        for index in np.flatnonzero(edges):
            if begins[index]:
                self.pulse = start + index
            elif self.pulse is not None:
                width = start + index - self.pulse
                if self.width_min <= width <= self.width_max:
                    events.append(start + index)
                self.pulse = None
        return np.asarray(events, dtype=np.int64)

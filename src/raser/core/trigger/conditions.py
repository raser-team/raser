"""Validated trigger conditions from the trigger section of config.json."""

from dataclasses import dataclass
import re

from raser.core.digitizer.settings import number


_CHANNEL_PATTERN = re.compile(r"CH([1-9][0-9]*)")
_SETTINGS = {"mode", "source", "slope", "level_V", "channels"}


@dataclass(frozen=True)
class TriggerCondition:
    """One channel of a trigger. An edge whose slope or level_V is None has
    it set from the file it triggers on (see job.write_triggered)."""

    channel: str
    level_V: float | None
    slope: str | None = None
    state: str | None = None

    @property
    def place(self):
        return int(self.channel[2:]) - 1


@dataclass(frozen=True)
class TriggerConditions:
    mode: str
    conditions: tuple[TriggerCondition, ...]

    @classmethod
    def from_settings(cls, values: dict):
        """The condition the keys mode, source, slope, level_V and channels
        of the trigger section give, each None when it is not written. An
        edge needs mode and source, a pattern mode and channels; a key the
        mode does not use must be None. slope and level_V of an edge may be
        None: they are then set from the waveforms."""
        if set(values) != _SETTINGS:
            raise ValueError(f"the trigger condition takes the keys {sorted(_SETTINGS)}")
        mode = values["mode"]
        if mode is None:
            raise ValueError(
                "config.json has no trigger.mode: it is 'edge', 'pattern' or 'all'"
            )
        if not isinstance(mode, str) or mode not in {"edge", "pattern", "all"}:
            raise ValueError("trigger.mode must be 'edge', 'pattern' or 'all'")
        if mode == "all":
            for key in ("source", "slope", "level_V", "channels"):
                if values[key] is not None:
                    raise ValueError(
                        f"trigger.{key} is not used by the all trigger: leave it out"
                    )
            return cls("all", ())
        unused = ("channels",) if mode == "edge" else ("source", "slope", "level_V")
        for key in unused:
            if values[key] is not None:
                raise ValueError(f"trigger.{key} is not used by the {mode} trigger: leave it out")
        if mode == "edge":
            if values["source"] is None:
                raise ValueError("config.json has no trigger.source: it is the channel CH<n> of the edge trigger")
            channel = _validate_channel(values["source"], "trigger.source")
            level = None if values["level_V"] is None else number(values["level_V"], "trigger.level_V")
            slope = values["slope"]
            if slope is not None and (
                not isinstance(slope, str) or slope not in {"falling", "rising"}
            ):
                raise ValueError("trigger.slope must be 'falling' or 'rising'")
            return cls("edge", (TriggerCondition(channel, level, slope=slope),))

        channels = values["channels"]
        if channels is None:
            raise ValueError("config.json has no trigger.channels: it holds the channels of the pattern trigger")
        if not isinstance(channels, dict) or not channels:
            raise ValueError("trigger.channels must be a non-empty mapping")
        parsed = []
        for raw_channel, condition in channels.items():
            channel = _validate_channel(raw_channel, "trigger.channels")
            if not isinstance(condition, dict):
                raise ValueError(f"trigger channel {channel!r} must be a mapping")
            _check_keys(condition, {"level_V", "state"}, f"trigger channel {channel!r}")
            level = number(condition["level_V"], f"trigger.channels.{channel}.level_V")
            state = condition["state"]
            if not isinstance(state, str) or state not in {"low", "high"}:
                raise ValueError(
                    f"trigger.channels.{channel}.state must be 'low' or 'high'"
                )
            parsed.append(TriggerCondition(channel, level, state=state))
        parsed.sort(key=lambda item: item.place)
        return cls("pattern", tuple(parsed))

    @property
    def sources(self):
        return [condition.channel for condition in self.conditions]

    @property
    def levels_V(self):
        return [condition.level_V for condition in self.conditions]

    @property
    def slopes(self):
        return [condition.slope for condition in self.conditions]

    @property
    def states(self):
        return [condition.state for condition in self.conditions]

    @property
    def places(self):
        return [condition.place for condition in self.conditions]

    def place(self, channel):
        if isinstance(channel, int) and not isinstance(channel, bool) and channel >= 1:
            return channel - 1
        return int(_validate_channel(channel, "channel")[2:]) - 1

    def __len__(self):
        return len(self.conditions)

    def __iter__(self):
        return iter(self.conditions)


def _validate_channel(value, key):
    match = _CHANNEL_PATTERN.fullmatch(str(value))
    if match is None:
        raise ValueError(f"{key} must be a channel named CH<n>")
    return str(value)


def _check_keys(values, required, what):
    missing = sorted(required - values.keys())
    if missing:
        raise ValueError(f"{what} is missing key {missing[0]!r}")
    extra = sorted(values.keys() - required)
    if extra:
        raise ValueError(f"{what} has unknown key {extra[0]!r}")

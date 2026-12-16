"""Fields written to the hosted routine document API."""

from typing import Literal, NotRequired, TypedDict

from pydantic import JsonValue


class FlowSchedule(TypedDict):
    cron: str
    timezone: str


class FlowTrigger(TypedDict):
    schedule: FlowSchedule


class FlowRecording(TypedDict):
    mode: Literal["off"]


class FlowSettings(TypedDict):
    recording: FlowRecording


FlowStep = TypedDict(
    "FlowStep",
    {"id": str, "name": NotRequired[str], "uses": str, "with": dict[str, JsonValue]},
)


class FlowDocument(TypedDict):
    version: Literal[1]
    name: str
    description: str
    on: FlowTrigger
    devices: list[str]
    settings: FlowSettings
    steps: list[FlowStep]

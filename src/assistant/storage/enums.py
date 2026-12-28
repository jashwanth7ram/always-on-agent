from enum import StrEnum, auto


class EventStatus(StrEnum):
    PENDING = auto()
    PROCESSING = auto()
    COMPLETED = auto()
    RETRY_SCHEDULED = auto()
    FAILED = auto()
    CANCELLED = auto()


class RunStatus(StrEnum):
    RUNNING = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELLED = auto()


class OutboxStatus(StrEnum):
    PENDING = auto()
    SENDING = auto()
    SENT = auto()
    RETRY_SCHEDULED = auto()
    FAILED = auto()
    UNKNOWN = auto()


class SessionEndReason(StrEnum):
    TIMEOUT = auto()
    MANUAL_RESET = auto()


class MessageRole(StrEnum):
    USER = auto()
    ASSISTANT = auto()


class ReservationStatus(StrEnum):
    HELD = auto()
    UNCERTAIN = auto()
    SETTLED = auto()
    RELEASED = auto()

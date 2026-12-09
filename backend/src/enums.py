from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class Parity(StrEnum):
    MATCH = "match"
    MISMATCH = "mismatch"
    MISSING = "missing"


class FilmLocation(StrEnum):
    IN_HOUSE = "in_house"
    HANDED_OUT = "handed_out"
    RETURNED = "returned"


class ReelAssembly(StrEnum):
    WHOLE = "whole"
    SPLIT = "split"
    REASSEMBLED = "reassembled"


class HandoverStatus(StrEnum):
    ISSUED = "issued"
    READ_BACK = "read_back"
    CANCELLED = "cancelled"

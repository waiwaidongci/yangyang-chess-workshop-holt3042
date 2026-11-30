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


class ActualKind(StrEnum):
    """How a week's real attendance is represented."""

    EXACT = "exact"        # a (possibly late) sign-in record exists
    BOUNDED = "bounded"    # sign-in is missing; only a registered range is known


class PredictionState(StrEnum):
    CLAIMED = "claimed"    # qualification claimed, not yet issued
    ISSUED = "issued"      # published; immutable and remains valid
    VOID = "void"          # claim dropped because its qualification was suspended

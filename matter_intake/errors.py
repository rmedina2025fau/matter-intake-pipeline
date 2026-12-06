class PipelineError(Exception):
    """Base error. The message is shown to the user as the reason."""


class AccessDenied(PipelineError):
    """C1: user not assigned to the matter or wrong role."""


class Rejected(PipelineError):
    """An interface contract (A2 7.4) refused the request. Nothing was saved."""


class StaleBasis(Rejected):
    """FR-18: the decision was built on versions that are no longer current."""


class GateBlocked(Rejected):
    """R9: sign-off gate conditions not met."""


class PolicyBlocked(PipelineError):
    """C3: system-generated text matched the output policy deny-list."""


class ModelError(PipelineError):
    """E3: model timed out, was unavailable, or broke the schema."""

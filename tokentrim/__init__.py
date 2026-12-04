"""tokentrim -- reduce LLM agent token usage while keeping the signal."""
__version__ = "0.1.0"

from .core import Config, estimate_tokens, trim_text  # noqa: E402
from .messages import TrimResult, trim_request  # noqa: E402

__all__ = ["Config", "TrimResult", "estimate_tokens", "trim_request", "trim_text", "__version__"]

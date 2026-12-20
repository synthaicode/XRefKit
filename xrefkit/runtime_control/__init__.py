"""Host-injected local runtime control. No live executor or updater is installed."""

from .knowledge import Knowledge
from .ledger import Ledger
from .monitor import Monitor
from .policy import evaluate

__all__ = ["Control", "evaluate"]


class Control(Knowledge, Monitor, Ledger):
    """Single-host control facade for trusted PM, monitor and adapter processes.

    Supply a SQLite path, policy and trusted port mapping. The host authenticates
    principals and isolates updater credentials. A handle owns no background tasks.
    """

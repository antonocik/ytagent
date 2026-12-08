"""YTAgent: scheduled YouTube content production and repurposing for your own channel."""

from .agent import YouTubeAgent
from .config import Settings
from .db import Store
from .planner import ContentPlanner
from .repurpose import Repurposer
from .scheduler import Scheduler
from .youtube import OwnershipError, Video, YouTubeClient, YouTubeError

__all__ = [
    "ContentPlanner",
    "OwnershipError",
    "Repurposer",
    "Scheduler",
    "Settings",
    "Store",
    "Video",
    "YouTubeAgent",
    "YouTubeClient",
    "YouTubeError",
]

__version__ = "0.1.0"

"""The Deck: a personal web operator you talk to (typed or spoken).

It decides whether to answer from memory, browse, watch a page or brief you; shows the agent working
live; asks before anything irreversible; and speaks its answers. It runs in a browser window driven by
Playwright, with no web server and no open port.
"""

from .router import DEMO_SITES, Intent, route

__all__ = ["DEMO_SITES", "Intent", "route"]

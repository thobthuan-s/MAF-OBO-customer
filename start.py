from __future__ import annotations

import logging

from config import settings
from host import run
from observability import configure_observability

logging.basicConfig(level=settings.log_level.upper())
logging.getLogger("microsoft_agents").setLevel(settings.log_level.upper())

if __name__ == "__main__":
    configure_observability()
    run()

from __future__ import annotations

import os
import threading
import webbrowser

import uvicorn

from ai_debate.config import load_config
from ai_debate.web import create_app


config = load_config()
app = create_app(config)


def _open_browser() -> None:
    webbrowser.open(f"http://{config.host}:{config.port}")


if __name__ == "__main__":
    if os.getenv("AI_DEBATE_OPEN_BROWSER", "1") != "0":
        threading.Timer(1.2, _open_browser).start()
    uvicorn.run(app, host=config.host, port=config.port, log_level="info")

"""Wires routes to a Pipeline-backed platform and runs the server plus the background worker."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from . import routes_customer, routes_public, routes_staff
from .http import ApiServer, App, RateLimiter, Router

WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"


def build_app(pipeline, web_dir: Path | None = WEB_DIR, limiter: RateLimiter | None = None) -> App:
    plat = pipeline.saas
    router = Router()
    routes_public.register(router, plat)
    routes_customer.register(router, plat)
    routes_staff.register(router, plat)
    return App(plat, router, web_dir if web_dir and Path(web_dir).is_dir() else None, limiter)


class Worker(threading.Thread):
    """Runs queued jobs (KB indexing) and idle housekeeping."""
    def __init__(self, plat, interval=1.0):
        super().__init__(daemon=True)
        self.plat, self.interval, self._stop_evt = plat, interval, threading.Event()

    def run(self):
        while not self._stop_evt.wait(self.interval):
            try:
                self.plat.run_jobs()
            except Exception:  # noqa: BLE001
                logging.getLogger("kbpipe.api").exception("worker failure")

    def stop(self):
        self._stop_evt.set()


def serve(pipeline, host="127.0.0.1", port=8080, web_dir: Path | None = WEB_DIR):
    app = build_app(pipeline, web_dir)
    Worker(pipeline.saas).start()
    srv = ApiServer(app, host, port)
    logging.getLogger("kbpipe.api").info("listening on http://%s:%s", host, srv.port)
    srv.serve_forever()

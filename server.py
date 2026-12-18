#!/usr/bin/env python3
"""Krang — local, human-in-control cockpit for CLI & OpenAI-compatible AI agents.

Thin CLI & worker entrypoint delegating to the `krang` package.
Binds to 127.0.0.1 (and private Tailscale/NetBird overlay IPs if present) by default;
never binds to 0.0.0.0 unless explicitly configured via KRANG_BIND or config.json.
"""
from pathlib import Path

from krang import state
from krang.http_handler import KrangHandler, main
from krang.worker import run_worker

__all__ = ["KrangHandler", "main", "run_worker"]

if __name__ == "__main__":
    if state._CLI_WORKER:
        run_worker(Path(state._CLI_WORKER))
    else:
        main()

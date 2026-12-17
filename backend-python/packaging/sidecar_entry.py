"""Entry point of the packaged sidecar (PyInstaller): same as ``python -m spinx_backend``."""

from __future__ import annotations

import multiprocessing

from spinx_backend.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())

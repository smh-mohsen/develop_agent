"""Entry point so `python main.py` works without installing the package."""

from devagent.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

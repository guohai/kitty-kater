"""Entry point for the assistant pane that kitty opens beside a window."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kitty_kater.assistant_pane import main

if __name__ == "__main__":
    raise SystemExit(main())

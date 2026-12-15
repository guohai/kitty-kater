"""Entry point for the Ctrl+Option+Cmd+E shortcut: open or focus the assistant pane."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kitty_kater.shell_help import main

if __name__ == "__main__":
    raise SystemExit(main())

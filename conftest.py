"""Make ``src/`` importable so tests always exercise the checkout they
live in — including pr-watch's own ephemeral worktrees under bwrap,
where the editable install would otherwise resolve to the main
checkout's code."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

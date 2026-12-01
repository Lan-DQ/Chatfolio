"""One account-scoped index for WeChat, tracking, and ordinary archives."""
from pathlib import Path
import sys

# The original renderers use standalone imports and are also used by the old CLI.
_legacy_dir = str(Path(__file__).resolve().parent.parent / 'exporters')
if _legacy_dir not in sys.path:
    sys.path.insert(0, _legacy_dir)

from .workspace import Workspace

__all__ = ['Workspace']

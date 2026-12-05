"""把仓库根目录放进 sys.path，保证 `import handover` 在任何工作目录下都成立。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

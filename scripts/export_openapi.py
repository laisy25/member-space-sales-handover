"""导出 OpenAPI 描述到 docs/openapi.json（前端联调与契约评审用）。

    python scripts/export_openapi.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from handover.main import create_app  # noqa: E402


def main() -> None:
    app = create_app()
    spec = app.openapi()
    out = ROOT / "docs" / "openapi.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=False), encoding="utf-8")
    paths = sorted(spec["paths"])
    print(f"已写出 {out}（{len(paths)} 个路径，{len(spec['components']['schemas'])} 个 schema）")
    for path in paths:
        methods = ",".join(sorted(m.upper() for m in spec["paths"][path]))
        print(f"  {methods:20s} {path}")


if __name__ == "__main__":
    main()

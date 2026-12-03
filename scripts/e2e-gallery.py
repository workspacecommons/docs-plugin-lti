#!/usr/bin/env python3
"""Write an index.html showing the screenshots the e2e tests saved."""
import html
import sys
from pathlib import Path

root = Path(sys.argv[1])
sections = []
for folder in sorted(p for p in root.iterdir() if p.is_dir()):
    figures = "".join(
        f'<figure><img src="{folder.name}/{img.name}" loading="lazy">'
        f"<figcaption>{html.escape(img.stem)}</figcaption></figure>"
        for img in sorted(folder.glob("*.png"))
    )
    sections.append(f"<h2>{html.escape(folder.name)}</h2><div class=row>{figures}</div>")

(root / "index.html").write_text(
    "<!doctype html><meta charset=utf-8><title>LTI e2e screenshots</title>"
    "<style>body{font:14px system-ui;margin:24px;background:#f6f6f6}"
    ".row{display:flex;flex-wrap:wrap;gap:16px}figure{margin:0;width:480px}"
    "img{width:100%;border:1px solid #ccc;background:#fff}"
    "figcaption{padding:4px 0;color:#555}</style><h1>LTI e2e screenshots</h1>"
    + "".join(sections)
)

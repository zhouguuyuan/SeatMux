"""Owned runtime prose, bundled guidance, and browser defaults use English."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CJK = re.compile(f"[{chr(0x3400)}-{chr(0x9FFF)}]")


def test_owned_runtime_and_guidance_are_english():
    files = [
        path
        for path in (ROOT / "src" / "seatmux").rglob("*")
        if path.suffix in {".py", ".html", ".js", ".css"}
    ]
    files += [ROOT / "README.md", ROOT / "CONTRIBUTING.md"]
    files += list((ROOT / "docs").glob("*.md"))
    for path in files:
        assert not CJK.search(path.read_text()), str(path.relative_to(ROOT))


def test_browser_language_and_safety_copy():
    static = ROOT / "src" / "seatmux" / "static"
    assert '<html lang="en-US">' in (static / "index.html").read_text()
    script = (static / "app.js").read_text()
    assert "'en-US'" in script
    assert "unknown quota is never treated as full" in script
    assert "Credentials are preserved" in script
    assert "Allow once" in script
    assert "Deny" in script

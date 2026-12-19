"""Check rendered links and the artifact users will install."""
from pathlib import Path
from zipfile import ZipFile

repo = "https://github.com/tinmanlabsl/Agent-Tinman"
base = "https://tinmanlabsl.github.io/Agent-Tinman/"
for page, source in [("", "index"), ("QUICKSTART/", "QUICKSTART")]:
    html = (Path("site") / page / "index.html").read_text()
    assert base + page in html, page
    assert repo + "/edit/main/docs/" + source + ".md" in html
    assert "github.com/oliveskin/" not in html
with ZipFile(next(Path("dist").glob("*.whl"))) as wheel:
    info = wheel.read(next(n for n in wheel.namelist() if n.endswith("/METADATA"))).decode()
    for key, url in {"Homepage": repo, "Repository": repo, "Documentation": base,
                     "Issues": repo + "/issues"}.items():
        assert f"Project-URL: {key}, {url}\n" in info
    assert "oliveskin.github.io" not in info

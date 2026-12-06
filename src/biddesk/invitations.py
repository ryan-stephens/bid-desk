"""Invitation documents: YAML-ish front matter (metadata for the UI only) and a body (what the agent sees)."""
from functools import lru_cache

from .config import DATA

DIR = DATA / "invitations"


@lru_cache
def _parse(itb_id: str) -> tuple[dict, str]:
    if not itb_id.replace("-", "").isalnum():
        raise ValueError("bad invitation id")
    text = (DIR / f"{itb_id}.md").read_text(encoding="utf-8")
    _, front, body = text.split("---", 2)
    meta = {}
    for line in front.strip().splitlines():
        k, _, v = line.partition(":")
        meta[k.strip()] = v.strip()
    return meta, body.strip()


def meta(itb_id: str) -> dict:
    return _parse(itb_id)[0]


def body(itb_id: str) -> str:
    return _parse(itb_id)[1]


def list_all() -> list[dict]:
    out = []
    for p in sorted(DIR.glob("ITB-*.md")):
        m, b = _parse(p.stem)
        subject = next((line.removeprefix("Subject:").strip() for line in b.splitlines() if line.startswith("Subject:")), None)
        title = subject or next(line for line in b.splitlines()[1:] if line.strip())
        out.append(m | {"title": title[:110]})
    return out

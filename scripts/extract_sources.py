"""One-off: turn the downloaded public documents into section-level chunks.

Sources (public; see data/corpus/SOURCES.md):
  - FHWA MUTCD 11th Edition (Dec 2023), Part 3 Markings
  - Iowa DOT Standard Specifications, Section 2527 Pavement Marking (Oct 2013 archive)
  - MnDOT Pavement Marking Field Guide
Writes data/corpus/chunks.jsonl. Run: uv run python scripts/extract_sources.py
"""
import html, json, re, sys
from pathlib import Path
from pypdf import PdfReader

RAW = Path("data/sources/raw")
OUT = Path("data/corpus/chunks.jsonl")
MAX = 2400  # characters per chunk, ~600 tokens

SOURCES = {
    "mutcd": ("FHWA MUTCD 11th Edition, Part 3 Markings", "https://mutcd.fhwa.dot.gov/pdfs/11th_Edition/part3.pdf"),
    "iowa2527": ("Iowa DOT Std. Specs. Section 2527 Pavement Marking", "https://www.iowadot.gov/erl/archiveoct2013/GS/content/2527.htm"),
    "mndotguide": ("MnDOT Pavement Marking Field Guide", "https://www.dot.mn.gov/trafficeng/pavement/doc-storage/mndotpavementmarkingfieldguide.pdf"),
}

def clean(t: str) -> str:
    t = t.replace("­", "").replace("ﬁ", "fi").replace("ﬂ", "fl")
    t = re.sub("[�  -​]", " ", t)
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()

def split_long(text: str):
    paras, buf = text.split("\n"), ""
    for p in paras:
        if len(buf) + len(p) > MAX and buf:
            yield buf.strip(); buf = ""
        buf += p + "\n"
    if buf.strip():
        yield buf.strip()

def pdf_pages(path):
    for i, page in enumerate(PdfReader(path).pages, start=1):
        yield i, clean(page.extract_text() or "")

def mutcd():
    sec_re = re.compile(r"^(Section 3[A-L]\.\d{2})\s+(.+)$", re.M)
    current, title, start, buf = None, None, None, []
    for page, text in pdf_pages(RAW / "mutcd11_part3.pdf"):
        pos = 0
        for m in sec_re.finditer(text):
            buf.append(text[pos:m.start()])
            if current:
                yield current, title, start, "\n".join(buf)
            current, title, start, buf, pos = m.group(1), m.group(2).strip(), page, [], m.end()
        buf.append(text[pos:])
    if current:
        yield current, title, start, "\n".join(buf)

def iowa():
    raw = (RAW / "iowa_2527.htm").read_text(encoding="utf-8", errors="ignore")
    raw = re.sub(r"(?is)<(script|style).*?</\1>", "", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</h\d>|</li>|</tr>", "\n", raw)
    text = clean(html.unescape(re.sub(r"<[^>]+>", " ", raw)))
    parts = re.split(r"\n\s*(2527\.\d{2})\s*,?\s*", text)
    for i in range(1, len(parts) - 1, 2):
        body = parts[i + 1].strip()
        title = body.split("\n", 1)[0][:80]
        yield parts[i], title, None, body

def mndot():
    for page, text in pdf_pages(RAW / "mndot_pm_field_guide.pdf"):
        if len(text) > 200:
            yield f"p.{page}", text.split("\n", 1)[0][:80], page, text

def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with OUT.open("w", encoding="utf-8") as f:
        for key, gen in (("mutcd", mutcd()), ("iowa2527", iowa()), ("mndotguide", mndot())):
            src, url = SOURCES[key]
            for section, title, page, body in gen:
                for j, chunk in enumerate(split_long(clean(body))):
                    if len(chunk) < 120:
                        continue
                    rec = {"id": f"{key}-{re.sub(r'[^A-Za-z0-9]', '_', section)}-{j}", "source": src, "url": url,
                           "section": section, "title": title, "page": page, "text": chunk}
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n"); n += 1
    print(f"wrote {n} chunks to {OUT}", file=sys.stderr)

if __name__ == "__main__":
    main()

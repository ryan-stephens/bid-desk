# Corpus sources (public documents)

| Key | Document | URL | Retrieved |
|---|---|---|---|
| mutcd | FHWA Manual on Uniform Traffic Control Devices, 11th Edition (December 2023), Part 3 Markings | https://mutcd.fhwa.dot.gov/pdfs/11th_Edition/part3.pdf | 2026-12-05 |
| iowa2527 | Iowa DOT Standard Specifications, Section 2527 Pavement Marking (October 2013 archive) | https://www.iowadot.gov/erl/archiveoct2013/GS/content/2527.htm | 2026-12-05 |
| mndotguide | MnDOT Pavement Marking Field Guide (June 2015) | https://www.dot.mn.gov/trafficeng/pavement/doc-storage/mndotpavementmarkingfieldguide.pdf | 2026-12-05 |

Notes:
- The MUTCD 11th Edition has since had Revision 1 (December 2025). This demo indexes the December 2023 Part 3 text. A production system would track document versions and re-index on revision.
- The Iowa section is an archived edition, chosen because it's freely available as HTML. Real bids follow the edition named in the contract.
- `scripts/extract_sources.py` turns these into `chunks.jsonl` (section-level chunks, about 600 tokens each). The raw downloads in `data/sources/raw/` are not committed.

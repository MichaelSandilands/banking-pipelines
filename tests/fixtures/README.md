# Test fixtures

Real responses, saved exactly as received: most on 15 December 2026 by `capture_lab06.sh`,
and GLEIF's cursor pages (`gleif_ie_cursor_sorted_page1.json` to `page4.json`) on
21 December 2026 by [`capture/capture_2026-12-21.sh`](capture/capture_2026-12-21.sh).
`MANIFEST.tsv` records each file's URL, HTTP status, size, SHA-256 checksum and capture
time. The tests read these files, so CI never calls the network.

What the 21 December capture showed, beyond the bodies:

* The ECB answers `csvdata` with `Content-Type: text/csv` and a `Last-Modified` header,
  whether asked by `startPeriod` or by `updatedAfter`.
* GLEIF's cursor paging accepts `sort=registration.lastUpdateDate`. Every page keeps
  `meta.goldenCopy.publishDate` and `meta.pagination.total` (but no page numbers). The
  last page with records still has `links.next`; the walk ends on an empty page without
  one.
* GLEIF sends no `Last-Modified` and no rate-limit headers.

Never edit them: a changed fixture is no longer what the source sent. `.gitattributes`
stops Git from changing their line endings.

| Folder | Source | Terms |
| :--- | :--- | :--- |
| `ecb/` | European Central Bank: Data Portal (dataflow `EXR`) and the euro foreign exchange reference rates | Source: ECB statistics. Reused unmodified, under the ECB's policy on the reuse of statistics. |
| `gleif/` | GLEIF: the LEI records API | Public domain (CC0 1.0). Courtesy of GLEIF. |

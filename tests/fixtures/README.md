# Test fixtures

Real responses, saved exactly as received on 15 December 2026 by `capture_lab06.sh`.
`MANIFEST.tsv` records each file's URL, HTTP status, size, SHA-256 checksum and capture
time. The tests read these files, so CI never calls the network.

Never edit them: a changed fixture is no longer what the source sent. `.gitattributes`
stops Git from changing their line endings.

| Folder | Source | Terms |
| :--- | :--- | :--- |
| `ecb/` | European Central Bank: Data Portal (dataflow `EXR`) and the euro foreign exchange reference rates | Source: ECB statistics. Reused unmodified, under the ECB's policy on the reuse of statistics. |
| `gleif/` | GLEIF: the LEI records API | Public domain (CC0 1.0). Courtesy of GLEIF. |

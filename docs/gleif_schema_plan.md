# GLEIF LEI records: profile and schema plan

Source: the GLEIF API's `lei-records`, saved in `tests/fixtures/gleif/`: 50 Irish and 50 German
records, category GENERAL, sorted by LEI. Profiled on 15 December 2026.

## What a record looks like

The response follows JSON:API. `data` is a list of records; each has `type`, `id` (the LEI),
`attributes`, `relationships` and `links`. The useful fields sit two or three levels deep under
`attributes`.

## Findings

| Field | Path | What I found |
| :--- | :--- | :--- |
| LEI | `attributes.lei` | Always present, 20 characters, the same as `id`. |
| Legal name | `attributes.entity.legalName.name` | Always present. 14 of the 50 German names have letters outside ASCII (ä, ö, ü). |
| Legal form | `attributes.entity.legalForm.id` | Always present: a code, not a name. `8888` means "other", with text in `legalForm.other`. |
| Entity status | `attributes.entity.status` | `ACTIVE` (87) or `INACTIVE` (13). |
| Registration status | `attributes.registration.status` | `ISSUED`, `LAPSED` or `RETIRED` here. Irish page: 27 lapsed, 12 retired, 11 issued. |
| Last update | `attributes.registration.lastUpdateDate` | Always present: an ISO 8601 UTC timestamp ending in `Z`. |
| Address | `attributes.entity.legalAddress.addressLines` | A **list** of 1 to 4 lines. |
| City, country | `...legalAddress.city`, `...legalAddress.country` | Always present. Country is a two-letter code. |
| Postal code | `...legalAddress.postalCode` | `null` in 4 of 100. |
| BIC | `attributes.bic` | `null` in 95 of 100; otherwise a **list** (one BIC each here). |

## Plan for a flat record

* One flat record per LEI, keyed by `lei`.
* Eleven fields: the ones above, as text. Keep values as received; no cleaning yet.
* Join `addressLines` with `", "`; join BICs with a space. `null` stays `None`.
* Everything else stays in the raw file, which is kept exactly as received.
* `LAPSED` and `RETIRED` are real states, not errors: keep them.

## Open questions

* Registration statuses not seen yet (GLEIF has others, such as `MERGED`): allow any upper-case value.
* What does legal form `8888` mean for reporting? A question for the data's owner.

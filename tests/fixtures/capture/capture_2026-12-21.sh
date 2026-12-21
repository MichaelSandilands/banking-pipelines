#!/usr/bin/env bash
# Capture the real responses that 0.4.0 lacked, for test fixtures:
#   1. the ECB's Content-Type (and headers) for a csvdata answer that has rows,
#      both by startPeriod and by updatedAfter, as extract-ecb asks;
#   2. GLEIF's cursor paging (page[cursor]=*, then links.next), with and without our sort,
#      to see whether it keeps meta.pagination.total and meta.goldenCopy.publishDate.
#
# Usage: capture_2026-12-21.sh OUTPUT_DIR   (a new, empty folder)
# Every request is made once, with curl's own user agent and a --max-time. A failed
# request is recorded and the script carries on. results.tsv records, per request:
# file, URL, HTTP status, bytes, SHA-256, seconds, Content-Type, Last-Modified, time.
# Headers are kept beside each body as <file>.headers.
set -u
OUT=${1:?give a new, empty output folder}
mkdir -p "$OUT"
if [ -n "$(ls -A "$OUT")" ]; then echo "$OUT is not empty" >&2; exit 2; fi
cd "$OUT" || exit 2
printf 'file\turl\thttp_status\tbytes\tsha256\tseconds\tcontent_type\tlast_modified\tcaptured_at_utc\n' > results.tsv

header() {  # header FILE NAME: the last value of a header, without the carriage return
    grep -i "^$2:" "$1" 2>/dev/null | tail -1 | cut -d: -f2- | sed 's/^ *//; s/\r$//'
}

fetch() {  # fetch FILE MAX_SECONDS URL
    local file=$1 max=$2 url=$3 status seconds at
    at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    read -r status seconds < <(curl -sS -g --max-time "$max" --connect-timeout 10 \
        -D "$file.headers" -o "$file" -w '%{http_code} %{time_total}\n' "$url" \
        || echo "000 $max")
    [ -f "$file" ] || : > "$file"
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$file" "$url" "$status" \
        "$(stat -c %s "$file")" "$(sha256sum "$file" | cut -d' ' -f1)" "$seconds" \
        "$(header "$file.headers" content-type)" "$(header "$file.headers" last-modified)" \
        "$at" >> results.tsv
    echo "$status ${seconds}s $file"
    sleep 1  # be gentle with public services
}

next_link() {  # next_link FILE: links.next of a GLEIF page, or nothing
    python3 -I -c 'import json,sys
try: print((json.load(open(sys.argv[1])).get("links") or {}).get("next") or "")
except Exception: print("")' "$1"
}

follow() {  # follow PREFIX MAX_PAGES FIRST_URL: a cursor walk through links.next
    local prefix=$1 max=$2 url=$3 page=1
    while [ -n "$url" ] && [ "$page" -le "$max" ]; do
        fetch "${prefix}_page${page}.json" 60 "$url"
        url=$(next_link "${prefix}_page${page}.json")
        page=$((page + 1))
    done
}

ECB=https://data-api.ecb.europa.eu/service/data/EXR/D.USD+GBP+JPY+CHF.EUR.SP00.A
fetch ecb_exr_four_2026-12-18.csv 120 "$ECB?startPeriod=2026-12-18&endPeriod=2026-12-18&format=csvdata"
# The request extract-ecb makes: slow (one week took 127 s), so a long --max-time.
fetch ecb_exr_four_updated_after_2026-12-17.csv 600 "$ECB?updatedAfter=2026-12-17T00:00:00%2B00:00&format=csvdata"

GLEIF='https://api.gleif.org/api/v1/lei-records?filter[entity.legalAddress.country]=IE&filter[registration.lastUpdateDate]=%3E%3D2026-12-20'
# 25 records on 21 December, so page[size]=10 gives three cursor pages.
follow gleif_ie_cursor_sorted 5 "$GLEIF&sort=registration.lastUpdateDate&page[size]=10&page[cursor]=*"
follow gleif_ie_cursor_unsorted 5 "$GLEIF&page[size]=10&page[cursor]=*"

cat results.tsv
echo "Rate-limit headers seen:"
grep -il 'ratelimit\|retry-after' ./*.headers || echo "none"

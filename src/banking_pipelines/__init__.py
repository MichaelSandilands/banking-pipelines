"""Python data pipelines for banking data: typed, tested, linted and reviewed."""

import os

# dlt picks its JSON library when it is first imported. orjson 3.13.0 has four open advisories and
# no fixed version, so use simplejson, which dlt already installs.
os.environ.setdefault("DLT_USE_JSON", "simplejson")

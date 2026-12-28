# SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
"""Bounded Atom decoder. Invoked with -I, no worker settings or RPC credentials."""

import datetime
import json
import re
import sys
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs

ATOM = "{http://www.w3.org/2005/Atom}"


def timestamp(node):
    value = datetime.datetime.fromisoformat(node.findtext(ATOM + "updated", ""))
    if value.tzinfo is None:
        raise ValueError
    return int(value.timestamp())


def decode(raw):
    text = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text or "<!ENTITY" in text or "\0" in text:
        raise ValueError
    root = ET.fromstring(text)
    if root.tag != ATOM + "feed" or len(root) > 4096:
        raise ValueError
    records = []
    for entry in root.findall(ATOM + "entry"):
        links = entry.findall(ATOM + "link")
        pages = {
            x.get("href", "") for x in links if x.get("rel", "alternate") == "alternate"
        }
        magnets = {
            x.get("href", "")
            for x in links
            if x.get("rel") == "enclosure" and x.get("href", "").startswith("magnet:?")
        }
        if not magnets:
            continue
        if len(pages) != 1 or len(magnets) != 1:
            raise ValueError
        url = pages.pop()
        magnet = magnets.pop()
        if len(url) > 4096 or len(magnet) > 8192:
            raise ValueError
        args = parse_qs(magnet[8:], max_num_fields=64, keep_blank_values=True)
        (xt,) = args.get("xt", [])
        if not re.fullmatch("urn:btih:[a-fA-F0-9]{40}", xt):
            raise ValueError
        # Never pass feed-supplied peers, web seeds or other parameters on.
        records.append((url, timestamp(entry), xt[9:].lower(), args.get("tr", [])))
    return timestamp(root), records


if __name__ == "__main__":
    try:
        print(json.dumps(decode(sys.stdin.buffer.read())))
    except (ValueError, OverflowError, OSError, ET.ParseError):
        sys.exit(1)

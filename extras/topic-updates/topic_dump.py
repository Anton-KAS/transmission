# SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
"""Stream an administrator-provided XML snapshot. Only emit requested hashes."""

import json
import re
import sys
from xml.parsers import expat


def lookup(stream, wanted):
    parser = expat.ParserCreate()
    depth = 0
    record = None
    matches = {}

    def reject(*_):
        raise ValueError("invalid snapshot")

    def start(name, attrs):
        nonlocal depth, record
        depth += 1
        if depth > 64:
            reject()
        if name == "torrent" and "id" in attrs:
            topic = attrs["id"]
            if (
                record
                or not re.fullmatch(r"[1-9][0-9]{0,18}", topic)
                or int(topic) >= 2**63
            ):
                reject()
            record = (depth, topic, set())
        elif record and depth == record[0] + 1:
            if name == "del":
                record = None
            elif name in ("old", "torrent"):
                digest = attrs.get("hash", "").lower()
                if digest in wanted:
                    record[2].add(digest)

    def end(name):
        nonlocal depth, record
        if record and depth == record[0]:
            for digest in record[2]:
                # Two distinct IDs suffice to prove ambiguity.
                topics = matches.setdefault(digest, set())
                if len(topics) < 2:
                    topics.add(record[1])
            record = None
        depth -= 1

    parser.StartDoctypeDeclHandler = reject
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.ParseFile(stream)
    return {digest: sorted(topics) for digest, topics in matches.items()}


if __name__ == "__main__":
    try:
        with open(sys.argv[1], "rb") as stream:
            print(json.dumps(lookup(stream, set(json.load(sys.stdin)))))
    except (ValueError, expat.ExpatError, OSError):
        sys.exit(1)

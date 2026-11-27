"""Content negotiation primitives.

The module turns an Accept header into an ordered list of media ranges, ranks
those ranges, matches them against the representations a server can produce and
negotiates one representation per request.
"""

from __future__ import annotations

import math

__all__ = [
    "parse_accept",
    "parse_q",
    "sort_types",
    "match_type",
    "negotiate",
    "check_zero_weight",
    "validate_header",
    "conneg_batch",
]


def _split(media_range):
    """Split a media range into lower-case ``(type, subtype)`` parts."""

    text = str(media_range).strip().lower()
    if "/" not in text:
        return text, ""
    main, sub = text.split("/", 1)
    return main, sub


def _specificity(media_range):
    """Return 2 for concrete types, 1 for type wildcards, 0 for full wildcards."""

    main, sub = _split(media_range)
    if main == "*" and sub == "*":
        return 0
    if sub == "*":
        return 1
    return 2


def _is_wildcard(media_range):
    return _specificity(media_range) < 2


def _offered_list(offered):
    """Normalise the server's offered representations to lower-case strings."""

    if isinstance(offered, str):
        items = [offered]
    else:
        items = list(offered or [])
    result = []
    for item in items:
        text = str(item).strip().lower()
        if text:
            result.append(text)
    return result


def _default_result(policy, offered):
    """Return the policy default when it is actually offered, else a blank string."""

    policy = policy or {}
    default = policy.get("default")
    if not default:
        return ""
    default = str(default).strip().lower()
    if default in offered:
        return default
    return ""


def parse_q(value):
    """Parse a q parameter value into a float.

    A bare number in the closed range ``[0, 1]`` is expected.  Anything that
    is not a number, is non-finite or falls outside that range is rejected
    with ``ValueError``.
    """

    text = str(value).strip()
    if not text:
        raise ValueError("empty weight")
    try:
        weight = float(text)
    except ValueError:
        raise ValueError("invalid weight: %r" % (value,)) from None
    if not math.isfinite(weight) or weight < 0.0 or weight > 1.0:
        raise ValueError("weight out of range: %r" % (value,))
    return weight


def parse_accept(header):
    """Parse an Accept header into ``{"type", "q", "order"}`` mappings.

    Entries are returned in declaration order.  A media range that appears
    more than once is kept only on its first occurrence.
    """

    text = "" if header is None else str(header)
    entries = []
    seen = set()
    for chunk in text.split(","):
        part = chunk.strip()
        if not part:
            continue
        segments = [segment.strip() for segment in part.split(";")]
        media = segments[0].lower()
        if not media or "/" not in media or media in seen:
            continue
        weight = 1.0
        for segment in segments[1:]:
            if segment.lower().startswith("q="):
                weight = parse_q(segment[2:])
        seen.add(media)
        entries.append({"type": media, "q": weight, "order": len(entries)})
    return entries


def sort_types(types):
    """Return a new list ordered by descending weight.

    Ranges of equal weight are ordered by specificity: concrete media types
    first, then type wildcards, then the full wildcard.  Remaining ties keep
    their original (declaration) order thanks to the stable sort.
    """

    items = list(types or [])
    return sorted(
        items,
        key=lambda entry: (
            -float(entry.get("q", 1.0)),
            -_specificity(entry.get("type", "*/*")),
        ),
    )


def match_type(candidate, offered):
    """Return whether a client media range can be satisfied by an offered type."""

    c_main, c_sub = _split(candidate)
    o_main, o_sub = _split(offered)
    if not c_main or not o_main:
        return False
    if c_main != "*" and o_main != "*" and c_main != o_main:
        return False
    if c_sub != "*" and o_sub != "*" and c_sub != o_sub:
        return False
    return True


def negotiate(accept, offered, policy=None):
    """Choose one of the offered representations for a single request.

    Client ranges are ranked by descending weight, then by specificity for
    equal weights.  A wildcard range can only satisfy an offered type that no
    explicitly declared range covers, so a type rejected with a zero (or any
    explicit) weight is never handed out through a wildcard.  Zero-weight
    ranges are never selected.  The returned value is always one of the
    offered concrete types; when nothing is acceptable the policy default is
    used, and failing that an empty string is returned.
    """

    parsed = parse_accept(accept)
    offers = _offered_list(offered)
    if not parsed or not offers:
        return _default_result(policy, offers)

    acceptable = [entry for entry in parsed if float(entry.get("q", 1.0)) > 0.0]
    if not acceptable:
        return _default_result(policy, offers)

    explicit = {
        entry["type"]
        for entry in parsed
        if not _is_wildcard(entry["type"])
    }
    ranked = sort_types(acceptable)

    for entry in ranked:
        wildcard = _is_wildcard(entry["type"])
        for offer in offers:
            if wildcard and offer in explicit:
                # Wildcards may only match types the client did not name
                # explicitly; an explicit declaration (including a zero
                # weight rejection) always wins over the wildcard.
                continue
            if match_type(entry["type"], offer):
                return offer
    return _default_result(policy, offers)


def check_zero_weight(types):
    """Return the media ranges that are explicitly rejected by a zero weight."""

    rejected = []
    for item in types or []:
        if float(item.get("q", 1.0)) == 0.0:
            rejected.append(item.get("type", ""))
    return rejected


def validate_header(header):
    """Return a list of textual problems found in an Accept header."""

    problems = []
    text = "" if header is None else str(header)
    if not text.strip():
        return ["empty header"]
    seen = set()
    for chunk in text.split(","):
        part = chunk.strip()
        if not part:
            problems.append("empty media range")
            continue
        segments = [segment.strip() for segment in part.split(";")]
        media = segments[0].lower()
        if not media or "/" not in media:
            problems.append("invalid media range: %s" % segments[0])
            continue
        if media in seen:
            problems.append("duplicate media type: %s" % media)
        seen.add(media)
        for segment in segments[1:]:
            if not segment.lower().startswith("q="):
                continue
            raw = segment[2:].strip()
            if not raw:
                problems.append("empty weight for %s" % media)
                continue
            try:
                weight = float(raw)
            except ValueError:
                problems.append("invalid weight for %s: %s" % (media, raw))
                continue
            if not math.isfinite(weight) or weight < 0.0 or weight > 1.0:
                problems.append("weight out of range for %s: %s" % (media, raw))
                continue
            if weight == 0.0:
                problems.append("zero weight for %s" % media)
    return problems


def conneg_batch(requests, offered, policy=None):
    """Negotiate a mapping of request name to Accept header.

    Every request is negotiated independently; no result is shared or cached
    across requests.
    """

    return {
        key: negotiate(header, offered, policy)
        for key, header in _pairs(requests)
    }


def _pairs(requests):
    if isinstance(requests, dict):
        return list(requests.items())
    return [(str(index), item) for index, item in enumerate(requests or [])]
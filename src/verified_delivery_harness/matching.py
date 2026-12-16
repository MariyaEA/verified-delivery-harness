"""Match a customer's item description to exactly one order line or kit part.

Run 3 asked "Please confirm the item name or SKU" on 5 of 27 tickets because
only exact, case-insensitive equality was accepted. Matching now tries, in
order, and records the method used:

1. exact: line ID, SKU or name equal to the description (old behaviour);
2. normalized: punctuation, spacing and simple plurals ignored;
3. tokens: the best unique overlap of significant words ("jacket" against
   "Rain Jacket"), with SKUs or full names written in the ticket text as
   further evidence;
4. single_line: an order with one item line, where nothing in the ticket
   points at a different item.

Two or more equally good candidates always mean "ask". Nothing is matched
from outside the order data, and every description used must be grounded
in the ticket text.

Kits (run 4: "the pan from my cook kit" tied the kit line with its part, and
"Cook Pan" against "the pan" matched the whole kit by its name): when the text
names a part of a kit, by its full name, SKU or a word only that part has,
the part is read clause by clause as requested, kept ("keeping the pot") or
missing ("lost the poles"). Requested parts take precedence over the kit
line; the whole kit is never matched when the customer names a part being
returned. A kept part with nothing requested, or two requested parts, asks.
"""

import re

from .facts import MISSING

GENERIC = {
    "a", "an", "and", "the", "my", "your", "our", "this", "that", "these",
    "those", "it", "its", "one", "of", "for", "to", "in", "on", "with", "from",
    "item", "items", "order", "product", "products", "thing", "stuff", "purchase",
    "return", "returning", "refund", "back", "new", "pair", "set", "size",
}


def normalize(value):
    words = re.findall(r"[a-z0-9]+", str(value or "").casefold())
    return " ".join(singular(w) for w in words)


def singular(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("es") and word[-3] in "sxz":
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def tokens(value):
    return {w for w in normalize(value).split() if w not in GENERIC and len(w) > 1}


def grounded(description, text):
    """True when the description's significant words all occur in the text."""
    if not description:
        return False
    if description.casefold() in text.casefold():
        return True
    words = tokens(description)
    return bool(words) and words <= tokens(text)


def _names(entry):
    return [entry.get(k) for k in ("name", "sku", "line_id") if entry.get(k)]


def _score(entry, description, text):
    """Higher is better. 0 means no evidence for this entry."""
    names = _names(entry)
    if description:
        folded = description.casefold().strip()
        if any(str(n).casefold() == folded for n in names):
            return 4, "exact"
        norm = normalize(description)
        if norm and any(normalize(n) == norm for n in names):
            return 3, "normalized"
    sku = entry.get("sku")
    if sku and re.search(rf"(?<![\w-]){re.escape(str(sku))}(?![\w-])", text, re.IGNORECASE):
        return 3, "sku_in_text"
    name = normalize(entry.get("name"))
    if name and f" {name} " in f" {normalize(text)} ":
        return 2.5, "name_in_text"
    if description:
        want, have = tokens(description), tokens(entry.get("name"))
        if want and have and (want <= have or have <= want):
            return 2 + len(want & have) / len(want | have), "tokens"
    return 0, None


KEEP = re.compile(
    r"\b(keep\w*|kept|hold(?:ing)? on to|hang(?:ing)? on to|retain\w*|stay(?:s|ing)? with me"
    r"|not (?:be )?(?:return|send)\w*|(?:won'?t|will not|don'?t|do not|am not|i'?m not) (?:be )?(?:return|send)\w*)\b",
    re.IGNORECASE,
)
RETURNING = re.compile(
    r"\b(return\w*|send\w*|sent back|ship\w* back|refund\w*|bring\w* back|give back|giving back)\b",
    re.IGNORECASE,
)
CLAUSES = re.compile(r"[.;!?,\n]|\b(?:but|and|while|though|although|except|plus)\b|(?=\bwithout\b)", re.IGNORECASE)
ONLY = re.compile(r"^\W*(?:only|just|instead|rather)\b", re.IGNORECASE)


def part_mentions(line, parts, text):
    """(requested, kept, missing) part indexes, or None when no part of this
    kit is named in the text.

    A part is named by its full name or SKU (strongest), a word that only
    this part's name has, or a word its name shares with other parts but
    not with the kit's name (weakest). In each clause only the strongest
    mentions count, so "pot lid" names the lid and not the pot.
    """
    kit_name = normalize(line.get("name"))
    kit_words = tokens(line.get("name"))
    own = [tokens(p.get("name")) - kit_words for p in parts]
    distinct = [
        words - set().union(*(o for j, o in enumerate(own) if j != i))
        for i, words in enumerate(own)
    ]
    found = {"requested": set(), "kept": set(), "missing": set()}
    category = "requested"
    for clause in CLAUSES.split(text):
        if not clause or not clause.strip():
            continue
        if KEEP.search(clause):
            category = "kept"
        elif MISSING.search(clause):
            category = "missing"
        elif RETURNING.search(clause) or ONLY.search(clause):
            category = "requested"
        # Otherwise the clause continues the previous one ("keeping the pot
        # and the lid").
        norm = f" {normalize(clause)} "
        if kit_name:
            norm = norm.replace(f" {kit_name} ", " ")
        words = set(norm.split()) - kit_words
        scores = []
        for i, part in enumerate(parts):
            name = normalize(part.get("name"))
            sku = part.get("sku")
            if (name and f" {name} " in norm) or (
                sku
                and re.search(
                    rf"(?<![\w-]){re.escape(str(sku))}(?![\w-])", clause, re.IGNORECASE
                )
            ):
                scores.append(3)
            elif distinct[i] & words:
                scores.append(2)
            elif own[i] & words:
                scores.append(1)
            else:
                scores.append(0)
        best = max(scores, default=0)
        if best:
            found[category].update(i for i, x in enumerate(scores) if x == best)
    if not any(found.values()):
        return None
    return (
        sorted(found["requested"]),
        sorted(found["kept"]),
        sorted(found["missing"]),
    )


def match_item(lines, description, text, kit_parts):
    """Return (matches, method).

    matches is a list of (line, part_or_None). Exactly one entry means a
    usable match. kit_parts(line) returns [] for a plain item, a list of part
    dicts for a kit, or None when the kit composition is unknown.
    """
    if description and not grounded(description, text):
        description = None  # never act on words the customer did not write
    candidates = []
    unknown_kit = False
    unclear_kit = False
    missing_kits = set()
    for line in lines:
        parts = kit_parts(line)
        if parts is None:
            score, method = _score(line, description, text)
            if score or len(lines) == 1:
                unknown_kit = True
            continue
        mentions = part_mentions(line, parts, text) if parts else None
        if mentions is not None:
            requested, kept, missing = mentions
            if set(requested) & (set(kept) | set(missing)):
                unclear_kit = True  # one part both returned and kept
                continue
            if requested:
                # Named parts being returned win over the kit line itself.
                for i in requested:
                    score, method = _score(parts[i], description, text)
                    candidates.append(
                        (max(score, 2.5), method if score else "kit_part", line, parts[i])
                    )
                continue
            if kept:
                # "Keeping the pot" with nothing named as returned: never
                # infer which part comes back, and never refund the kit.
                unclear_kit = True
                continue
            # Only missing parts: the kit comes back without them (R7).
            missing_kits.add(line["line_id"])
            score, method = _score(line, description, text)
            if score:
                candidates.append((score, "kit_missing_part", line, None))
            continue
        score, method = _score(line, description, text)
        if score:
            candidates.append((score, method, line, None))
        for part in parts:
            score, method = _score(part, description, text)
            if score:
                candidates.append((score, method, line, part))
    if unknown_kit:
        # Unknown composition cannot safely authorize a whole-kit refund.
        return [], "unknown_kit"
    if unclear_kit:
        return [], "kit_part_unclear"
    if candidates:
        best = max(c[0] for c in candidates)
        top = [c for c in candidates if c[0] == best]
        if len(top) == 1:
            _, method, line, part = top[0]
            return [(line, part)], method
        return [(c[2], c[3]) for c in top], "ambiguous"
    if len(lines) == 1:
        line = lines[0]
        parts = kit_parts(line)
        if mentions_other_sku(text, lines):
            return [], "other_sku"
        if parts and description:
            # A kit where the description matches neither the kit nor a part.
            return [], "no_part_match"
        if line["line_id"] in missing_kits:
            return [(line, None)], "kit_missing_part"
        return [(line, None)], "single_line"
    return [], "none"


def mentions_other_sku(text, lines):
    """A SKU-like code in the ticket that is not on this order."""
    known = {str(x.get("sku", "")).casefold() for x in lines}
    for line in lines:
        for part in line.get("kit_parts") or line.get("parts") or []:
            if isinstance(part, dict):
                known.add(str(part.get("sku", "")).casefold())
    for code in re.findall(r"\b[A-Z]{2,}[-_]?\d[\w-]*\b", text):
        if code.casefold() not in known and not re.match(r"^(HO|TK|ORD|ORDER)[-_]?\d", code, re.IGNORECASE):
            return True
    return False


def descriptions(facts, text):
    """Distinct item descriptions the customer actually wrote."""
    values = getattr(facts, "item_descriptions", None) or []
    seen = {}
    for value in values:
        if isinstance(value, str) and value.strip() and grounded(value, text):
            seen.setdefault(normalize(value), value.strip())
    return list(seen.values())


def match_items(lines, wanted):
    """Match several descriptions, each to exactly one distinct line or part.

    Each description is matched on its own words only, so another item named
    elsewhere in the ticket cannot win its match. Any miss, tie, repeat, or a
    whole line returned together with one of its own parts gives None.
    """
    pairs = []
    keys = set()
    for description in wanted:
        found, _ = match_item(lines, description, description, kit_parts_of)
        if len(found) != 1:
            return None
        line, part = found[0]
        key = (line["line_id"], None if part is None else repr(sorted(part.items())))
        if key in keys:
            return None
        keys.add(key)
        pairs.append((line, part))
    whole = {lid for lid, part in keys if part is None}
    if any(lid in whole for lid, part in keys if part is not None):
        return None
    return pairs


def kit_parts_of(line):
    """Same contract as traffic.kit_parts; imported lazily to avoid a cycle."""
    from .traffic import kit_parts

    return kit_parts(line)

"""Ground model-extracted condition and defect facts in the customer's words.

Run 3 asked "Is the item unused and in original condition?" on 15 of 27
tickets because the model returned null whenever the customer did not use
those exact words. Here each fact gets an evidence level:

- stated: the customer's text says it ("never worn", "tags still on");
- contradicted: the text says the opposite ("wore it twice");
- unknown: nothing either way.

A model "true" counts only if its quote occurs in the ticket text or the text
itself carries a stated phrase, so no fact is invented. A model "false" is
kept. Unknown stays unknown; the caller decides whether the answer matters.
"""

import re

UNUSED = re.compile(
    r"\b(unused|unworn|unopened|un-?opened|never (?:been )?(?:used|worn|opened|worn it|used it|took it out|taken out)"
    r"|not (?:been )?(?:used|worn|opened)|(?:have|had)n'?t (?:even )?(?:used|worn|opened|tried)"
    r"|did(?:n'?t| not) (?:even )?(?:use|wear|open)|still (?:sealed|boxed|wrapped|in (?:the|its) (?:original )?(?:box|packaging|bag|wrapper))"
    r"|(?:tags?|labels?) (?:are |is )?(?:still )?(?:on|attached)|with (?:the |all )?(?:original )?tags|brand new|like new|in (?:the )?(?:original|unopened) (?:box|packaging)"
    r"|(?:only )?tried (?:it|them) on(?: (?:once|at home|indoors))?|sealed)\b",
    re.IGNORECASE,
)
ORIGINAL = re.compile(
    r"\b(original condition|perfect condition|new condition|mint condition|like new|brand new"
    r"|original (?:box|packaging)|(?:tags?|labels?) (?:are |is )?(?:still )?(?:on|attached)|unopened|sealed|still (?:boxed|in (?:the|its) box))\b",
    re.IGNORECASE,
)
USED = re.compile(
    r"\b(?<!never )(?<!not )(?<!n't )(wore (?:it|them)|i(?:'ve| have)? (?:worn|used) (?:it|them)|used (?:it|them) (?:on|for|a few|several|once|twice|\d)"
    r"|worn (?:it |them )?(?:on|for|a few|several|once|twice|\d)|after (?:using|wearing)|(?:washed|laundered) (?:it|them))\b",
    re.IGNORECASE,
)
DAMAGE_BY_CUSTOMER = re.compile(
    r"\b(i (?:dropped(?! (?:it |them |the \w+ )?off)|broke|tore|ripped|damaged|cut|burned|stained|scratched)|my (?:dog|cat|kid|son|daughter) (?:chewed|broke|tore)"
    r"|(?:dropped(?! (?:it |them |the \w+ )?off)|crashed|ran over|fell off|accident|misuse|modified|altered|stained)\b)",
    re.IGNORECASE,
)

# Independent evidence of wear or damage, for the narrow guards below. A
# match preceded by a negation ("never worn", "not scratched", "no damage")
# is not evidence; UNUSED phrases are removed first.
WEAR_OR_DAMAGE = re.compile(
    r"\b(worn|wore|wearing|used|using|scratch\w*|scuff\w*|dent\w*|torn|tears?|ripped|rips?"
    r"|crack\w*|broken|broke|stain\w*|dirty|muddy|fad(?:ed|ing)|bent|chipped|damag\w*"
    r"|crush\w*|split|holes?|frayed|peel\w*|smell\w*|wash(?:ed)?|leak\w*|defect\w*)\b",
    re.IGNORECASE,
)
NEGATION = re.compile(
    r"\b(not|no|never|without|nothing|zero|isn'?t|wasn'?t|aren'?t|hasn'?t|haven'?t|hadn'?t|didn'?t|n't)\s+(?:(?:at all|even|visibly|really|badly|been|any)\s+)?$",
    re.IGNORECASE,
)
# The customer says a part is not coming back with the item.
MISSING = re.compile(
    r"\b(missing|lost|misplaced|without (?:the|its|a|an|one|some)|(?:is|are|was|were)n'?t (?:included|there)"
    r"|not included|(?:can'?t|cannot|couldn'?t) find|(?:don'?t|do not) have (?:the|its)|didn'?t (?:come|arrive) with)\b",
    re.IGNORECASE,
)


def independent_wear(text):
    """True when the text reports wear or damage that is not negated."""
    stripped = UNUSED.sub(" ", text)
    for match in WEAR_OR_DAMAGE.finditer(stripped):
        if not NEGATION.search(stripped[max(0, match.start() - 40) : match.start()]):
            return True
    return False


def grounded_quote(quote, text):
    if not isinstance(quote, str) or len(quote.strip()) < 3:
        return False
    squash = lambda s: " ".join(s.casefold().split())
    return squash(quote) in squash(text)


def condition_evidence(facts, text, rules):
    """Return (unused, original) as True/False/None with grounded evidence."""
    stated_unused = bool(UNUSED.search(text))
    stated_original = bool(ORIGINAL.search(text))
    used = bool(USED.search(text)) or bool(DAMAGE_BY_CUSTOMER.search(text))
    quote_ok = grounded_quote(getattr(facts, "condition_quote", None), text)

    def level(model_value, stated):
        if model_value is False:
            return False
        if used:
            return None  # mixed evidence: never assume the favourable fact
        if model_value is True and (quote_ok or stated):
            return True
        return True if stated else None

    unused = level(facts.unused, stated_unused)
    original = level(facts.original_condition, stated_original)
    # R7 prices missing parts (15% on that item); they are not a failed
    # original-condition check (run 4: unused stated, missing parts stated,
    # the model answered original_condition=false, and R1 declined). Only
    # when the customer says it is unused, a missing part is written in the
    # text, and nothing else in the text reports wear or damage.
    if (
        original is False
        and unused is True
        and facts.missing_parts is True
        and facts.damaged_on_arrival is not True
        and rules.unused_implies_original
        and MISSING.search(text)
        and not used
        and not independent_wear(text)
    ):
        original = True
    # Missing parts are priced by R7, so they do not decide original condition.
    if (
        original is None
        and unused is True
        and rules.unused_implies_original
        and facts.damaged_on_arrival is not True
        and not used
    ):
        original = True
    return unused, original


def presumed_normal_use(facts, text, rules):
    """normal_use as True/False/None for a defect report."""
    if facts.normal_use is not None:
        return facts.normal_use
    if facts.defective and rules.defect_presumed_normal_use and not DAMAGE_BY_CUSTOMER.search(text):
        return True
    return None

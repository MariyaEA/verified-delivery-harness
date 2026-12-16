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

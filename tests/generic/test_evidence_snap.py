"""Paraphrased evidence is snapped to its verbatim source sentence only when
the match is unambiguous and every figure is preserved (attempt four: 13
examples rejected as not verbatim)."""
from verified_delivery_harness.generic.analysis import grounded, snap_evidence
from verified_delivery_harness.productkit.spec import Evidence

INDEX = {
    "page:refunds": "Missing items are refunded to the card at the meal's price. Store credits need approval above €300.00.",
    "interview:aoife": "Spoiled items get store credit for the meal, and only with a photo. Without a photo ask for one.",
    "interview:other": "We reply within a day.",
}


def ev(quote, ref="page:refunds"):
    return Evidence(source="policy", ref=ref, quote=quote)


def test_paraphrase_snaps_to_the_source_sentence():
    fixed, moved = snap_evidence([ev("missing items are refunded to the card at the price of the meal")], INDEX)
    assert moved and fixed[0].quote == "Missing items are refunded to the card at the meal's price."
    assert grounded(fixed, INDEX)


def test_wrong_ref_is_searched_across_sources():
    fixed, moved = snap_evidence([ev("Spoiled items get store credit for the meal, only with a photo.", "page:refunds")], INDEX)
    assert moved and fixed[0].ref == "interview:aoife" and fixed[0].source == "interview"


def test_changed_figures_never_snap():
    fixed, moved = snap_evidence([ev("Store credits need approval above €250.00.")], INDEX)
    assert not moved and not grounded(fixed, INDEX)


def test_unrelated_or_short_quotes_stay_rejected():
    for quote in ("Refunds are always instant for loyal customers here.", "card refund"):
        fixed, moved = snap_evidence([ev(quote)], INDEX)
        assert not moved and not grounded(fixed, INDEX)


def test_verbatim_quotes_are_unchanged():
    original = [ev("Store credits need approval above €300.00.")]
    fixed, moved = snap_evidence(original, INDEX)
    assert not moved and fixed == original

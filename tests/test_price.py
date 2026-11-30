"""Offline pricing tests, built from offers that broke earlier versions of the filter."""

import pytest

from claimagent.price.appraisal import art_status, book_flags
from claimagent.price.books import price_book, queries_for
from claimagent.price.fx import Rate
from claimagent.price.items import head_nouns, price_item
from claimagent.price.serp import Offer, currency_of, drop_collector_listings, offer_matches


def offer(title, price, source="Barnes & Noble", condition="new", currency="USD"):
    return Offer(title, source, price, currency, condition, "https://example.com/" + title[:10], "2026-11-29T00:00:00+00:00", "q")


@pytest.mark.parametrize("title,source,ok", [
    ("Hooked by Nir Eyal", "A Novel Idea", True),
    ("Hooked : How to Build Habit-Forming Products", "AbeBooks", True),
    ("Hooked : A Thriller About Love and Other Addictions", "Kinokuniya", False),      # different book
    ("Hooked : comment créer un produit ou un Service qui ancre", "Antoine", False),   # French edition
    ("Hooked (ebook)", "Blackwell's", False),
    ("Hooked: How to Build Habit-Forming Products - Audiobook", "Audible.com", False),
    ("[25+ Copies] Hooked: How to Build Habit-Forming Products", "BookPal", False),
])
def test_hooked_offers(title, source, ok):
    assert offer_matches(offer(title, 10, source), "Hooked: How to Build Habit-Forming Products", "Nir Eyal")[0] is ok


@pytest.mark.parametrize("title,source,ok", [
    ("Sapiens : A Brief History of Humankind", "Barnes & Noble", True),
    ("Sapiens. de Animales a Dioses / Sapiens - a Brief History", "librosinespanol", False),   # Spanish
    ("Yuval Noah Harari - Sapiens - Fűzött", "Barnes & Noble", False),                         # Hungarian
    ("Sapiens: A Brief History of Mankind - Yuval Noah Harari", "ElevenReader", False),        # audio app
])
def test_sapiens_offers(title, source, ok):
    assert offer_matches(offer(title, 10, source), "Sapiens: A Brief History of Humankind", "Yuval Noah Harari")[0] is ok


def test_ikigai_foreign_and_spinoff_editions_rejected():
    t, a = "Ikigai: The Japanese Secret to a Long and Happy Life", "Héctor García"
    assert offer_matches(offer("Ikigai", 12.45, "Walmart"), t, a)[0]
    for bad in ["Ikigai for Teens (Gujarati Edition) by Hector Garcia", "Ikigai - Nova edição", "Ikigai Payana (Kannada Version of Ikigai Journey)"]:
        assert not offer_matches(offer(bad, 10), t, a)[0], bad


def test_collector_listings_dropped_using_lower_quartile():
    assert drop_collector_listings([19.73, 132.65, 155.51, 18.86, 19.23]) == [19.73, 18.86, 19.23]
    assert drop_collector_listings([3.74, 5.45, 458.03, 549.64, 1145.08]) == [3.74, 5.45]


def test_currency_and_queries():
    assert currency_of("£9.99", "USD") == "GBP" and currency_of("$5", "GBP") == "USD"
    q = queries_for("Hooked: How to Build Habit-Forming Products", "Nir Eyal")
    assert q[0] == "Hooked Nir Eyal" and all(":" not in x for x in q)


class FakeSerp:
    def __init__(self, by_market):
        self.by_market = by_market

    def shopping(self, q, country, currency):
        return self.by_market.get(country, [])


class FakeFX:
    def rate(self, base, quote):
        return Rate(base, quote, 1.25, "2026-11-28", "https://api.frankfurter.dev/v1/latest?from=GBP&to=USD")


def test_price_book_local_median_and_converted_fallback():
    t, a = "Sapiens: A Brief History of Humankind", "Yuval Noah Harari"
    us = [offer("Sapiens : A Brief History of Humankind", p) for p in (19.99, 21.99, 23.15)]
    p = price_book(t, a, "US", "USD", FakeSerp({"US": us}), FakeFX())
    assert p.replacement.amount == 21.99 and not p.replacement.converted and p.replacement.url and p.replacement.retrieved_at
    assert p.used.amount is None and "no matching used offer" in " ".join(p.notes)
    gb = [offer("Sapiens : A Brief History of Humankind", 10.0, condition="pre-owned", currency="GBP")]
    p2 = price_book(t, a, "US", "USD", FakeSerp({"US": us, "GB": gb}), FakeFX())
    assert p2.used.converted and p2.used.amount == 12.5 and p2.used.original_currency == "GBP" and p2.used.fx_date


def test_appraisal_and_exclusion_flags():
    facts = [{"kind": "edition", "subject": "Hooked", "fact": "that one is a signed first edition"},
             {"kind": "exclusion", "subject": "When to Jump", "fact": "library book, not mine"}]
    assert book_flags("Hooked: How to Build Habit-Forming Products", "A1", facts, 20, 250)["needs_appraisal"]
    assert book_flags("When to Jump", "A1", facts, 20, 250)["excluded"]
    assert book_flags("Sapiens", "A1", facts, 400, 250)["needs_appraisal"]          # over the value threshold
    assert not any(book_flags("Sapiens", "A1", facts, 20, 250).values())


def test_art_defaults_to_appraisal_unless_print():
    assert art_status("framed picture", [])[0] == "needs_appraisal"
    assert art_status("framed picture", [{"kind": "art_status", "subject": "A2", "fact": "it's a print"}])[0] == "print"
    assert art_status("framed picture", [{"kind": "art_status", "subject": "A2", "fact": "an original oil"}])[0] == "needs_appraisal"


def test_item_pricing_branded_range_unpriced_and_art():
    assert "iron" in head_nouns("Black+Decker Easy Steam compact iron in retail box")
    assert "desk" in head_nouns("wooden desk with black metal legs")
    serp = FakeSerp({"US": [offer("Levoit Classic 300S Humidifier", p, "Target") for p in (39.99, 44.99, 49.99)]
                           + [offer("Levoit humidifier replacement filter", 9.99)]})
    branded = price_item({"category": "appliance", "description": "Levoit humidifier in retail box", "brand_model": "Levoit"},
                         "US", "USD", serp, FakeFX(), [])
    assert branded.status == "priced" and branded.low == branded.high == 44.99      # the filter part is excluded
    lamps = FakeSerp({"US": [offer(f"Floor Lamp model {i}", p) for i, p in enumerate((40, 60, 80, 100, 150))]})
    rng = price_item({"category": "lamp", "description": "silver floor lamp", "brand_model": ""}, "US", "USD", lamps, FakeFX(), [])
    assert rng.status == "range" and rng.low < rng.high and rng.low_offer["url"] and rng.high_offer["url"]
    none = price_item({"category": "decor", "description": "shrine box", "brand_model": ""}, "US", "USD", FakeSerp({}), FakeFX(), [])
    assert none.status == "unpriced" and none.low is None
    art = price_item({"category": "framed_art", "description": "framed picture", "brand_model": ""}, "US", "USD", lamps, FakeFX(), [])
    assert art.status == "needs_appraisal" and art.low is None


def test_foreign_edition_sellers_rejected():
    t, a = "Thinking, Fast and Slow", "Daniel Kahneman"
    assert not offer_matches(offer("Thinking, Fast and Slow by Daniel Kahneman", 54.77, "Online Persian Store"), t, a)[0]
    assert not offer_matches(offer("Sapiens: A Brief History of Humankind", 9.0, "Raniim’s Library - مكتبة رَنيّم"),
                             "Sapiens: A Brief History of Humankind", "Yuval Noah Harari")[0]
    assert offer_matches(offer("Thinking, Fast and Slow by Daniel Kahneman", 18.0, "Barnes & Noble"), t, a)[0]


def test_single_new_offer_is_not_a_replacement_price():
    t, a = "Ikigai: The Japanese Secret to a Long and Happy Life", "Héctor García"
    p = price_book(t, a, "US", "USD", FakeSerp({"US": [offer("Ikigai", 2.68, "Walmart")]}), FakeFX())
    assert p.replacement.amount is None


def test_marketplace_new_listings_do_not_set_replacement_cost():
    t, a = "Sapiens: A Brief History of Humankind", "Yuval Noah Harari"
    offers = [offer("Sapiens: a Brief History of Humankind", 4.0, "Whatnot"),
              offer("Sapiens. A Brief History of Humankind - Yuval Noah Harari", 9.99, "eBay"),
              offer("Sapiens : A Brief History of Humankind", 21.99, "Barnes & Noble"),
              offer("Sapiens : A Brief History of Humankind", 23.15, "Adhyayan Books")]
    p = price_book(t, a, "US", "USD", FakeSerp({"US": offers}), FakeFX())
    assert p.replacement.amount == 22.57 or 21.99 <= p.replacement.amount <= 23.15


def test_bookshelf_needs_several_offers_and_rejects_custom_installs():
    # Sweep 20261129-035600: 40 offers, only "...Display Shelves Custom ... on-site installation" matched
    # (the description's last word, "shelves"), and one listing became a $5,043 "range".
    desc = "tall metal frame standing bookshelf with dark wood shelves"
    assert {"bookshelf", "bookcase", "shelf"} <= head_nouns(desc)
    custom = offer("Mushroom Tree Bookshelf with Tiered Wooden Display Shelves Custom / Yes, I need on-site installation", 5043.0, "Wrydeco")
    one = price_item({"category": "shelving", "description": desc, "brand_model": ""}, "US", "USD",
                     FakeSerp({"US": [custom, offer("5-Tier Industrial Bookshelf, Metal Frame", 89.99, "Walmart")]}), FakeFX(), [])
    assert one.status == "unpriced" and one.low is None and "at least 3" in " ".join(one.notes)
    shelves = [offer(f"Industrial Bookshelf 5-Tier model {i}", p, "Walmart") for i, p in enumerate((79.99, 99.99, 129.0, 149.0))]
    rng = price_item({"category": "shelving", "description": desc, "brand_model": ""}, "US", "USD",
                     FakeSerp({"US": shelves + [custom]}), FakeFX(), [])
    assert rng.status == "range" and rng.offers_used == 4 and rng.high < 200


def test_branded_item_needs_two_offers():
    one = price_item({"category": "electronics", "description": "black bluetooth speaker", "brand_model": "JBL"}, "US", "USD",
                     FakeSerp({"US": [offer("JBL Flip 6 Bluetooth Speaker", 99.95, "Target")]}), FakeFX(), [])
    assert one.status == "unpriced" and one.low is None


def test_serpapi_errors_never_show_the_key(monkeypatch):
    import httpx
    from claimagent.price.serp import Serp, SerpUnavailable

    def handler(request):
        return httpx.Response(429, json={"error": "out of searches"})

    s = Serp(None, api_key="SECRET-KEY-123")
    s.client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(SerpUnavailable) as e:
        s.shopping("Hooked Nir Eyal", "US", "USD")
    assert "SECRET-KEY-123" not in str(e.value) and "429" in str(e.value)

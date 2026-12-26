"""The "left in the source language" rule. Every accepted pair is a real one that wrongly held an article back."""

import pytest

from marsad.ai.tasks import deterministic_issues, recheck
from marsad.fetch.rss import parse_feed


def high(en, ar):
    return [i for i in deterministic_issues([en], [ar], []) if i["severity"] == "high"]


@pytest.mark.parametrize("en,ar", [
    ("Hosts: Sheena Chestnut Greitens and Ryan Vest",
     "المضيفان: شينا تشيستنت غريتنز (Sheena Chestnut Greitens) ورايان فيست (Ryan Vest)"),
    ("YouTube · Spotify · Apple Podcasts · Amazon Music",
     "يوتيوب (YouTube) · سبوتيفاي (Spotify) · أبل بودكاست (Apple Podcasts) · أمازون ميوزك (Amazon Music)"),
    ("Digital Object Identifier (DOI)", "معرّف الكائن الرقمي (Digital Object Identifier - DOI)"),
    ("The article discussed is Cold War Coda: Ukrainian Denuclearization and Central European Security, 1991–2000.",
     "المقال قيد النقاش هو: «خاتمة الحرب الباردة: نزع السلاح النووي الأوكراني وأمن وسط أوروبا، 1991–2000» "
     "(Cold War Coda: Ukrainian Denuclearization and Central European Security, 1991–2000)."),
    ("Source: IMF, “Special Drawing Rights Valuation,” https://www.imf.org/external/np/fin/data/rms_sdrv.aspx",
     "المصدر: صندوق النقد الدولي (IMF)، «تقييم حقوق السحب الخاصة»، https://www.imf.org/external/np/fin/data/rms_sdrv.aspx"),
    ("https://www.imf.org/external/np/fin/data/rms_sdrv.aspx", "https://www.imf.org/external/np/fin/data/rms_sdrv.aspx"),
])
def test_names_in_brackets_and_links_are_not_missing_translation(en, ar):
    assert high(en, ar) == []


SENTENCE = "Allied planners have spent the past decade preparing for a war the adversary has no intention of fighting."


@pytest.mark.parametrize("ar", [
    SENTENCE,
    f"({SENTENCE})",
    f"الترجمة: ({SENTENCE})",
    "أمضى المخططون the past decade preparing for a war the adversary has no intention of fighting.",
    "",
])
def test_untranslated_text_is_still_caught(ar):
    assert len(high(SENTENCE, ar)) == 1


def test_recheck_applies_new_rules_and_keeps_the_judge():
    old = {"score": 70, "high": 1, "judge": True, "issues": [
        {"paragraph_id": 0, "kind": "omission", "severity": "high", "detail_ar": "قاعدة قديمة"},
        {"paragraph_id": 0, "kind": "meaning", "severity": "medium", "detail_ar": "ملاحظة المدقق", "by": "judge"}]}
    new = recheck(old, ["Producer: Jordan Morning"], ["المنتج: جوردان مورنينغ (Jordan Morning)"], [])
    assert new["high"] == 0 and new["judge"] is True and [i["by"] for i in new["issues"]] == ["judge"]
    assert recheck(old, [SENTENCE], [SENTENCE], [])["high"] == 1


def test_feed_titles_are_decoded():
    feed = ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>x</title><entry><title type="html">'
            '<![CDATA[North Korea&#8217;s &#8220;Elite&#8221;]]></title><link href="https://x.test/a"/></entry></feed>')
    assert parse_feed(feed.encode())[0].title == "North Korea’s “Elite”"

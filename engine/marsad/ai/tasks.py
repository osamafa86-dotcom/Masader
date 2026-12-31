"""The four AI tasks: classify, summarize, translate (chunked) and QA."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from marsad.ai import prompts, schemas
from marsad.ai.glossary import Term, as_prompt, relevant_terms
from marsad.ai.llm import LLM, LLMResult
from marsad.arabic import loose_form, normalize_ar
from marsad.config import Settings
from marsad.lang import script_of


@dataclass
class DocInput:
    title: str
    paragraphs: list[str]
    source_name: str = ""
    authors: list[str] = field(default_factory=list)
    abstract: str | None = None
    language: str = "en"


class TranslationIncomplete(Exception):
    def __init__(self, missing: list[int]):
        super().__init__(f"model did not return paragraphs {missing}")
        self.missing = missing


def _dump(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _words(text: str) -> int:
    return len(text.split())


# ---------------------------------------------------------------- classify
CATCH_ALL = {"usa", "doctrine"}  # nearly every item touches these two, so they take only what is about them


def sections_from(weights: dict[str, int]) -> dict:
    """Where an item is filed. A section takes what is about it and what studies it among others."""
    def pick(known: list[str], limit: int) -> list[str]:
        kept = [(w, slug) for slug, w in weights.items() if slug in known and (w == 3 or (w == 2 and slug not in CATCH_ALL))]
        return [slug for _, slug in sorted(kept, key=lambda x: -x[0])][:limit]
    return {"countries": pick(schemas.COUNTRIES, 4), "files": pick(schemas.FILES, 3), "section_weights": weights}


def clean_sections(d: dict) -> dict:
    """The model's answer as sections: known slugs and weights only, each slug once."""
    weights: dict[str, int] = {}
    for entries, known in ((d.get("countries"), schemas.COUNTRIES), (d.get("files"), schemas.FILES)):
        for e in entries or []:
            if isinstance(e, dict) and e.get("slug") in known and e.get("weight") in (1, 2, 3):
                weights[e["slug"]] = max(e["weight"], weights.get(e["slug"], 0))
    return sections_from(weights)


def file_item(llm: LLM, payload: dict, settings: Settings) -> tuple[dict, LLMResult]:
    """Country and file placement alone, for items classified before the site was organised this way."""
    res = llm.json(task="sections", model=settings.model_classify, system=prompts.SECTIONS, user=_dump(payload),
                   schema=schemas.SECTIONS, max_tokens=1000, effort=settings.effort_classify)
    return clean_sections(res.data), res


def classify(llm: LLM, doc: DocInput, settings: Settings) -> tuple[dict, LLMResult]:
    opening, count = [], 0
    for p in doc.paragraphs:
        opening.append(p)
        count += _words(p)
        if count > 1500:
            break
    payload = {"title": doc.title, "source": doc.source_name, "abstract": doc.abstract or "", "source_language": doc.language,
               "opening_text": "\n\n".join(opening), "total_words": sum(_words(p) for p in doc.paragraphs)}
    res = llm.json(task="classify", model=settings.model_classify, system=prompts.CLASSIFY, user=_dump(payload),
                   schema=schemas.CLASSIFICATION, max_tokens=2000, effort=settings.effort_classify)
    d = res.data
    data = {
        "topics": [t for t in d.get("topics", []) if t in schemas.TOPICS][:3],
        "regions": [r for r in d.get("regions", []) if r in schemas.REGIONS][:3],
        **clean_sections(d),
        "doc_type": d.get("doc_type") if d.get("doc_type") in schemas.DOC_TYPES else "commentary",
        "importance": min(5, max(1, int(d.get("importance", 3)))),
        "in_scope": d.get("in_scope") is not False,
        "keywords_en": [k for k in d.get("keywords_en", []) if isinstance(k, str)][:8],
    }
    return data, res


# ---------------------------------------------------------------- summarize
MAX_SUMMARY_INPUT_WORDS = 30000


def limit_quotes(quotes: list[dict], max_words: int) -> list[dict]:
    kept, total = [], 0
    for q in quotes[:3]:
        n = _words(q.get("en", ""))
        if not n or total + n > max_words:
            continue
        kept.append({"en": q["en"].strip(), "ar": q.get("ar", "").strip()})
        total += n
    return kept


def summarize(llm: LLM, doc: DocInput, terms: list[Term], settings: Settings) -> tuple[dict, LLMResult]:
    paragraphs, count = [], 0
    for p in doc.paragraphs:
        if count + _words(p) > MAX_SUMMARY_INPUT_WORDS:
            break
        paragraphs.append(p)
        count += _words(p)
    text = "\n\n".join(paragraphs)
    payload = {"title": doc.title, "source": doc.source_name, "authors": doc.authors, "abstract": doc.abstract or "",
               "text": text, "truncated": len(paragraphs) < len(doc.paragraphs), "abstract_only": not doc.paragraphs,
               "source_language": doc.language,
               "glossary": as_prompt(relevant_terms(f"{doc.title}\n{doc.abstract or ''}\n{text}", terms))}
    res = llm.json(task="summarize", model=settings.model_summarize, system=prompts.SUMMARIZE, user=_dump(payload),
                   schema=schemas.SUMMARY, max_tokens=8000, effort=settings.effort_translate)
    d = dict(res.data)
    d["key_points_ar"] = [p for p in d.get("key_points_ar", []) if p.strip()][:7]
    d["recommendations_ar"] = [p for p in d.get("recommendations_ar", []) if p.strip()][:7]
    d["quotes"] = limit_quotes(d.get("quotes", []), settings.max_quote_words)
    if not doc.paragraphs:  # abstract-only: at most one quote, and it must come from the abstract itself
        abstract = (doc.abstract or "").lower()
        d["quotes"] = [q for q in d["quotes"] if q["en"].lower().strip(" .\"'“”") in abstract][:1]
        d["abstract_only"] = True
    d["new_terms"] = [t for t in d.get("new_terms", []) if t.get("en") and t.get("ar")][:15]
    return d, res


# ---------------------------------------------------------------- walkthrough
WALKTHROUGH_MIN_WORDS = 500  # a shorter original is covered by the summary
WALKTHROUGH_SHARE, WALKTHROUGH_MAX_WORDS = 0.25, 900  # an account of the work, never long enough to stand in for it


def walkthrough_target(source_words: int) -> int:
    return min(WALKTHROUGH_MAX_WORDS, round(source_words * WALKTHROUGH_SHARE))


def _foreign_numbers(text: str, source: set[str]) -> list[str]:
    """Numbers of two digits or more that the original does not contain. Small ones are often words there ("three")."""
    return sorted(n for n in _numbers(text) - source if len(n.replace(".", "")) > 1)


def _drop_sentences(text: str, numbers: list[str]) -> str:
    paragraphs = [" ".join(s for s in re.split(r"(?<=[.؟!])\s+", p) if not set(numbers) & _numbers(s)) for p in text.split("\n\n")]
    return "\n\n".join(p for p in paragraphs if p.strip())


def walkthrough(llm: LLM, doc: DocInput, summary: dict, terms: list[Term], settings: Settings) -> tuple[list[dict], list[LLMResult]]:
    """A longer account, in our own words, of an original whose translation we may not publish. Empty when it is short or
    when the answer runs so long that it would come close to replacing the original."""
    text = " ".join(" ".join(doc.paragraphs).split()[:MAX_SUMMARY_INPUT_WORDS])
    source_words = _words(text)
    if source_words < WALKTHROUGH_MIN_WORDS:
        return [], []
    source_numbers = _numbers(f"{doc.title} {doc.abstract or ''} {text}")
    target = walkthrough_target(source_words)
    payload = {"title": doc.title, "source": doc.source_name, "authors": doc.authors, "source_language": doc.language,
               "target_words": target, "published_summary": {k: summary.get(k) for k in ("thesis_ar", "key_points_ar", "evidence_ar")},
               "text": "\n\n".join(doc.paragraphs) if source_words < MAX_SUMMARY_INPUT_WORDS else text,
               "glossary": as_prompt(relevant_terms(f"{doc.title}\n{text}", terms))}
    calls: list[LLMResult] = []
    sections, wrong = [], []
    for _ in range(2):
        res = llm.json(task="walkthrough", model=settings.model_summarize, system=prompts.WALKTHROUGH,
                       user=_dump({**payload, **({"forbidden_numbers": wrong} if wrong else {})}),
                       schema=schemas.WALKTHROUGH, max_tokens=16000, effort=settings.effort_translate)
        calls.append(res)
        sections = [{"heading_ar": x["heading_ar"].strip(), "text_ar": x["text_ar"].strip()} for x in res.data.get("sections", [])
                    if x.get("heading_ar", "").strip() and x.get("text_ar", "").strip()][:7]
        wrong = _foreign_numbers(" ".join(x["text_ar"] for x in sections), source_numbers)
        length = sum(_words(x["text_ar"]) for x in sections)
        if not wrong and length <= target * 1.3:
            return sections, calls
        payload["target_words"] = round(target * 0.8)  # told to be shorter, it comes out near the real target
    if length > target * 1.5:
        return [], calls
    kept = [{**x, "text_ar": _drop_sentences(x["text_ar"], wrong)} for x in sections]
    return [x for x in kept if x["text_ar"]], calls


# ---------------------------------------------------------------- translate
@dataclass
class TranslationResult:
    paragraphs: list[str]
    notes: list[dict]
    calls: list[LLMResult]

    @property
    def cost_usd(self) -> float:
        return sum(c.cost_usd for c in self.calls)


def chunk_ids(paragraphs: list[str], max_words: int) -> list[list[int]]:
    chunks: list[list[int]] = [[]]
    count = 0
    for i, p in enumerate(paragraphs):
        n = _words(p)
        if chunks[-1] and count + n > max_words:
            chunks.append([])
            count = 0
        chunks[-1].append(i)
        count += n
    return [c for c in chunks if c]


def translation_request(doc: DocInput, ids: list[int], terms: list[Term], context_ar: str,
                        settings: Settings) -> dict:
    """The exact request used both synchronously and in batches."""
    chunk_text = "\n".join(doc.paragraphs[i] for i in ids)
    payload = {"title": doc.title, "context_summary_ar": context_ar, "source_language": doc.language,
               "glossary": as_prompt(relevant_terms(f"{doc.title}\n{chunk_text}", terms)),
               "paragraphs": [{"id": i, "en": doc.paragraphs[i]} for i in ids]}
    words = sum(_words(doc.paragraphs[i]) for i in ids)
    return {"model": settings.model_translate, "system": prompts.TRANSLATE, "user": _dump(payload),
            "schema": schemas.TRANSLATION, "max_tokens": min(64000, 4000 + words * 6), "effort": settings.effort_translate}


def parse_translation(data: dict, ids: list[int]) -> tuple[dict[int, str], list[dict]]:
    wanted = set(ids)
    got = {p["id"]: p["ar"].strip() for p in data.get("paragraphs", [])
           if p.get("id") in wanted and p.get("ar", "").strip()}
    notes = [n for n in data.get("notes", []) if n.get("id") in wanted and n.get("note_ar")]
    return got, notes


def _translate_ids(llm: LLM, doc: DocInput, ids: list[int], terms: list[Term], context_ar: str,
                   settings: Settings) -> tuple[dict[int, str], list[dict], LLMResult]:
    res = llm.json(task="translate", **translation_request(doc, ids, terms, context_ar, settings))
    got, notes = parse_translation(res.data, ids)
    return got, notes, res


def complete_translation(llm: LLM, doc: DocInput, got: dict[int, str], notes: list[dict], terms: list[Term],
                         settings: Settings, context_ar: str = "") -> TranslationResult:
    """Fill in whatever is missing from partial (e.g. batch) results with one synchronous retry."""
    calls: list[LLMResult] = []
    missing = [i for i in range(len(doc.paragraphs)) if i not in got]
    if missing:
        retry, n2, res = _translate_ids(llm, doc, missing, terms, context_ar, settings)
        calls.append(res)
        got, notes = {**got, **retry}, notes + n2
        still = [i for i in missing if i not in got]
        if still:
            raise TranslationIncomplete(still)
    return TranslationResult(paragraphs=[got[i] for i in range(len(doc.paragraphs))], notes=notes, calls=calls)


def translate_one(llm: LLM, doc: DocInput, index: int, terms: list[Term], settings: Settings,
                  context_ar: str = "") -> tuple[str, list[dict], LLMResult]:
    """Translate a single paragraph, keeping its real id so the model sees its position."""
    got, notes, res = _translate_ids(llm, doc, [index], terms, context_ar, settings)
    if index not in got:
        raise TranslationIncomplete([index])
    return got[index], notes, res


def translate(llm: LLM, doc: DocInput, terms: list[Term], settings: Settings, context_ar: str = "") -> TranslationResult:
    out: dict[int, str] = {}
    notes: list[dict] = []
    calls: list[LLMResult] = []
    chunks = list(chunk_ids(doc.paragraphs, settings.chunk_words))
    with ThreadPoolExecutor(max_workers=settings.translate_threads) as pool:  # the parts do not depend on each other
        first = list(pool.map(lambda ids: _translate_ids(llm, doc, ids, terms, context_ar, settings), chunks))
    for ids, (got, n, res) in zip(chunks, first):
        calls.append(res)
        notes += n
        missing = [i for i in ids if i not in got]
        if missing:  # one retry, only for the paragraphs that came back missing or empty
            retry, n2, res2 = _translate_ids(llm, doc, missing, terms, context_ar, settings)
            calls.append(res2)
            notes += n2
            got.update(retry)
            still = [i for i in missing if i not in got]
            if still:
                raise TranslationIncomplete(still)
        out.update(got)
    return TranslationResult(paragraphs=[out[i] for i in range(len(doc.paragraphs))], notes=notes, calls=calls)


# ---------------------------------------------------------------- QA
NUMBER = re.compile(r"(?<![A-Za-z\d])\d[\d,.]*\d(?![A-Za-z])|(?<![A-Za-z\d])\d(?![A-Za-z\d])")
LATIN = re.compile(r"[A-Za-z]")
ARABIC = re.compile(r"[؀-ۿ]")
URL = re.compile(r"(?:https?://|www\.|doi:\s*)[^\s؛،]+", re.I)
GLOSS = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
SEVERITY_WEIGHT = {"high": 15, "medium": 5, "low": 1}


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER.findall(text)}


def _left_untranslated(src: str, tgt: str, source_script: re.Pattern) -> bool:
    """True when much of the paragraph is still in the source language.

    The translator is told to put the original name or title in brackets after the Arabic, and links stay as they are:
    neither is a sign of missing translation. The second test catches a paragraph that is only bracketed original text."""
    tgt = URL.sub(" ", tgt)
    arabic = len(ARABIC.findall(tgt))
    body = GLOSS.sub(lambda m: m[0] if ARABIC.search(m[0]) else " ", tgt)
    leftover = len(source_script.findall(body))
    if leftover and leftover / (leftover + arabic) > 0.4:
        return True
    return arabic < 0.25 * len(source_script.findall(URL.sub(" ", src)))


def _has_term(ar_text: str, term: Term) -> bool:
    haystack = loose_form(ar_text)
    return any(loose_form(form) in haystack for form in (term.ar, *term.variants) if form)


def deterministic_issues(en: list[str], ar: list[str | None], terms: list[Term], lang: str = "en") -> list[dict]:
    issues: list[dict] = []
    source_script = script_of(lang)
    if len(en) != len(ar):
        issues.append({"paragraph_id": -1, "kind": "omission", "severity": "high",
                       "detail_ar": f"عدد الفقرات المترجمة ({len(ar)}) لا يطابق الأصل ({len(en)})."})
    for i, src in enumerate(en):
        tgt = ar[i] if i < len(ar) else None
        if not tgt or not tgt.strip():
            issues.append({"paragraph_id": i, "kind": "omission", "severity": "high", "detail_ar": "الفقرة غير مترجمة."})
            continue
        if _left_untranslated(src, tgt, source_script):
            issues.append({"paragraph_id": i, "kind": "omission", "severity": "high",
                           "detail_ar": "نسبة كبيرة من الفقرة بقيت بلغة الأصل."})
        missing_numbers = _numbers(src) - _numbers(normalize_ar(tgt))
        if missing_numbers:
            issues.append({"paragraph_id": i, "kind": "number", "severity": "medium",
                           "detail_ar": "أرقام في الأصل غير موجودة في الترجمة: " + "، ".join(sorted(missing_numbers))})
        for term in relevant_terms(src, terms):
            if not _has_term(tgt, term):
                issues.append({"paragraph_id": i, "kind": "terminology", "severity": "medium",
                               "detail_ar": f"المصطلح «{term.en}» لم يُترجم بالصيغة المعتمدة «{term.ar}»."})
        if len(src.split()) >= 25 and lang != "zh":  # character ratios are meaningless for Chinese
            ratio = len(tgt) / max(1, len(src))
            if ratio < 0.45 or ratio > 1.8:
                issues.append({"paragraph_id": i, "kind": "omission" if ratio < 0.45 else "addition",
                               "severity": "medium", "detail_ar": f"طول الترجمة غير متناسب مع الأصل (نسبة {ratio:.2f})."})
    return issues


def _dedupe_terms(issues: list[dict]) -> list[dict]:
    """Drop exact duplicate issues (the same term can match twice through plural forms)."""
    seen, out = set(), []
    for it in issues:
        key = (it["paragraph_id"], it["kind"], it["detail_ar"])
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def qa_check(en: list[str], ar: list[str | None], terms: list[Term], settings: Settings,
             llm: LLM | None = None, lang: str = "en") -> tuple[dict, LLMResult | None]:
    issues = _dedupe_terms(deterministic_issues(en, ar, terms, lang))
    judge_res = None
    if llm is not None and settings.qa_llm_judge:
        payload = {"glossary": as_prompt(relevant_terms("\n".join(en), terms)),
                   "paragraphs": [{"id": i, "en": e, "ar": ar[i] if i < len(ar) else ""} for i, e in enumerate(en)]}
        judge_res = llm.json(task="qa_judge", model=settings.model_judge, system=prompts.JUDGE, user=_dump(payload),
                             schema=schemas.JUDGE, max_tokens=8000, effort="medium")
        for it in judge_res.data.get("issues", []):
            issues.append({**it, "by": "judge"})
    return _report(issues, judge_res is not None), judge_res


def _report(issues: list[dict], judge: bool) -> dict:
    score = max(0, 100 - sum(SEVERITY_WEIGHT.get(i["severity"], 1) for i in issues))
    return {"score": score, "issues": issues, "judge": judge, "high": sum(1 for i in issues if i["severity"] == "high")}


def recheck(old: dict, en: list[str], ar: list[str | None], terms: list[Term], lang: str = "en") -> dict:
    """The report with today's rules applied again. What the model judge found stays; no model is called."""
    judged = [i for i in old.get("issues", []) if i.get("by") == "judge"]
    return _report(_dedupe_terms(deterministic_issues(en, ar, terms, lang)) + judged, bool(old.get("judge")))

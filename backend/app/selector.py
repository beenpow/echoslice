"""Choose shadowing clips from a talk: Gemini picks sentence ranges, the server validates them."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass

from app import config
from app.db import gemini_calls_today, log_gemini_call
from app.segments import Cue, Sentence, fit_range, format_for_llm, make_window, overlaps

log = logging.getLogger("echoslice.selector")


class SelectorUnavailable(RuntimeError):
    """Gemini cannot be used right now (no key, daily limit, API error)."""


@dataclass(frozen=True)
class Pick:
    i: int
    j: int
    difficulty: str | None
    reason: str | None


_SYSTEM = """You select passages from a TED talk transcript for English shadowing practice \
(the learner plays a short clip on loop and speaks along with the speaker, copying rhythm, \
stress and intonation).

The transcript is a list of numbered sentences: [index] (duration in seconds) text.
A blank line is a paragraph break. A line "=== BREAK ... ===" is applause, music or video; \
a passage must never cross it.

Propose up to {n} passages, best first. Each passage is a run of consecutive sentences given by the index \
of its first and last sentence. Add up the sentence durations: the total must be between \
{min_sec:.0f} and {max_sec:.0f} seconds, ideally about {target_sec:.0f}. Shorter and tighter \
is better than longer; never exceed {max_sec:.0f} seconds.

A good passage:
- stands alone: someone who hears ONLY these sentences, with no idea what came before, \
understands who and what is being talked about. It starts where an idea starts and ends where it lands
- is natural spoken English with phrasing and sentence patterns the learner could reuse in \
everyday or professional conversation
- has a steady, speakable flow: mostly sentences under about 25 words, clear clause structure
- carries some feeling or emphasis, so there is intonation worth imitating

Avoid passages that:
- open by pointing back at something said earlier. Typical signs in the first sentence: \
"Which is why...", "That's why...", "So this...", "Now, what is going on here?", \
"The right way to look at this...", or a "he / she / they / it / this / that / here / there" \
whose meaning is only clear from earlier sentences
- end mid-argument
- are mostly lists of names, numbers, dates, statistics or technical jargon
- depend on slides, props, video or audience interaction ("as you can see here")
- contain (Laughter) in the middle, quoted dialogue in several voices, singing or non-English text
- are opening pleasantries, thank-yous or closing remarks

Quality matters more than quantity: return fewer than {n}, or none, if the talk does not \
have passages that meet the bar. Passages must not overlap each other.

For each passage give:
- difficulty: easy / medium / hard for this learner to shadow (speed, sentence length, vocabulary)
- reason: one short sentence on why it is worth shadowing

Learner: {learner}"""


EXTRA_CANDIDATES = 3  # ask for more than needed; some are discarded by the checks


def _schema(k: int) -> dict:
    return {
        "type": "object",
        "properties": {
            "clips": {
                "type": "array",
                "maxItems": k,
                "items": {
                    "type": "object",
                    "properties": {
                        "start": {"type": "integer"},
                        "end": {"type": "integer"},
                        "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["start", "end", "difficulty", "reason"],
                },
            }
        },
        "required": ["clips"],
    }


def build_prompt(
    *,
    title: str,
    speaker: str,
    cues: list[Cue],
    sentences: list[Sentence],
    k: int,
    taken: list[tuple[float, float]],
    liked: list[str],
    disliked: list[str],
) -> tuple[str, str]:
    system = _SYSTEM.format(
        n=k + EXTRA_CANDIDATES,
        min_sec=config.CLIP_MIN_SEC + 3,
        max_sec=config.CLIP_PROMPT_MAX_SEC,
        target_sec=config.CLIP_TARGET_SEC,
        learner=config.LEARNER_PROFILE,
    )
    parts = [f"Talk: {title}" + (f" ({speaker})" if speaker else "")]

    used = [s.index for s in sentences if any(overlaps(s.start, s.end, a, b) for a, b in taken)]
    if used:
        parts.append(f"Already used, do not pick these sentence indices: {used}")
    if liked:
        parts.append("Passages the learner rated highly before:\n" + "\n".join(f"- {t}" for t in liked))
    if disliked:
        parts.append("Passages the learner rated poorly before:\n" + "\n".join(f"- {t}" for t in disliked))

    parts.append("Transcript:\n" + format_for_llm(cues, sentences))
    return system, "\n\n".join(parts)


def _retry_delay(msg: str) -> float:
    m = re.search(r"retryDelay'\s*:\s*'(\d+)s'", msg) or re.search(r"retry in\s+(\d+)", msg, re.IGNORECASE)
    return float(m.group(1)) if m else 2.0


def _generate_json(system: str, user: str, schema: dict) -> dict:
    from google import genai

    client = genai.Client(api_key=config.GEMINI_API_KEY)
    cfg = {
        "system_instruction": system,
        "response_mime_type": "application/json",
        "response_schema": schema,
        "temperature": 0.2,
    }
    resp = None
    for attempt in range(3):
        try:
            resp = client.models.generate_content(model=config.SUPPLY_MODEL, contents=user, config=cfg)
            break
        except Exception as e:
            msg = str(e)
            rate_limited = "429" in msg or "RESOURCE_EXHAUSTED" in msg
            overloaded = "503" in msg or "UNAVAILABLE" in msg
            if attempt == 2 or not (rate_limited or overloaded):
                raise
            time.sleep(min(_retry_delay(msg), 15.0) if rate_limited else 5.0 * (attempt + 1))

    data = json.loads(resp.text or "{}")
    return data if isinstance(data, dict) else {}


def _call_gemini(system: str, user: str, k: int) -> list[dict]:
    clips = _generate_json(system, user, _schema(k)).get("clips")
    return clips if isinstance(clips, list) else []


_VERIFY_SYSTEM = """You will read short passages cut out of longer talks. Imagine each one is played \
to a listener who has heard NOTHING else: no title, no earlier sentences, no slides.

For each passage, judge one thing: can that listener tell what the passage is about and follow it?

Verdicts:
- "clear": a first-time listener follows it without effort.
- "minor": there is a small loose end (one word pointing outside the passage, an unexplained \
name), but the listener still understands the point of the passage.
- "lost": the listener cannot tell what is being talked about, usually because the OPENING \
depends on something they did not hear.

Typical "lost" cases:
- the subject is a bare pronoun that is never explained: "It's usually suffered quietly and privately."
- the opening continues or answers something unheard: "Which is why...", "Now, what is going on here?", \
"Why are all of these people in such a dark place?", "The right way to look at this is..."
- the passage revolves around a thing that was introduced earlier: "that calendar", "the monkey"

These are NOT problems:
- "this" / "that" / "these" used as an ordinary determiner for something the phrase itself \
introduces: "I had this little epiphany", "these same systems" right after systems were mentioned
- a pronoun whose meaning the passage itself gives, even one sentence later
- general "we", "you", "I", "they" meaning people in general or an obvious group
- starting with "So", "And", "But", "Now" when the sentence is understandable anyway

Return for each passage its index, the verdict, and for "minor" or "lost" the exact words \
that cause it (empty string for "clear")."""

_VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["clear", "minor", "lost"]},
                    "problem": {"type": "string"},
                },
                "required": ["index", "verdict", "problem"],
            },
        }
    },
    "required": ["results"],
}


def _verify_standalone(texts: list[str]) -> list[tuple[bool, str]]:
    """
    Blind check: a fresh model call sees only each passage's text and judges whether it
    stands alone. The selecting call cannot judge this, because it has read the whole talk.
    """
    user = "\n\n".join(f"[{i}] {t}" for i, t in enumerate(texts))
    results = _generate_json(_VERIFY_SYSTEM, user, _VERIFY_SCHEMA).get("results")
    out: list[tuple[bool, str]] = [(False, "no verdict returned")] * len(texts)
    for r in results if isinstance(results, list) else []:
        i = r.get("index") if isinstance(r, dict) else None
        if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(texts):
            out[i] = (r.get("verdict") in ("clear", "minor"), str(r.get("problem") or ""))
    return out


_BACKWARD_OPENERS = re.compile(
    r"^(and |but |so |now,? )?"
    r"(which (is|was|means|brings|leads|makes|explains)\b|that's why\b|that is why\b|this is why\b|that's how\b|this is how\b|that's what\b|"
    r"that's because\b|this is because\b|because of (that|this)\b|for (that|this) reason\b|"
    r"that means\b|this means\b|in other words\b|as a result\b|either way\b|after that\b|"
    r"the same (is|goes)\b|what is going on here\b|what's going on here\b|"
    # a bare third-person subject: the listener was never told who or what
    r"he\b|she\b|they\b|he's\b|she's\b|they're\b|they've\b|it's like\b|it is like\b|"
    r"i'm one of (these|those)\b|one of (these|those)\b)",
    re.IGNORECASE,
)


def starts_cleanly(sentence: Sentence) -> bool:
    """False for fragments ('just to be able to...') and openers that lean on earlier talk ('Which is why...')."""
    text = sentence.spoken.replace("’", "'").lstrip("\"'“‘([ -—")
    first = text[:1]
    if not first or first.islower():
        return False
    return not _BACKWARD_OPENERS.match(text)


def validate_picks(
    raw: list[dict],
    cues: list[Cue],
    sentences: list[Sentence],
    k: int,
    taken: list[tuple[float, float]],
) -> list[Pick]:
    picks: list[Pick] = []
    used = list(taken)
    for item in raw:
        if len(picks) >= k or not isinstance(item, dict):
            continue
        i, j = item.get("start"), item.get("end")
        if not isinstance(i, int) or not isinstance(j, int) or isinstance(i, bool) or isinstance(j, bool):
            continue
        if not (0 <= i < len(sentences)) or not starts_cleanly(sentences[i]):
            continue
        fitted = fit_range(cues, sentences, i, j)
        if fitted is None:
            continue
        w = make_window(cues, sentences, *fitted)
        if w is None or any(overlaps(w.start, w.end, a, b) for a, b in used):
            continue
        difficulty = item.get("difficulty")
        reason = item.get("reason")
        picks.append(
            Pick(
                i=fitted[0],
                j=fitted[1],
                difficulty=difficulty if difficulty in ("easy", "medium", "hard") else None,
                reason=reason.strip()[:300] if isinstance(reason, str) and reason.strip() else None,
            )
        )
        used.append((w.start, w.end))
    return picks


def select_with_ai(
    conn,
    *,
    slug: str,
    title: str,
    speaker: str,
    cues: list[Cue],
    sentences: list[Sentence],
    k: int,
    taken: list[tuple[float, float]],
    liked: list[str],
    disliked: list[str],
) -> list[Pick]:
    """
    The best up to k picks that survive validation; may be fewer, or none.
    Raises SelectorUnavailable if Gemini cannot be used (there is no non-AI substitute).
    """
    if not config.GEMINI_API_KEY:
        raise SelectorUnavailable("no Gemini API key configured")
    used_today = gemini_calls_today(conn)
    if used_today >= config.GEMINI_DAILY_LIMIT:
        raise SelectorUnavailable(f"daily Gemini limit reached ({used_today}/{config.GEMINI_DAILY_LIMIT})")

    system, user = build_prompt(
        title=title, speaker=speaker, cues=cues, sentences=sentences, k=k,
        taken=taken, liked=liked, disliked=disliked,
    )
    log_gemini_call(conn, f"select:{slug}")
    try:
        raw = _call_gemini(system, user, k + EXTRA_CANDIDATES)
    except Exception as e:
        raise SelectorUnavailable(f"Gemini call failed: {type(e).__name__}: {str(e)[:200]}") from e

    candidates = validate_picks(raw, cues, sentences, k + EXTRA_CANDIDATES, taken)
    if not candidates:
        log.info("select %s: gemini proposed %d, none valid", slug, len(raw))
        return []

    texts = [make_window(cues, sentences, p.i, p.j).text for p in candidates]
    log_gemini_call(conn, f"verify:{slug}")
    try:
        verdicts = _verify_standalone(texts)
    except Exception as e:
        raise SelectorUnavailable(f"Gemini verify failed: {type(e).__name__}: {str(e)[:200]}") from e

    picks = [p for p, (ok, _) in zip(candidates, verdicts) if ok][:k]
    for p, (ok, problem) in zip(candidates, verdicts):
        if not ok:
            log.info("select %s: dropped %d-%d, not standalone (%s)", slug, p.i, p.j, problem[:80])
    log.info("select %s: proposed %d, valid %d, standalone %d", slug, len(raw), len(candidates), len(picks))
    return picks

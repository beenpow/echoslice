"""Pure transcript logic: cues -> sentences -> clip windows. All times are YouTube clock."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app import config
from app.ted_api import TedCue

_NON_SPEECH_RE = re.compile(r"^[\(\[][^\)\]]*[\)\]]$")
_INLINE_TAG_RE = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_BREAK_WORDS = ("applause", "music", "video", "cheer", "sing", "audio", "recording")
_TRAILING_CLOSERS = "\"'”’)]»"
_SENTENCE_END = (".", "!", "?", "…")


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str
    para: int
    kind: str  # 'speech' | 'laughter' | 'break' (applause, music, video...)
    break_after: bool = False  # speech line that ends in an inline "(Applause)" etc.


@dataclass(frozen=True)
class Sentence:
    index: int
    start: float
    end: float
    text: str         # as captioned, may include "(Laughter)"
    spoken: str       # speech only
    para: int
    cue_from: int     # inclusive indices into the cue list
    cue_to: int


@dataclass(frozen=True)
class Window:
    start: float
    end: float
    text: str
    wpm: float
    segments: list[dict]

    @property
    def duration(self) -> float:
        return self.end - self.start


def _kind(text: str) -> str:
    if not _NON_SPEECH_RE.match(text.strip()):
        return "speech"
    return "laughter" if "laugh" in text.lower() else "break"


def _has_inline_break(text: str) -> bool:
    return any(
        any(w in tag.lower() for w in _BREAK_WORDS) for tag in _INLINE_TAG_RE.findall(text)
    )


def strip_tags(text: str) -> str:
    """Remove "(Laughter)"-style annotations, leaving what is actually spoken."""
    return " ".join(_INLINE_TAG_RE.sub(" ", text).split())


def build_cues(ted_cues: list[TedCue], offset_sec: float) -> list[Cue]:
    ordered = sorted(ted_cues, key=lambda c: c.t_sec)
    out: list[Cue] = []
    for i, c in enumerate(ordered):
        start = c.t_sec + offset_sec
        # generous cap so a long silence after the line is not counted as part of it
        cap = start + 1.5 + len(c.text) / 6.0
        nxt = ordered[i + 1].t_sec + offset_sec if i + 1 < len(ordered) else cap
        kind = _kind(c.text)
        out.append(
            Cue(
                start=round(start, 3), end=round(min(nxt, cap), 3), text=c.text, para=c.para,
                kind=kind, break_after=kind == "speech" and _has_inline_break(c.text),
            )
        )
    return out


def _ends_sentence(text: str) -> bool:
    return strip_tags(text).rstrip(_TRAILING_CLOSERS).rstrip().endswith(_SENTENCE_END)


def build_sentences(cues: list[Cue]) -> list[Sentence]:
    sentences: list[Sentence] = []
    acc: list[int] = []

    def flush() -> None:
        if not acc:
            return
        # trailing laughter belongs to the gap after the sentence, not to it
        last = len(acc) - 1
        while last > 0 and cues[acc[last]].kind != "speech":
            last -= 1
        idxs = acc[: last + 1]
        sentences.append(
            Sentence(
                index=len(sentences),
                start=cues[idxs[0]].start,
                end=cues[idxs[-1]].end,
                text=" ".join(cues[i].text for i in idxs),
                spoken=strip_tags(" ".join(cues[i].text for i in idxs if cues[i].kind == "speech")),
                para=cues[idxs[0]].para,
                cue_from=idxs[0],
                cue_to=idxs[-1],
            )
        )
        acc.clear()

    for i, c in enumerate(cues):
        if c.kind == "break":
            flush()
            continue
        if c.kind == "laughter":
            if acc:
                acc.append(i)
            continue
        acc.append(i)
        if c.break_after or _ends_sentence(c.text):
            flush()
    flush()
    return sentences


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", text))


def make_window(cues: list[Cue], sentences: list[Sentence], i: int, j: int) -> Window | None:
    """Clip spanning sentences i..j inclusive. None if the range is invalid or crosses a break."""
    if not (0 <= i <= j < len(sentences)):
        return None
    a, b = sentences[i], sentences[j]
    inside = cues[a.cue_from : b.cue_to + 1]
    if any(c.kind == "break" for c in inside) or any(c.break_after for c in inside[:-1]):
        return None
    duration = b.end - a.start  # speech only; the lead-in is not counted
    if duration <= 0:
        return None
    spoken = " ".join(s.spoken for s in sentences[i : j + 1])
    segments = [
        {"start": c.start, "end": c.end, "text": c.text}
        for c in cues[a.cue_from : b.cue_to + 1]
    ]
    return Window(
        start=round(max(0.0, a.start - config.CLIP_LEAD_IN_SEC), 3),
        end=b.end,
        text=" ".join(s.text for s in sentences[i : j + 1]),
        wpm=round(word_count(spoken) / (duration / 60.0), 1),
        segments=segments,
    )


def is_acceptable(w: Window) -> bool:
    return (
        config.CLIP_MIN_SEC <= w.duration <= config.CLIP_MAX_SEC
        and config.CLIP_MIN_WPM <= w.wpm <= config.CLIP_MAX_WPM
    )


def fit_range(cues: list[Cue], sentences: list[Sentence], i: int, j: int) -> tuple[int, int] | None:
    """Trim the end of i..j until it fits the length limit. None if nothing acceptable remains."""
    while j >= i:
        w = make_window(cues, sentences, i, j)
        if w is None:
            return None
        if w.duration <= config.CLIP_MAX_SEC:
            return (i, j) if is_acceptable(w) else None
        j -= 1
    return None


def overlaps(a_start: float, a_end: float, b_start: float, b_end: float) -> bool:
    return a_start < b_end and a_end > b_start


def is_usable_transcript(sentences: list[Sentence]) -> bool:
    """Reject transcripts without punctuation (sentences come out huge) or too short to choose from."""
    if len(sentences) < 15:
        return False
    durations = sorted(s.end - s.start for s in sentences)
    return durations[len(durations) // 2] <= 12.0


def format_for_llm(cues: list[Cue], sentences: list[Sentence]) -> str:
    lines: list[str] = []
    prev: Sentence | None = None
    for s in sentences:
        if prev is not None:
            between = cues[prev.cue_to + 1 : s.cue_from]
            brk = next((c for c in between if c.kind == "break"), None)
            if brk is not None or cues[prev.cue_to].break_after:
                lines.append(f"=== BREAK {brk.text if brk is not None else '(Applause)'} ===")
            elif s.para != prev.para:
                lines.append("")
        lines.append(f"[{s.index}] ({s.end - s.start:.1f}s) {s.text}")
        prev = s
    return "\n".join(lines)


def snap_legacy_window(
    cues: list[Cue], sentences: list[Sentence], start: float, end: float
) -> tuple[int, int] | None:
    """
    Map an old fixed-length window (already shifted to the YouTube clock) onto
    whole sentences: begin at the sentence holding the original first line, end
    at the sentence boundary nearest the original end.
    """
    if not sentences:
        return None
    # old starts were truncated to whole seconds, so the first line began within the next second
    probe = start + 1.0
    i = next((s.index for s in sentences if s.start <= probe < s.end), None)
    if i is None:
        i = next((s.index for s in sentences if s.start >= start), None)
    if i is None:
        return None

    best: tuple[float, int] | None = None
    for j in range(i, len(sentences)):
        w = make_window(cues, sentences, i, j)
        if w is None or w.duration > config.CLIP_MAX_SEC:
            break
        if is_acceptable(w):
            dist = abs(w.end - end)
            if best is None or dist < best[0]:
                best = (dist, j)
    return (i, best[1]) if best is not None else None

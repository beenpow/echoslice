from app.segments import (
    build_cues, build_sentences, fit_range, format_for_llm,
    is_acceptable, make_window, snap_legacy_window,
)
from app.selector import validate_picks
from app.ted_api import TedCue
from app.yt_offset import compute_offset

LINES = [
    "So I want to start with a story", "about a friend of mine.",        # s0
    "She called me one night", "and she said,", '"I need your help."',   # s1
    "(Laughter)",
    "Now, I had no idea what to do.",                                    # s2
    "But I knew I had to try,", "because that is what friends do.",      # s3
    "(Applause)",
    "Here is the thing nobody tells you:", "it gets easier.",            # s4
    "Every single time you show up,", "it costs a little less.",         # s5
    "And one day you notice", "that you are no longer afraid.",          # s6
    "That is the whole secret.",                                         # s7
    "Thank you.",                                                        # s8
]


def ted_cues(step=3.0, paras=None):
    return [TedCue(t_sec=1.0 + i * step, text=t, para=(paras or {}).get(i, 0)) for i, t in enumerate(LINES)]


def material(offset=12.0, step=3.0):
    cues = build_cues(ted_cues(step), offset)
    return cues, build_sentences(cues)


def test_cues_are_shifted_to_youtube_clock():
    cues, _ = material(offset=15.26)
    assert cues[0].start == 16.26
    assert cues[0].end == cues[1].start


def test_sentences_end_on_punctuation_and_break_on_applause():
    cues, sents = material()
    assert [s.spoken for s in sents][:3] == [
        "So I want to start with a story about a friend of mine.",
        'She called me one night and she said, "I need your help."',
        "Now, I had no idea what to do.",
    ]
    assert len(sents) == 9
    # sentence 1 ends where the laughter line begins, and laughter is not part of it
    assert "(Laughter)" not in sents[1].text
    assert sents[1].end == cues[5].start


def test_window_cannot_cross_applause():
    cues, sents = material()
    assert make_window(cues, sents, 0, 3) is not None
    assert make_window(cues, sents, 3, 4) is None


def test_window_bounds_and_transcript():
    cues, sents = material()
    w = make_window(cues, sents, 4, 7)
    assert w.start == round(sents[4].start - 0.3, 3) and w.end == sents[7].end
    assert w.segments[0]["text"] == "Here is the thing nobody tells you:"
    assert w.segments[-1]["text"] == "That is the whole secret."
    assert w.segments[0]["start"] == sents[4].start
    assert is_acceptable(w)


def test_fit_range_trims_overlong_pick(monkeypatch):
    monkeypatch.setattr("app.config.CLIP_MIN_WPM", 0.0)  # slow synthetic speech
    cues, sents = material(step=6.0)  # sentences 4..8 now span more than the max length
    assert make_window(cues, sents, 4, 8).duration > 38
    i, j = fit_range(cues, sents, 4, 8)
    assert i == 4 and j < 8
    assert make_window(cues, sents, i, j).duration <= 38


def test_validate_picks_drops_bad_ranges():
    cues, sents = material()
    raw = [
        {"start": 4, "end": 7, "difficulty": "easy", "reason": "clear idea"},
        {"start": 5, "end": 7, "difficulty": "easy", "reason": "overlaps the first"},
        {"start": 3, "end": 4, "difficulty": "hard", "reason": "crosses applause"},
        {"start": 2, "end": 99, "difficulty": "hard", "reason": "out of range"},
        {"start": "x", "end": 1},
        {"start": 8, "end": 8, "difficulty": "easy", "reason": "too short"},
    ]
    picks = validate_picks(raw, cues, sents, k=3, taken=[])
    assert [(p.i, p.j) for p in picks] == [(4, 7)]
    assert picks[0].difficulty == "easy" and picks[0].reason == "clear idea"


def test_validate_picks_respects_existing_clips():
    cues, sents = material()
    w = make_window(cues, sents, 4, 7)
    assert validate_picks([{"start": 4, "end": 7}], cues, sents, 3, taken=[(w.start + 1, w.end)]) == []


def test_format_marks_breaks():
    cues, sents = material()
    text = format_for_llm(cues, sents)
    assert "=== BREAK (Applause) ===" in text
    assert text.splitlines()[0].startswith("[0] (")


def test_snap_legacy_window_starts_at_sentence_start():
    cues, sents = material(offset=12.0)
    # old clip: TED clock 31-56 (truncated start of the line at 31.0), i.e. sentence 4
    i, j = snap_legacy_window(cues, sents, 31 + 12.0, 56 + 12.0)
    assert i == 4
    assert make_window(cues, sents, i, j).segments[0]["text"] == "Here is the thing nobody tells you:"


def test_offset_found_from_matching_lines():
    long_lines = [f"Number {i} is the caption line with enough words to match" for i in range(30)]
    ted = [TedCue(t_sec=2.0 * i, text=t, para=0) for i, t in enumerate(long_lines)]
    yt = [(2.0 * i + 15.26, t.upper()) for i, t in enumerate(long_lines)]
    yt.insert(0, (3.0, "An extra caption that TED does not have at all"))
    r = compute_offset(ted, yt)
    assert r is not None and abs(r.offset_sec - 15.26) < 0.01 and r.matched == 30


def test_offset_rejected_when_inconsistent():
    long_lines = [f"Number {i} is the caption line with enough words to match" for i in range(30)]
    ted = [TedCue(t_sec=2.0 * i, text=t, para=0) for i, t in enumerate(long_lines)]
    yt = [(2.0 * i + (5.0 if i % 2 else 15.0), t) for i, t in enumerate(long_lines)]
    assert compute_offset(ted, yt) is None


def test_offset_rejected_with_too_few_matches():
    ted = [TedCue(t_sec=1.0, text="Only one line here that could possibly match", para=0)]
    assert compute_offset(ted, [(13.0, "Only one line here that could possibly match")]) is None


def test_inline_laughter_and_applause_tags():
    lines = [
        "But it starts a conversation. (Laughter)",
        "And we are not doing it because we are bored. (Laughter)",
        "We just invented the whole thing. (Applause)",
        "We came up with a simple plan.",
    ]
    cues = build_cues([TedCue(t_sec=3.0 * i, text=t, para=0) for i, t in enumerate(lines)], 0.0)
    sents = build_sentences(cues)
    assert len(sents) == 4
    assert sents[0].spoken == "But it starts a conversation."
    assert make_window(cues, sents, 0, 2) is not None      # may end on the applause line
    assert make_window(cues, sents, 2, 3) is None          # may not run through it
    assert "=== BREAK" in format_for_llm(cues, sents)


def test_validate_picks_rejects_lowercase_continuation_start():
    lines = ["and that is where it all began for me, long ago.", "I never looked back after that day.",
             "It changed how I see everything around me.", "And it can change you too, if you let it."]
    cues = build_cues([TedCue(t_sec=4.0 * i, text=t, para=0) for i, t in enumerate(lines)], 0.0)
    sents = build_sentences(cues)
    assert validate_picks([{"start": 0, "end": 3}], cues, sents, 3, []) == []
    assert [(p.i, p.j) for p in validate_picks([{"start": 1, "end": 3}], cues, sents, 3, [])] == [(1, 3)]


def _four(first):
    lines = [first, "I never looked back after that day.",
             "It changed how I see everything around me.", "And it can change you too, if you let it."]
    cues = build_cues([TedCue(t_sec=4.0 * i, text=t, para=0) for i, t in enumerate(lines)], 0.0)
    return cues, build_sentences(cues)


def test_validate_picks_rejects_openers_that_point_backward():
    for first in ("Which is why we have another guy in our brain.", "That's why I decided to leave it all.",
                  "And that is why nothing here ever changes.", "Now, what is going on here in this room?",
                  "He was great because he made it matter.", "They matured a bit later on to this idea.",
                  "It's like a computer, it works so you never stop.", "I'm one of these people, maybe you are.",
                  "It’s like a computer -- it works great, you know.", "That’s why I decided to leave it all."):
        cues, sents = _four(first)
        assert validate_picks([{"start": 0, "end": 3}], cues, sents, 3, []) == [], first
    for first in ("So I think we all need to take a long look.", "That morning I decided to leave it all.",
                  "Which city would you choose to live in today?", "Privacy is power, and we have more of it.",
                  "It's extremely apparent when we have an argument.", "The teacher was great because he cared."):
        cues, sents = _four(first)
        assert len(validate_picks([{"start": 0, "end": 3}], cues, sents, 3, [])) == 1, first


def test_only_passages_judged_standalone_are_kept(monkeypatch):
    from app import selector

    cues, sents = material()
    monkeypatch.setattr(selector.config, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(selector, "gemini_calls_today", lambda conn: 0)
    monkeypatch.setattr(selector, "log_gemini_call", lambda conn, reason: None)
    monkeypatch.setattr(selector, "_call_gemini", lambda system, user, k: [
        {"start": 0, "end": 3, "difficulty": "easy", "reason": "a"},
        {"start": 4, "end": 7, "difficulty": "easy", "reason": "b"},
    ])
    seen = {}

    def fake_verify(texts):
        seen["texts"] = texts
        return [(False, "she"), (True, "")]

    monkeypatch.setattr(selector, "_verify_standalone", fake_verify)
    picks = selector.select_with_ai(
        None, slug="s", title="t", speaker="", cues=cues, sentences=sents, k=3, taken=[], liked=[], disliked=[]
    )
    assert [(p.i, p.j) for p in picks] == [(4, 7)]
    assert seen["texts"][1].startswith("Here is the thing nobody tells you:")

import "./App.css";
import { useCallback, useEffect, useState } from "react";
import ClipPlayer from "./components/ClipPlayer";
import VerdictButtons from "./components/VerdictButtons";
import { fetchToday, postPractice, rerollTodayOne, type Clip, type Verdict } from "./api/today";
import { CheckIcon, SwapIcon } from "./components/Icons";

function message(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback;
}

function App() {
  const [clips, setClips] = useState<Clip[]>([]);
  const [verdicts, setVerdicts] = useState<Record<string, Verdict>>({});
  const [graduateAfter, setGraduateAfter] = useState(3);
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [rerollingPos, setRerollingPos] = useState<number | null>(null);

  const selected = clips.find((c) => c.id === selectedId) ?? clips[0] ?? null;
  const verdictOf = (c: Clip): Verdict | undefined => verdicts[String(c.id)];
  const selectedVerdict = selected ? verdictOf(selected) : undefined;
  const selectedDone = selectedVerdict !== undefined;
  const doneCount = clips.filter((c) => verdictOf(c) !== undefined).length;

  useEffect(() => {
    let cancelled = false;
    fetchToday()
      .then((data) => {
        if (cancelled) return;
        const done = data.verdicts ?? {};
        setClips(data.clips ?? []);
        setVerdicts(done);
        if (data.graduateAfter) setGraduateAfter(data.graduateAfter);
        const first = (data.clips ?? []).find((c) => !(String(c.id) in done)) ?? data.clips?.[0];
        setSelectedId(first?.id ?? null);
      })
      .catch((e) => {
        if (!cancelled) setLoadError(message(e, "Could not load today's clips"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleVerdict = useCallback(
    async (verdict: Verdict) => {
      if (!selected || selectedDone || submitting) return;
      try {
        setSubmitting(true);
        setNotice(null);
        await postPractice({ clipId: selected.id, verdict });
        const done = { ...verdicts, [String(selected.id)]: verdict };
        setVerdicts(done);
        // move on to the next clip that still needs practice
        const idx = clips.findIndex((c) => c.id === selected.id);
        const rest = [...clips.slice(idx + 1), ...clips.slice(0, idx)];
        const next = rest.find((c) => !(String(c.id) in done));
        if (next) setSelectedId(next.id);
      } catch (e) {
        setNotice(message(e, "Could not save"));
      } finally {
        setSubmitting(false);
      }
    },
    [selected, selectedDone, submitting, verdicts, clips],
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.code === "KeyK") handleVerdict("keep");
      else if (e.code === "KeyS") handleVerdict("skip");
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleVerdict]);

  const handleReroll = async (pos: number) => {
    if (rerollingPos != null) return;
    const wasSelected = selected?.position === pos;
    try {
      setRerollingPos(pos);
      setNotice(null);
      await rerollTodayOne(pos);
      const data = await fetchToday();
      setClips(data.clips ?? []);
      setVerdicts(data.verdicts ?? {});
      if (wasSelected) {
        setSelectedId(data.clips.find((c) => c.position === pos)?.id ?? null);
      }
    } catch (e) {
      setNotice(message(e, "Could not swap the clip"));
    } finally {
      setRerollingPos(null);
    }
  };

  const header = (
    <header className="app-header">
      <h1 className="app-title">
        Echo<span>Slice</span>
      </h1>
      {clips.length > 0 && (
        <span className="app-count" aria-label="Today's progress" data-tip="Clips finished today" data-tip-pos="below" data-tip-align="end">
          <b>{doneCount}</b> / {clips.length}
        </span>
      )}
    </header>
  );

  if (loading) {
    return (
      <div className="app">
        <div className="loading-state">
          <div className="loading-spinner" aria-hidden />
          <span>Loading today’s clips…</span>
        </div>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="app">
        {header}
        <div className="error-state" role="alert">
          {loadError}
        </div>
      </div>
    );
  }

  if (!selected) {
    return (
      <div className="app">
        {header}
        <div className="empty-state">No clips today</div>
      </div>
    );
  }

  const canSwap = selected.kind === "new" && !selectedDone;
  const swapping = rerollingPos === selected.position;

  const info = (
    <div className="clip-info">
      <h2 className="clip-title">{selected.title?.trim() || `Clip #${selected.id}`}</h2>
      <p className="clip-meta">
        {selected.speaker && <span>{selected.speaker}</span>}
        <span>{Math.round(selected.endSec - selected.startSec)}s</span>
        {selected.wpm != null && (
          <span data-tip="Speaking speed in words per minute. Typical talks run 130–170" data-tip-pos="below">
            {Math.round(selected.wpm)} wpm
          </span>
        )}
        {selected.difficulty && (
          <span className={`level ${selected.difficulty}`} data-tip="How hard this is to shadow, as judged by the AI" data-tip-pos="below">
            {selected.difficulty}
          </span>
        )}
        {selected.kind === "review" && (
          <span className="level review" data-tip={`A clip you kept before. After ${graduateAfter} rounds it stops coming back`} data-tip-pos="below">
            round {(selected.keepCount ?? 1) + 1} of {graduateAfter}
          </span>
        )}
        {canSwap && (
          <button
            type="button"
            className="swap-btn"
            data-tip="Not today: replace with another clip. This one may come up again later"
            data-tip-align="end"
            data-tip-pos="below"
            onClick={() => handleReroll(selected.position)}
            disabled={rerollingPos != null}
          >
            <SwapIcon /> {swapping ? "Swapping…" : "Swap clip"}
          </button>
        )}
      </p>
      {selected.reason && <p className="clip-reason">{selected.reason}</p>}
    </div>
  );

  const rating = selectedDone ? (
    <p className={`rated ${selectedVerdict}`}>
      {selectedVerdict === "keep" ? <CheckIcon size={16} /> : null}
      {selectedVerdict === "keep" ? "Kept" : "Skipped"}
      {doneCount === clips.length ? " · all done for today" : ""}
    </p>
  ) : (
    <VerdictButtons disabled={submitting} onSelect={handleVerdict} />
  );

  return (
    <div className="app">
      {header}

      <nav className="steps" aria-label="Today's clips">
        {clips.map((c, i) => {
          const v = verdictOf(c);
          return (
            <button
              key={c.id}
              type="button"
              className={`step ${selected.id === c.id ? "current" : ""} ${v ? `done ${v}` : ""}`}
              onClick={() => setSelectedId(c.id)}
              aria-current={selected.id === c.id}
              data-tip={`${c.title?.trim() || `Clip #${c.id}`}${v === "keep" ? " · kept" : v === "skip" ? " · skipped" : ""}`}
              data-tip-pos="below"
              data-tip-align={i === 0 ? "start" : i === clips.length - 1 ? "end" : undefined}
            >
              <span className="step-num">{v === "keep" ? <CheckIcon /> : v === "skip" ? "–" : i + 1}</span>
              <span className="step-title">{c.title?.trim() || `Clip #${c.id}`}</span>
            </button>
          );
        })}
      </nav>

      {notice && (
        <div className="notice" role="alert">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss">
            ×
          </button>
        </div>
      )}

      <main>
        <ClipPlayer clip={selected} info={info} rating={rating} />
      </main>

      <p className="keys-hint">Space play · R restart · ← → lines · L loop · A audio only · K keep · S skip</p>
    </div>
  );
}

export default App;

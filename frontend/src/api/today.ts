const base = import.meta.env.VITE_API_BASE_URL;

export type Segment = {
  start: number;
  end: number;
  text: string;
};

export type Clip = {
  position: number;
  id: number;
  videoId: string;
  startSec: number;
  endSec: number;
  title?: string | null;
  speaker?: string | null;
  kind: "new" | "review";
  difficulty?: "easy" | "medium" | "hard" | null;
  reason?: string | null;
  wpm?: number | null;
  keepCount?: number;
  // TED's audio-only track for this clip, on that track's own clock. Null when the talk has none.
  audio?: { url: string; start: number; end: number } | null;
  segments: Segment[];
};

export type Verdict = "keep" | "skip";

export type TodayResponse = {
  day: string;
  clips: Clip[];
  verdicts?: Record<string, Verdict>; // clip id -> today's verdict
  graduateAfter?: number;
};

async function errorText(res: Response, fallback: string): Promise<string> {
  const text = await res.text();
  try {
    const detail = JSON.parse(text)?.detail;
    if (typeof detail === "string") return detail;
  } catch {
    // not JSON
  }
  return text || fallback;
}

export async function fetchToday(): Promise<TodayResponse> {
  const res = await fetch(`${base}/today`);
  if (!res.ok) throw new Error(await errorText(res, "Failed to load today's clips"));
  const data = await res.json();
  // tolerate an older backend that does not send segments yet
  const clips: Clip[] = (data.clips ?? []).map((c: Clip) => ({ ...c, segments: c.segments ?? [] }));
  return { ...data, clips };
}

export async function rerollTodayOne(position: number): Promise<void> {
  const res = await fetch(`${base}/clips/today/reroll_one`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ position }),
  });
  if (!res.ok) throw new Error(await errorText(res, "Failed to swap the clip"));
}

export async function postPractice(params: { clipId: number; verdict: Verdict }): Promise<void> {
  const res = await fetch(`${base}/practice`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(await errorText(res, "Failed to save"));
}

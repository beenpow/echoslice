import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { LoopIcon, NextIcon, PauseIcon, PlayIcon, PrevIcon, RestartIcon } from "./Icons";
import type { Clip, Segment } from "../api/today";
import { formatTime } from "../lib/format";
import { loadYouTubeApi, YT_BUFFERING, YT_PLAYING, type YTPlayer } from "../lib/youtube";

const TICK_MS = 80;
const END_EPS = 0.03;
const SEEK_SETTLE_MS = 400; // getCurrentTime() still reports the old position right after a seek
const RATES = [1, 0.75] as const;

function activeSegment(segments: Segment[], t: number): number {
  let idx = -1;
  for (let i = 0; i < segments.length; i++) {
    if (segments[i].start <= t + 0.05) idx = i;
    else break;
  }
  return idx;
}

function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  const tag = el?.tagName?.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || !!el?.isContentEditable;
}

type Props = {
  clip: Clip;
  info?: ReactNode;   // title and details, shown above the transcript
  rating?: ReactNode; // rating area
};

export default function ClipPlayer({ clip, info, rating }: Props) {
  const hostRef = useRef<HTMLDivElement>(null);
  const playerRef = useRef<YTPlayer | null>(null);
  const transcriptRef = useRef<HTMLDivElement>(null);
  const lineRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const ignoreUntil = useRef(0);

  const [ready, setReady] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [loop, setLoop] = useState(true);
  const [rate, setRate] = useState<number>(1);
  const [cc, setCc] = useState(false);
  const [loopCount, setLoopCount] = useState(0);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [time, setTime] = useState(clip.startSec);

  // reset per-clip state when the clip changes
  const [shownClipId, setShownClipId] = useState(clip.id);
  if (shownClipId !== clip.id) {
    setShownClipId(clip.id);
    setLoopCount(0);
    setActiveIndex(-1);
    setTime(clip.startSec);
  }

  const clipRef = useRef(clip);
  const loopRef = useRef(loop);
  const ccRef = useRef(cc);
  const playingRef = useRef(playing);
  const onPlayingRef = useRef<() => void>(() => {});
  useEffect(() => {
    clipRef.current = clip;
    loopRef.current = loop;
    ccRef.current = cc;
    playingRef.current = playing;
  }, [clip, loop, cc, playing]);

  const seek = useCallback((sec: number) => {
    ignoreUntil.current = performance.now() + SEEK_SETTLE_MS;
    playerRef.current?.seekTo(sec, true);
    setTime(sec);
    setActiveIndex(activeSegment(clipRef.current.segments, sec));
  }, []);

  const play = useCallback(() => {
    const p = playerRef.current;
    if (!p) return;
    const c = clipRef.current;
    const t = p.getCurrentTime();
    if (t < c.startSec - 0.5 || t >= c.endSec - END_EPS) seek(c.startSec);
    p.playVideo();
  }, [seek]);

  const togglePlay = useCallback(() => {
    const p = playerRef.current;
    if (!p) return;
    const state = p.getPlayerState();
    if (state === YT_PLAYING || state === YT_BUFFERING) p.pauseVideo();
    else play();
  }, [play]);

  const playFrom = useCallback(
    (sec: number) => {
      seek(sec);
      playerRef.current?.playVideo();
    },
    [seek],
  );

  const jumpLine = useCallback(
    (delta: number) => {
      const segs = clipRef.current.segments;
      if (segs.length === 0) return;
      const t = playerRef.current?.getCurrentTime() ?? clipRef.current.startSec;
      const next = Math.min(segs.length - 1, Math.max(0, activeSegment(segs, t) + delta));
      playFrom(Math.max(segs[next].start, clipRef.current.startSec));
    },
    [playFrom],
  );

  // create the player once
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let cancelled = false;
    let player: YTPlayer | null = null;

    loadYouTubeApi().then((YT) => {
      if (cancelled) return;
      const el = document.createElement("div");
      host.appendChild(el);
      player = new YT.Player(el, {
        width: "100%",
        height: "100%",
        playerVars: { controls: 1, rel: 0, playsinline: 1, iv_load_policy: 3, cc_lang_pref: "en" },
        events: {
          onReady: () => {
            if (cancelled) return;
            playerRef.current = player;
            setReady(true);
          },
          onStateChange: (e) => {
            setPlaying(e.data === YT_PLAYING || e.data === YT_BUFFERING);
            if (e.data === YT_PLAYING) onPlayingRef.current();
          },
        },
      });
    });

    return () => {
      cancelled = true;
      playerRef.current = null;
      player?.destroy();
      host.replaceChildren();
    };
  }, []);

  // load the clip
  useEffect(() => {
    if (!ready) return;
    playerRef.current?.cueVideoById({ videoId: clip.videoId, startSeconds: clip.startSec });
  }, [ready, clip.id, clip.videoId, clip.startSec]);

  useEffect(() => {
    if (ready) playerRef.current?.setPlaybackRate(rate);
  }, [ready, rate, clip.id]);

  // YouTube's own caption overlay; the transcript panel is the main text.
  // The captions module only obeys once the video is really playing.
  const applyCaptions = useCallback((on: boolean) => {
    const p = playerRef.current;
    if (!p) return;
    if (on) {
      p.loadModule("captions");
      p.setOption("captions", "track", { languageCode: "en" });
    } else {
      p.unloadModule("captions");
    }
  }, []);

  useEffect(() => {
    onPlayingRef.current = () => applyCaptions(ccRef.current);
    if (ready) applyCaptions(cc);
  }, [ready, cc, applyCaptions]);

  // follow playback: transcript highlight, loop at the end, stay inside the clip
  useEffect(() => {
    if (!playing) return;
    const id = window.setInterval(() => {
      const p = playerRef.current;
      if (!p || performance.now() < ignoreUntil.current) return;
      const c = clipRef.current;
      const t = p.getCurrentTime();

      if (t >= c.endSec - END_EPS) {
        if (loopRef.current) {
          setLoopCount((n) => n + 1);
          seek(c.startSec);
        } else {
          p.pauseVideo();
          seek(c.startSec);
        }
        return;
      }
      if (t < c.startSec - 1) {
        seek(c.startSec);
        return;
      }
      setTime(t);
      setActiveIndex(activeSegment(c.segments, t));
    }, TICK_MS);
    return () => window.clearInterval(id);
  }, [playing, seek]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.code === "Space") {
        e.preventDefault();
        togglePlay();
      } else if (e.code === "KeyR") {
        playFrom(clipRef.current.startSec);
      } else if (e.code === "KeyL") {
        setLoop((v) => !v);
      } else if (e.code === "ArrowLeft") {
        e.preventDefault();
        jumpLine(-1);
      } else if (e.code === "ArrowRight") {
        e.preventDefault();
        jumpLine(1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [togglePlay, playFrom, jumpLine]);

  // keep the active line in view
  useEffect(() => {
    const box = transcriptRef.current;
    const el = lineRefs.current[activeIndex];
    if (!box || !el) return;
    const line = el.getBoundingClientRect();

    if (box.scrollHeight > box.clientHeight + 1) {
      // desktop: the transcript scrolls inside its own box
      const offset = line.top - box.getBoundingClientRect().top + box.scrollTop;
      box.scrollTo({ top: Math.max(0, offset - box.clientHeight / 2 + el.offsetHeight / 2), behavior: "smooth" });
      return;
    }
    // phone: the page scrolls under the pinned video and above the control bar
    if (!playingRef.current) return;
    const top = document.querySelector(".stage-video")?.getBoundingClientRect().bottom ?? 0;
    const bottom = document.querySelector(".transport")?.getBoundingClientRect().top ?? window.innerHeight;
    if (line.top < top + 8 || line.bottom > bottom - 8) {
      window.scrollBy({ top: line.top + line.height / 2 - (top + bottom) / 2, behavior: "smooth" });
    }
  }, [activeIndex]);

  const duration = clip.endSec - clip.startSec;
  const progress = Math.min(1, Math.max(0, (time - clip.startSec) / duration));

  return (
    <div className="stage">
      <div className="stage-video">
        <div className="player-frame">
          <div ref={hostRef} className="player-embed" aria-label="YouTube clip player" />
        </div>
        <div
          className="clip-progress"
          role="slider"
          aria-label="Position in clip"
          aria-valuemin={0}
          aria-valuemax={Math.round(duration)}
          aria-valuenow={Math.round(time - clip.startSec)}
          title="Click to jump within the clip"
          tabIndex={-1}
          onClick={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            playFrom(clip.startSec + ((e.clientX - r.left) / r.width) * duration);
          }}
        >
          <div className="clip-progress-fill" style={{ width: `${progress * 100}%` }} />
        </div>
      </div>

      <div className="transport">
        <div className="transport-main">
          <button
            type="button"
            className="icon-btn"
            onClick={() => playFrom(clip.startSec)}
            disabled={!ready}
            data-tip="Play from the start of the clip · R"
            data-tip-align="start"
            aria-label="Restart clip"
          >
            <RestartIcon />
            <span className="btn-label">Restart</span>
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={() => jumpLine(-1)}
            disabled={!ready}
            data-tip="Jump back one line · ←"
            aria-label="Previous line"
          >
            <PrevIcon />
            <span className="btn-label">Back</span>
          </button>
          <button
            type="button"
            className="play-btn"
            onClick={togglePlay}
            disabled={!ready}
            data-tip={playing ? "Pause · Space" : "Play · Space"}
            aria-label={playing ? "Pause" : "Play"}
          >
            {playing ? <PauseIcon /> : <PlayIcon />}
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={() => jumpLine(1)}
            disabled={!ready}
            data-tip="Jump ahead one line · →"
            aria-label="Next line"
          >
            <NextIcon />
            <span className="btn-label">Next</span>
          </button>
          <button
            type="button"
            className={`icon-btn toggle ${loop ? "on" : ""}`}
            onClick={() => setLoop((v) => !v)}
            aria-pressed={loop}
            data-tip={loop ? "Repeating the clip. Click to play once · L" : "Playing once. Click to repeat · L"}
            aria-label="Loop"
          >
            <LoopIcon />
            <span className="btn-label">Loop</span>
            {loopCount > 0 && <span className="loop-count">{loopCount}</span>}
          </button>
        </div>
        <div className="transport-side">
          <span className="clip-clock" data-tip="Position in this clip">
            {formatTime(time - clip.startSec)} / {formatTime(duration)}
          </span>
          <button
            type="button"
            className={`pill-btn ${rate !== 1 ? "on" : ""}`}
            onClick={() => setRate((r) => RATES[(RATES.indexOf(r as (typeof RATES)[number]) + 1) % RATES.length])}
            data-tip={rate === 1 ? "Normal speed. Click for slower (0.75×)" : "Slow (0.75×). Click for normal speed"}
            aria-label={`Playback speed ${rate}×`}
          >
            {rate}×
          </button>
          <button
            type="button"
            className={`pill-btn ${cc ? "on" : ""}`}
            onClick={() => setCc((v) => !v)}
            aria-pressed={cc}
            data-tip={cc ? "Hide captions on the video" : "Show captions on the video"}
            data-tip-align="end"
          >
            CC
          </button>
        </div>
      </div>

      <div className="stage-text">
        {info}
        <div className="transcript" ref={transcriptRef}>
          {clip.segments.length === 0 ? (
            <p className="transcript-empty">No transcript for this clip.</p>
          ) : (
            clip.segments.map((seg, i) => (
              <button
                key={`${clip.id}-${i}`}
                type="button"
                ref={(el) => {
                  lineRefs.current[i] = el;
                }}
                className={`line ${i === activeIndex ? "active" : ""} ${i < activeIndex ? "past" : ""}`}
                title="Play from this line"
                onClick={() => playFrom(Math.max(seg.start, clip.startSec))}
              >
                {seg.text}
              </button>
            ))
          )}
        </div>
      </div>

      <div className="stage-rating">{rating}</div>
    </div>
  );
}

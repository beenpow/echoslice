import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { HeadphonesIcon, LoopIcon, NextIcon, PauseIcon, PlayIcon, PrevIcon, RestartIcon } from "./Icons";
import type { Clip, Segment } from "../api/today";
import { buildClipAudio } from "../lib/clipAudio";
import { formatTime } from "../lib/format";
import { loadYouTubeApi, YT_BUFFERING, YT_PLAYING, type YTPlayer } from "../lib/youtube";

const TICK_MS = 80;
const END_EPS = 0.03;
const SEEK_SETTLE_MS = 400; // getCurrentTime() still reports the old position right after a seek
const RATES = [1, 0.75] as const;
const AUDIO_MODE_KEY = "echoslice-audio-mode";
// 0.1 s of silence. iOS only lets play() begin inside a tap, so a tap plays this first and the
// element may then start the real clip once it has been prepared.
const SILENCE =
  "data:audio/wav;base64,UklGRkQDAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YSADAACA" + "gICA".repeat(266) + "gA==";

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

// The clip as a small audio file. `base` maps the file's clock onto the clip's (YouTube) clock:
// clip time = base + audio.currentTime.
type AudioInfo = { clipId: number; url: string; base: number; duration: number };

export default function ClipPlayer({ clip, info, rating }: Props) {
  const hostRef = useRef<HTMLDivElement>(null);
  const playerRef = useRef<YTPlayer | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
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

  const [audioWanted, setAudioWanted] = useState(() => localStorage.getItem(AUDIO_MODE_KEY) === "1");
  const [audioInfo, setAudioInfo] = useState<AudioInfo | null>(null);
  const [audioError, setAudioError] = useState<{ clipId: number; message: string } | null>(null);
  const audioMode = audioWanted && !!clip.audio; // talks without an audio track stay on video
  const audioReady = audioMode && audioInfo?.clipId === clip.id;
  const audioFailed = audioMode && audioError?.clipId === clip.id;

  // reset per-clip state when the clip changes
  const [shownClipId, setShownClipId] = useState(clip.id);
  if (shownClipId !== clip.id) {
    setShownClipId(clip.id);
    setLoopCount(0);
    setActiveIndex(-1);
    setTime(clip.startSec);
    setPlaying(false);
  }

  const clipRef = useRef(clip);
  const loopRef = useRef(loop);
  const rateRef = useRef(rate);
  const ccRef = useRef(cc);
  const playingRef = useRef(playing);
  const audioModeRef = useRef(audioMode);
  const audioInfoRef = useRef<AudioInfo | null>(null);
  const wantPlayRef = useRef(false); // play as soon as the audio file is ready
  const onPlayingRef = useRef<() => void>(() => {});
  useEffect(() => {
    clipRef.current = clip;
    loopRef.current = loop;
    rateRef.current = rate;
    ccRef.current = cc;
    playingRef.current = playing;
    audioModeRef.current = audioMode;
    audioInfoRef.current = audioReady ? audioInfo : null;
  }, [clip, loop, rate, cc, playing, audioMode, audioReady, audioInfo]);

  // ---- one clock for both engines (seconds on the clip's YouTube clock) ----

  const currentTime = useCallback((): number => {
    const c = clipRef.current;
    if (audioModeRef.current) {
      const a = audioRef.current;
      const ai = audioInfoRef.current;
      return a && ai ? ai.base + a.currentTime : c.startSec;
    }
    return playerRef.current?.getCurrentTime() ?? c.startSec;
  }, []);

  const seek = useCallback((sec: number) => {
    if (audioModeRef.current) {
      const a = audioRef.current;
      const ai = audioInfoRef.current;
      if (a && ai) a.currentTime = Math.min(Math.max(0, sec - ai.base), Math.max(0, ai.duration - 0.05));
    } else {
      ignoreUntil.current = performance.now() + SEEK_SETTLE_MS;
      playerRef.current?.seekTo(sec, true);
    }
    setTime(sec);
    setActiveIndex(activeSegment(clipRef.current.segments, sec));
  }, []);

  const startPlayback = useCallback(() => {
    if (audioModeRef.current) {
      const a = audioRef.current;
      if (!a) return;
      if (audioInfoRef.current) {
        a.play().catch(() => {});
      } else {
        wantPlayRef.current = true;
        a.loop = false;
        a.src = SILENCE;
        a.play().catch(() => {});
      }
    } else {
      playerRef.current?.playVideo();
    }
  }, []);

  const pausePlayback = useCallback(() => {
    wantPlayRef.current = false;
    if (audioModeRef.current) audioRef.current?.pause();
    else playerRef.current?.pauseVideo();
  }, []);

  const play = useCallback(() => {
    const c = clipRef.current;
    if (!audioModeRef.current) {
      const t = currentTime();
      if (t < c.startSec - 0.5 || t >= c.endSec - END_EPS) seek(c.startSec);
    }
    startPlayback();
  }, [currentTime, seek, startPlayback]);

  const togglePlay = useCallback(() => {
    let isPlaying: boolean;
    if (audioModeRef.current) {
      const a = audioRef.current;
      isPlaying = wantPlayRef.current || (!!a && !a.paused && !!audioInfoRef.current);
    } else {
      const state = playerRef.current?.getPlayerState();
      isPlaying = state === YT_PLAYING || state === YT_BUFFERING;
    }
    if (isPlaying) pausePlayback();
    else play();
  }, [play, pausePlayback]);

  const playFrom = useCallback(
    (sec: number) => {
      seek(sec);
      startPlayback();
    },
    [seek, startPlayback],
  );

  const jumpLine = useCallback(
    (delta: number) => {
      const segs = clipRef.current.segments;
      if (segs.length === 0) return;
      const next = Math.min(segs.length - 1, Math.max(0, activeSegment(segs, currentTime()) + delta));
      playFrom(Math.max(segs[next].start, clipRef.current.startSec));
    },
    [playFrom, currentTime],
  );

  const toggleAudioMode = useCallback(() => {
    const wasPlaying = playingRef.current;
    pausePlayback();
    const next = !audioModeRef.current;
    audioModeRef.current = next; // the calls below must already address the new engine
    setAudioWanted(next);
    localStorage.setItem(AUDIO_MODE_KEY, next ? "1" : "0");
    setPlaying(false);
    if (wasPlaying) startPlayback(); // still inside the tap, so iOS allows it
  }, [pausePlayback, startPlayback]);

  // ---- YouTube ----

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
            if (audioModeRef.current) return;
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
    if (audioRef.current) audioRef.current.playbackRate = rate;
  }, [ready, rate, clip.id, audioReady]);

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

  // ---- audio only ----

  // Prepare the clip as its own small file. The player's native loop then repeats it,
  // which keeps working with the screen off (script-driven seeking does not).
  const audioTrack = clip.audio;
  useEffect(() => {
    if (!audioMode || !audioTrack) return;
    let cancelled = false;
    let url: string | null = null;
    const a = audioRef.current;

    buildClipAudio(audioTrack.url, audioTrack.start, audioTrack.end)
      .then((built) => {
        if (cancelled || !a) return;
        url = URL.createObjectURL(built.blob);
        const info: AudioInfo = {
          clipId: clip.id,
          url,
          base: clip.startSec + (built.start - audioTrack.start),
          duration: built.duration,
        };
        audioInfoRef.current = info;
        a.src = url;
        a.loop = loopRef.current;
        a.playbackRate = rateRef.current;
        setAudioInfo(info);
        if (wantPlayRef.current) {
          wantPlayRef.current = false;
          a.play().catch(() => {});
        }
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        wantPlayRef.current = false;
        setAudioError({ clipId: clip.id, message: e instanceof Error ? e.message : "could not load audio" });
      });

    return () => {
      cancelled = true;
      if (a) {
        a.pause();
        a.removeAttribute("src");
        a.load();
      }
      audioInfoRef.current = null;
      if (url) URL.revokeObjectURL(url);
    };
  }, [audioMode, audioTrack, clip.id, clip.startSec]);

  useEffect(() => {
    if (audioRef.current && audioReady) audioRef.current.loop = loop;
  }, [loop, audioReady]);

  // audio element -> state. Events from the silent placeholder are ignored.
  useEffect(() => {
    const a = audioRef.current;
    if (!a) return;
    const real = () => audioModeRef.current && !!audioInfoRef.current && a.src === audioInfoRef.current.url;
    const onPlay = () => {
      if (real()) setPlaying(true);
    };
    const onPause = () => {
      if (audioModeRef.current && !wantPlayRef.current) setPlaying(false);
    };
    const onEnded = () => {
      if (!real()) return; // the placeholder finished
      a.currentTime = 0;
      setPlaying(false);
      setTime(clipRef.current.startSec);
      setActiveIndex(-1);
    };
    a.addEventListener("playing", onPlay);
    a.addEventListener("pause", onPause);
    a.addEventListener("ended", onEnded);
    return () => {
      a.removeEventListener("playing", onPlay);
      a.removeEventListener("pause", onPause);
      a.removeEventListener("ended", onEnded);
    };
  }, []);

  // lock screen / earbud controls
  useEffect(() => {
    if (!audioReady || !("mediaSession" in navigator)) return;
    navigator.mediaSession.metadata = new MediaMetadata({
      title: clip.title?.trim() || "EchoSlice",
      artist: clip.speaker ?? "TED",
      album: "EchoSlice",
    });
    navigator.mediaSession.setActionHandler("play", () => audioRef.current?.play().catch(() => {}));
    navigator.mediaSession.setActionHandler("pause", () => audioRef.current?.pause());
    return () => {
      navigator.mediaSession.setActionHandler("play", null);
      navigator.mediaSession.setActionHandler("pause", null);
    };
  }, [audioReady, clip.id, clip.title, clip.speaker]);

  // ---- follow playback: transcript highlight, loop count, stay inside the clip ----

  useEffect(() => {
    if (!playing) return;
    let lastAudioT = audioRef.current?.currentTime ?? 0;
    let hiddenAt = 0;

    const id = window.setInterval(() => {
      const c = clipRef.current;

      if (audioModeRef.current) {
        const a = audioRef.current;
        const ai = audioInfoRef.current;
        if (!a || !ai) return;
        if (a.currentTime + 1 < lastAudioT) setLoopCount((n) => n + 1); // the file wrapped around
        lastAudioT = a.currentTime;
        const t = ai.base + a.currentTime;
        setTime(t);
        setActiveIndex(activeSegment(c.segments, t));
        return;
      }

      const p = playerRef.current;
      if (!p || performance.now() < ignoreUntil.current) return;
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

    // With the screen off this page does not run, but the audio keeps looping:
    // work out how many times it went around while we were not looking.
    const onVisibility = () => {
      const a = audioRef.current;
      const ai = audioInfoRef.current;
      if (!audioModeRef.current || !a || !ai) return;
      if (document.hidden) {
        hiddenAt = Date.now();
      } else if (hiddenAt && !a.paused && a.loop) {
        const played = ((Date.now() - hiddenAt) / 1000) * a.playbackRate;
        const wraps = Math.floor((lastAudioT + played) / ai.duration);
        if (wraps > 0) setLoopCount((n) => n + wraps);
        lastAudioT = a.currentTime;
        hiddenAt = 0;
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisibility);
    };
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
      } else if (e.code === "KeyA" && clipRef.current.audio) {
        toggleAudioMode();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [togglePlay, playFrom, jumpLine, toggleAudioMode]);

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

  const canPlay = audioMode ? !audioFailed : ready;
  const duration = clip.endSec - clip.startSec;
  const progress = Math.min(1, Math.max(0, (time - clip.startSec) / duration));

  return (
    <div className="stage">
      <div className={`stage-video ${audioMode ? "audio-on" : ""}`}>
        <div className="player-frame">
          <div ref={hostRef} className="player-embed" aria-label="YouTube clip player" />
        </div>
        {audioMode && (
          <div className="audio-panel" role="status">
            <HeadphonesIcon size={22} />
            <div>
              <strong>Audio only</strong>
              <span>
                {audioFailed
                  ? `Could not load the audio (${audioError?.message}). Switch back to video.`
                  : audioReady
                    ? "Keeps looping with the screen off."
                    : "Preparing audio…"}
              </span>
            </div>
          </div>
        )}
        <audio ref={audioRef} playsInline preload="auto" />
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
            disabled={!canPlay}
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
            disabled={!canPlay}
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
            disabled={!canPlay}
            data-tip={playing ? "Pause · Space" : "Play · Space"}
            aria-label={playing ? "Pause" : "Play"}
          >
            {playing ? <PauseIcon /> : <PlayIcon />}
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={() => jumpLine(1)}
            disabled={!canPlay}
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
            className={`pill-btn icon ${audioMode ? "on" : ""}`}
            onClick={toggleAudioMode}
            disabled={!clip.audio}
            aria-pressed={audioMode}
            aria-label="Audio only"
            data-tip={
              !clip.audio
                ? "This talk has no audio-only track"
                : audioMode
                  ? "Audio only is on: keeps looping with the screen off. Click for video · A"
                  : "Audio only: keeps looping with the screen off (for walking) · A"
            }
            data-tip-align="end"
          >
            <HeadphonesIcon size={18} />
          </button>
          {!audioMode && (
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
          )}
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

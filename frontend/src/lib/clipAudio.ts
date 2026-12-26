// Build a short audio file for one clip, in the browser, from an audio-only HLS track.
// TS segments -> AAC frames -> keep the frames inside [start, end) -> .m4a Blob.
// A file played with the native `loop` attribute keeps looping with the phone's screen off;
// seeking around a long stream from script does not.

export type ClipAudio = {
  blob: Blob;
  start: number; // where the file really begins on the track's clock (frame aligned)
  duration: number;
};

type Segment = { url: string; start: number; end: number };

export function parsePlaylist(text: string, baseUrl: string): Segment[] {
  const segs: Segment[] = [];
  let t = 0;
  let dur: number | null = null;
  for (const line of text.split("\n")) {
    const l = line.trim();
    if (l.startsWith("#EXTINF:")) {
      dur = parseFloat(l.slice(8));
    } else if (l && !l.startsWith("#") && dur != null) {
      segs.push({ url: new URL(l, baseUrl).href, start: t, end: t + dur });
      t += dur;
      dur = null;
    }
  }
  return segs;
}

// Elementary audio stream (ADTS) out of an MPEG-TS segment.
export function tsToAdts(buf: ArrayBuffer): Uint8Array {
  const b = new Uint8Array(buf);
  const parts: Uint8Array[] = [];
  let audioPid = -1;
  for (let p = 0; p + 188 <= b.length; p += 188) {
    if (b[p] !== 0x47) continue;
    const pusi = (b[p + 1] & 0x40) !== 0;
    const pid = ((b[p + 1] & 0x1f) << 8) | b[p + 2];
    const afc = (b[p + 3] >> 4) & 3;
    if (!(afc & 1)) continue; // no payload
    let o = p + 4;
    if (afc & 2) o += 1 + b[p + 4]; // adaptation field
    if (o >= p + 188) continue;
    if (pusi && b[o] === 0 && b[o + 1] === 0 && b[o + 2] === 1) {
      const streamId = b[o + 3];
      if (streamId >= 0xc0 && streamId <= 0xdf) {
        if (audioPid === -1) audioPid = pid;
        if (pid === audioPid) parts.push(b.subarray(o + 9 + b[o + 8], p + 188));
      }
    } else if (pid === audioPid) {
      parts.push(b.subarray(o, p + 188));
    }
  }
  return concat(parts);
}

function concat(parts: Uint8Array[]): Uint8Array {
  let n = 0;
  for (const c of parts) n += c.length;
  const out = new Uint8Array(n);
  let w = 0;
  for (const c of parts) {
    out.set(c, w);
    w += c.length;
  }
  return out;
}

const SAMPLE_RATES = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350];

type AacConfig = { objectType: number; rateIndex: number; rate: number; channels: number };
type AacFrames = { frames: Uint8Array[]; config: AacConfig | null };

// Raw AAC frames (ADTS headers removed) and the stream's configuration.
export function splitFrames(es: Uint8Array): AacFrames {
  const frames: Uint8Array[] = [];
  let config: AacConfig | null = null;
  let i = 0;
  while (i + 7 <= es.length) {
    if (es[i] !== 0xff || (es[i + 1] & 0xf6) !== 0xf0) {
      i++;
      continue;
    }
    const len = ((es[i + 3] & 3) << 11) | (es[i + 4] << 3) | (es[i + 5] >> 5);
    if (len < 7 || i + len > es.length) break;
    const header = es[i + 1] & 1 ? 7 : 9; // 9 when a CRC follows
    if (!config) {
      const rateIndex = (es[i + 2] >> 2) & 0xf;
      config = {
        objectType: ((es[i + 2] >> 6) & 3) + 1,
        rateIndex,
        rate: SAMPLE_RATES[rateIndex],
        channels: ((es[i + 2] & 1) << 2) | (es[i + 3] >> 6),
      };
    }
    frames.push(es.subarray(i + header, i + len));
    i += len;
  }
  return { frames, config };
}

// ---- minimal .m4a writer (one AAC track, every frame 1024 samples) ----

const u8 = (...v: number[]) => new Uint8Array(v);
const u16 = (v: number) => u8((v >> 8) & 255, v & 255);
const u32 = (v: number) => u8((v >>> 24) & 255, (v >>> 16) & 255, (v >>> 8) & 255, v & 255);
const str = (s: string) => new Uint8Array([...s].map((c) => c.charCodeAt(0)));
const zeros = (n: number) => new Uint8Array(n);

function box(type: string, ...payload: Uint8Array[]): Uint8Array {
  const body = concat(payload);
  return concat([u32(body.length + 8), str(type), body]);
}

const MATRIX = concat([u32(0x10000), u32(0), u32(0), u32(0), u32(0x10000), u32(0), u32(0), u32(0), u32(0x40000000)]);

export function muxM4a(frames: Uint8Array[], cfg: AacConfig): Uint8Array {
  const n = frames.length;
  const duration = n * 1024;
  const asc = u8((cfg.objectType << 3) | (cfg.rateIndex >> 1), ((cfg.rateIndex & 1) << 7) | (cfg.channels << 3));

  const esds = box(
    "esds",
    u32(0),
    u8(0x03, 25), u16(0), u8(0), // ES descriptor
    u8(0x04, 17, 0x40, 0x15), zeros(3), u32(0), u32(0), // decoder config: AAC, audio stream
    u8(0x05, 2), asc, // AudioSpecificConfig
    u8(0x06, 1, 0x02),
  );
  const mp4a = box(
    "mp4a",
    zeros(6), u16(1), zeros(8), u16(cfg.channels), u16(16), zeros(4), u32(cfg.rate << 16),
    esds,
  );
  const sizes = new Uint8Array(n * 4);
  frames.forEach((f, i) => sizes.set(u32(f.length), i * 4));

  const stco = box("stco", u32(0), u32(1), u32(0)); // patched below
  const stbl = box(
    "stbl",
    box("stsd", u32(0), u32(1), mp4a),
    box("stts", u32(0), u32(1), u32(n), u32(1024)),
    box("stsc", u32(0), u32(1), u32(1), u32(n), u32(1)),
    box("stsz", u32(0), u32(0), u32(n), sizes),
    stco,
  );
  const moov = box(
    "moov",
    box("mvhd", u32(0), u32(0), u32(0), u32(cfg.rate), u32(duration), u32(0x10000), u16(0x100), zeros(10), MATRIX, zeros(24), u32(2)),
    box(
      "trak",
      box("tkhd", u32(7), u32(0), u32(0), u32(1), u32(0), u32(duration), zeros(8), u16(0), u16(0), u16(0x100), u16(0), MATRIX, u32(0), u32(0)),
      box(
        "mdia",
        box("mdhd", u32(0), u32(0), u32(0), u32(cfg.rate), u32(duration), u16(0x55c4), u16(0)),
        box("hdlr", u32(0), u32(0), str("soun"), zeros(12), str("SoundHandler"), u8(0)),
        box(
          "minf",
          box("smhd", u32(0), u16(0), u16(0)),
          box("dinf", box("dref", u32(0), u32(1), box("url ", u32(1)))),
          stbl,
        ),
      ),
    ),
  );
  const ftyp = box("ftyp", str("M4A "), u32(0), str("M4A "), str("mp42"), str("isom"));
  const mdat = box("mdat", concat(frames));

  const out = concat([ftyp, moov, mdat]);
  // stco is the last box in moov: its single entry is the final 4 bytes of moov
  out.set(u32(ftyp.length + moov.length + 8), ftyp.length + moov.length - 4);
  return out;
}

export async function buildClipAudio(playlistUrl: string, start: number, end: number): Promise<ClipAudio> {
  const res = await fetch(playlistUrl);
  if (!res.ok) throw new Error(`audio track not available (${res.status})`);
  const segs = parsePlaylist(await res.text(), playlistUrl).filter((s) => s.end > start && s.start < end);
  if (!segs.length) throw new Error("clip is outside the audio track");

  const bufs = await Promise.all(
    segs.map(async (s) => {
      const r = await fetch(s.url);
      if (!r.ok) throw new Error(`audio segment not available (${r.status})`);
      return r.arrayBuffer();
    }),
  );

  const kept: Uint8Array[] = [];
  let config: AacConfig | null = null;
  let first: number | null = null;
  bufs.forEach((buf, k) => {
    const part = splitFrames(tsToAdts(buf));
    if (!part.config) return;
    config = config ?? part.config;
    const dt = 1024 / part.config.rate;
    part.frames.forEach((f, i) => {
      const t = segs[k].start + i * dt; // frames are contiguous inside a segment
      if (t + dt > start && t < end) {
        kept.push(f);
        if (first == null) first = t;
      }
    });
  });
  if (!kept.length || !config || first == null) throw new Error("no audio in the clip range");

  const cfg: AacConfig = config;
  const bytes = muxM4a(kept, cfg);
  return {
    blob: new Blob([bytes.buffer as ArrayBuffer], { type: "audio/mp4" }),
    start: first,
    duration: (kept.length * 1024) / cfg.rate,
  };
}

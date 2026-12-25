// Mirrors the props JSON written by reels_bot/render/remotion.py (FR-RND-2).

export type Layer = {src: string; src_from: number; playback_rate: number};

export type Shot = {
  kind: 'broll' | 'recording' | 'split';
  start: number;
  end: number;
  layers: Layer[];
  text: string;
  point_index: number | null;
  zoom: boolean;
  active_layer: number | null;
};

export type CaptionWord = {text: string; start: number; end: number};

// Phrases grouped in Python (reels_bot/render/captions.py); each stays up from start to end.
export type CaptionGroup = {words: CaptionWord[]; start: number; end: number};

export type VideoProps = {
  format: string;
  fps: number;
  width: number;
  height: number;
  durationInFrames: number;
  voice: string;
  music: string | null;
  musicVolume: number;
  shots: Shot[];
  captions: CaptionGroup[];
  tools: {name: string; domain: string}[];
  safeZone: {bottomPct: number; rightPct: number; captionTopPct: number; captionLeftPct: number};
};

export type Theme = {
  name: string;
  accent: string;
  text: string;
  panel: string;
  font: string;
  hookSize: number;
  badge: string | null;
};

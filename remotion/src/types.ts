// Mirrors the props JSON written by reels_bot/render/remotion.py (FR-RND-2).

export type Layer = {src: string; src_from: number; playback_rate: number};

export type Shot = {
  kind: 'recording' | 'split' | 'outro';
  start: number;
  end: number;
  layers: Layer[];
  text: string;
  point_index: number | null;
  zoom: boolean;
  active_layer: number | null;
  backdrop: string | null;
};

export type CaptionWord = {text: string; start: number; end: number; segment: number; group: number};

export type Tool = {name: string; domain: string};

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
  captions: CaptionWord[];
  tools: Tool[];
  safeZone: {bottomPct: number; rightPct: number; captionTopPct: number; captionLeftPct: number};
};

export type Theme = {
  name: string;
  accent: string;
  onAccent: string;
  text: string;
  background: [string, string];
  font: string;
  hookSize: number;
  badge: string | null;
};

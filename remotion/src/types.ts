// Mirrors the props JSON written by reels_bot/render/remotion.py (FR-RND-2).

/** From at_s on, the close-up is centred on x, y (parts of the page, 0 to 1); zoom 1 is the whole page. */
export type Focus = {at_s: number; x: number; y: number; zoom: number};

export type Layer = {src: string; src_from: number; playback_rate: number; focus?: Focus[]};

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

export type Tool = {name: string; domain: string; summary?: string};

/** The cover image: a few big words over the top of the tool's own page. */
export type ThumbnailContent = {headline: string; covers: Layer[]};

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
  brand: string;
  thumbnail: ThumbnailContent;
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

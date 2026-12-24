import React from 'react';
import {
  AbsoluteFill,
  Easing,
  OffthreadVideo,
  interpolate,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import type {Focus, Layer, Theme} from './types';

export const toFrames = (seconds: number, fps: number) => Math.max(0, Math.round(seconds * fps));

const PAGE_RATIO = 1920 / 1080; // recordings are filmed at this shape
const BAR_HEIGHT = 64;
const CLOSE_UP_S = 0.45;

/** Where the camera looks at this moment, moving smoothly from each close-up to the next. */
const cameraAt = (seconds: number, focus: Focus[]) =>
  focus.reduce(
    (at, next) => {
      const p = interpolate(seconds, [next.at_s, next.at_s + CLOSE_UP_S], [0, 1], {
        extrapolateLeft: 'clamp',
        extrapolateRight: 'clamp',
        easing: Easing.inOut(Easing.cubic),
      });
      return {x: at.x + (next.x - at.x) * p, y: at.y + (next.y - at.y) * p, zoom: at.zoom + (next.zoom - at.zoom) * p};
    },
    {x: 0.5, y: 0.34, zoom: 1},
  );

export const Backdrop: React.FC<{theme: Theme; clip: string | null; dim?: number}> = ({theme, clip, dim = 0.62}) => {
  const frame = useCurrentFrame();
  const drift = Math.sin(frame / 70) * 6;
  const [from, to] = theme.background;
  return (
    <AbsoluteFill style={{background: `linear-gradient(165deg, ${from}, ${to})`}}>
      {clip ? (
        <>
          <OffthreadVideo
            src={staticFile(clip)}
            muted
            style={{width: '100%', height: '100%', objectFit: 'cover', filter: 'blur(14px)', transform: 'scale(1.08)'}}
          />
          <AbsoluteFill style={{background: from, opacity: dim}} />
        </>
      ) : null}
      <AbsoluteFill
        style={{
          background: `radial-gradient(circle at ${78 + drift}% ${10 - drift / 2}%, ${theme.accent}40, transparent 42%)`,
        }}
      />
    </AbsoluteFill>
  );
};

type CardProps = {
  layer: Layer;
  domain: string;
  theme: Theme;
  top: number;
  left: number;
  width: number;
  height: number;
  /** Which part of the page to keep in view when the card is shorter than the page: 0 top, 1 bottom. */
  centerY?: number;
  zoom?: boolean;
  outlined?: boolean;
  opacity?: number;
};

/** The website in a browser window, so nothing has to be written over it. */
export const BrowserCard: React.FC<CardProps> = ({
  layer, domain, theme, top, left, width, height, centerY, zoom = false, outlined = false, opacity = 1,
}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const settle = interpolate(frame, [0, 12], [1.025, 1], {
    extrapolateRight: 'clamp',
    easing: Easing.out(Easing.cubic),
  });
  // FR-RND-3: a slow push in; small enough that no line of the page runs out of the window.
  const push = zoom ? interpolate(frame, [0, durationInFrames], [1, 1.035], {extrapolateRight: 'clamp'}) : 1;
  const camera = cameraAt(frame / fps, layer.focus ?? []);
  const view = height - BAR_HEIGHT;
  const pageHeight = width * PAGE_RATIO;
  const shift =
    centerY === undefined ? 0 : Math.min(0, Math.max(view - pageHeight, view / 2 - centerY * pageHeight));
  return (
    <div
      style={{
        position: 'absolute', top, left, width, height, opacity,
        borderRadius: 34, overflow: 'hidden', background: '#fff',
        transform: `scale(${settle})`,
        boxShadow: `0 30px 80px rgba(0,0,0,0.55), 0 0 0 ${outlined ? 7 : 2}px ${outlined ? theme.accent : 'rgba(255,255,255,0.16)'}`,
      }}
    >
      <div
        style={{
          height: BAR_HEIGHT, display: 'flex', alignItems: 'center', gap: 12, padding: '0 26px', background: '#22252d',
        }}
      >
        {['#ff5f57', '#febc2e', '#28c840'].map((c) => (
          <span key={c} style={{width: 17, height: 17, borderRadius: 99, background: c}} />
        ))}
        <span
          style={{
            marginLeft: 16, flex: 1, height: 42, borderRadius: 21, background: '#343842', color: '#e8eaf0',
            fontFamily: '"Segoe UI", Arial, sans-serif', fontSize: 27, fontWeight: 600, lineHeight: '40px',
            textAlign: 'center', overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis', padding: '0 20px',
          }}
        >
          {domain}
        </span>
      </div>
      <div style={{position: 'relative', height: view, overflow: 'hidden'}}>
        <OffthreadVideo
          src={staticFile(layer.src)}
          muted
          trimBefore={toFrames(layer.src_from, fps)}
          playbackRate={layer.playback_rate}
          style={{
            position: 'absolute', top: shift, left: 0, width, height: pageHeight,
            transform: `scale(${push * camera.zoom})`, transformOrigin: `${camera.x * 100}% ${camera.y * 100}%`,
          }}
        />
      </div>
    </div>
  );
};

import React from 'react';
import {
  AbsoluteFill,
  Audio,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import type {CaptionGroup, Layer, Shot, Theme, VideoProps} from './types';

// Titles live in their own band above the website, so they never cover the page's own text.
const BAND_PX = 330;

const toFrames = (seconds: number, fps: number) => Math.max(0, Math.round(seconds * fps));

const Footage: React.FC<{layer: Layer; zoom: boolean; style?: React.CSSProperties; anchorTop?: boolean}> = ({
  layer,
  zoom,
  style,
  anchorTop = false,
}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  // FR-RND-3: slow zoom and pan on each highlighted section.
  const scale = zoom ? interpolate(frame, [0, durationInFrames], [1.0, 1.12], {extrapolateRight: 'clamp'}) : 1;
  const panY = zoom ? interpolate(frame, [0, durationInFrames], [0, -40], {extrapolateRight: 'clamp'}) : 0;
  return (
    <AbsoluteFill style={{overflow: 'hidden', ...style}}>
      <OffthreadVideo
        src={staticFile(layer.src)}
        muted
        trimBefore={toFrames(layer.src_from, fps)}
        playbackRate={layer.playback_rate}
        style={{
          width: '100%',
          height: '100%',
          objectFit: 'cover',
          objectPosition: anchorTop ? 'center top' : 'center center',
          transformOrigin: 'center 40%',
          transform: `scale(${scale}) translateY(${panY}px)`,
        }}
      />
    </AbsoluteFill>
  );
};

const BigText: React.FC<{text: string; theme: Theme}> = ({text, theme}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const pop = spring({frame, fps, config: {damping: 14, stiffness: 120}});
  return (
    <div
      style={{
        position: 'absolute',
        top: '24%',
        left: '6%',
        width: '79%', // stays clear of the right 15% (FR-RND-4)
        fontFamily: theme.font,
        fontSize: theme.hookSize,
        fontWeight: 900,
        lineHeight: 1.1,
        color: theme.text,
        textShadow: '0 6px 24px rgba(0,0,0,0.7)',
        transform: `scale(${0.85 + 0.15 * pop})`,
        opacity: pop,
      }}
    >
      {text}
    </div>
  );
};

const PointText: React.FC<{text: string; index: number | null; theme: Theme}> = ({text, index, theme}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const slide = spring({frame, fps, config: {damping: 16}});
  return (
    <div
      style={{
        position: 'absolute',
        top: 112,
        left: '6%',
        maxWidth: '79%',
        padding: '14px 26px',
        borderRadius: 16,
        background: 'rgba(255,255,255,0.06)',
        borderLeft: `10px solid ${theme.accent}`,
        fontFamily: theme.font,
        fontSize: 54,
        lineHeight: 1.12,
        fontWeight: 800,
        color: theme.text,
        transform: `translateX(${(1 - slide) * -120}px)`,
        opacity: slide,
      }}
    >
      {index !== null ? <span style={{color: theme.accent, marginRight: 16}}>{index + 1}.</span> : null}
      {text}
    </div>
  );
};

const Band: React.FC<{theme: Theme}> = ({theme}) => (
  <div style={{position: 'absolute', top: 0, left: 0, right: 0, height: BAND_PX, background: '#000'}}>
    <div style={{position: 'absolute', inset: 0, background: theme.panel}} />
    <div style={{position: 'absolute', left: 0, right: 0, bottom: 0, height: 4, background: theme.accent}} />
  </div>
);

const Scrim: React.FC = () => (
  <AbsoluteFill
    style={{background: 'linear-gradient(180deg, rgba(0,0,0,0.72) 0%, rgba(0,0,0,0.45) 55%, rgba(0,0,0,0.2) 100%)'}}
  />
);

const ShotView: React.FC<{shot: Shot; theme: Theme; tools: VideoProps['tools']}> = ({shot, theme, tools}) => {
  if (shot.kind === 'split') {
    return (
      <AbsoluteFill style={{background: '#000'}}>
        {shot.layers.slice(0, 2).map((layer, i) => (
          <div
            key={i}
            style={{
              position: 'absolute',
              left: 0,
              width: '100%',
              top: i === 0 ? BAND_PX : BAND_PX + (1920 - BAND_PX) / 2,
              height: (1920 - BAND_PX) / 2,
              overflow: 'hidden',
              outline: shot.active_layer === i ? `8px solid ${theme.accent}` : 'none',
              outlineOffset: -8,
              opacity: shot.active_layer === null || shot.active_layer === i ? 1 : 0.55,
            }}
          >
            <Footage layer={layer} zoom={false} />
            <div
              style={{
                position: 'absolute',
                left: '6%',
                bottom: 24,
                padding: '8px 18px',
                borderRadius: 12,
                background: theme.panel,
                color: theme.text,
                fontFamily: theme.font,
                fontSize: 40,
                fontWeight: 800,
              }}
            >
              {tools[i]?.name ?? ''}
            </div>
          </div>
        ))}
        <Band theme={theme} />
        <PointText text={shot.text} index={shot.point_index} theme={theme} />
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'broll') {
    return (
      <AbsoluteFill>
        <Footage layer={shot.layers[0]} zoom={false} />
        <Scrim />
        <BigText text={shot.text} theme={theme} />
      </AbsoluteFill>
    );
  }
  if (shot.point_index === null) {
    // Hook and CTA: full-frame page under a dark scrim, so white text reads on light websites.
    return (
      <AbsoluteFill>
        <Footage layer={shot.layers[0]} zoom={false} />
        <Scrim />
        <BigText text={shot.text} theme={theme} />
      </AbsoluteFill>
    );
  }
  return (
    <AbsoluteFill style={{background: '#000'}}>
      <Footage layer={shot.layers[0]} zoom={shot.zoom} anchorTop style={{top: BAND_PX, height: 1920 - BAND_PX}} />
      <Band theme={theme} />
      <PointText text={shot.text} index={shot.point_index} theme={theme} />
    </AbsoluteFill>
  );
};

const Captions: React.FC<{groups: CaptionGroup[]; theme: Theme; safe: VideoProps['safeZone']}> = ({
  groups,
  theme,
  safe,
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const t = frame / fps;
  const group = groups.find((g) => t >= g.start && t < g.end);
  if (!group) return null;
  const pop = spring({frame: frame - Math.round(group.start * fps), fps, config: {damping: 15, stiffness: 220}});
  const current = group.words.reduce((last, w, i) => (t >= w.start ? i : last), 0);
  // FR-RND-4: never in the bottom 20% or the right 15% of the frame.
  const maxBottom = 100 - safe.bottomPct;
  return (
    <div
      style={{
        position: 'absolute',
        top: `${safe.captionTopPct}%`,
        left: `${safe.captionLeftPct}%`,
        width: `${100 - safe.captionLeftPct - safe.rightPct}%`,
        maxHeight: `${maxBottom - safe.captionTopPct}%`,
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'flex-start',
      }}
    >
      <div
        style={{
          // A dark pill keeps white captions readable on bright websites.
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          columnGap: 20,
          padding: '14px 30px 18px',
          borderRadius: 26,
          background: 'rgba(0,0,0,0.74)',
          boxShadow: '0 10px 30px rgba(0,0,0,0.35)',
          fontFamily: theme.font,
          fontSize: 74,
          fontWeight: 900,
          lineHeight: 1.12,
          textTransform: 'uppercase',
          textAlign: 'center',
          transform: `scale(${0.88 + 0.12 * pop})`,
          opacity: Math.min(1, pop * 1.4),
        }}
      >
        {group.words.map((w, i) => (
          <span key={i} style={{color: i === current ? theme.accent : theme.text}}>
            {w.text}
          </span>
        ))}
      </div>
    </div>
  );
};

const Badge: React.FC<{theme: Theme}> = ({theme}) =>
  theme.badge ? (
    <div
      style={{
        position: 'absolute',
        top: '2.5%',
        left: '6%',
        padding: '6px 16px',
        borderRadius: 999,
        background: theme.accent,
        color: '#000',
        fontFamily: theme.font,
        fontSize: 30,
        fontWeight: 900,
        letterSpacing: 1,
      }}
    >
      {theme.badge}
    </div>
  ) : null;

export const VideoTemplate: React.FC<{props: VideoProps; theme: Theme}> = ({props, theme}) => {
  const {fps} = useVideoConfig();
  return (
    <AbsoluteFill style={{background: '#000'}}>
      {props.shots.map((shot, i) => (
        <Sequence
          key={i}
          from={toFrames(shot.start, fps)}
          durationInFrames={Math.max(1, toFrames(shot.end - shot.start, fps))}
        >
          <ShotView shot={shot} theme={theme} tools={props.tools} />
        </Sequence>
      ))}
      <Badge theme={theme} />
      <Captions groups={props.captions} theme={theme} safe={props.safeZone} />
      <Audio src={staticFile(props.voice)} />
      {props.music ? <Audio src={staticFile(props.music)} volume={props.musicVolume} loop /> : null}
    </AbsoluteFill>
  );
};

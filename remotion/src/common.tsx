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
import type {CaptionWord, Layer, Shot, Theme, VideoProps} from './types';

const toFrames = (seconds: number, fps: number) => Math.max(0, Math.round(seconds * fps));

const Footage: React.FC<{layer: Layer; zoom: boolean; style?: React.CSSProperties}> = ({layer, zoom, style}) => {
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
        top: '7%',
        left: '6%',
        maxWidth: '79%',
        padding: '18px 28px',
        borderRadius: 18,
        background: theme.panel,
        borderLeft: `10px solid ${theme.accent}`,
        fontFamily: theme.font,
        fontSize: 58,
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
              top: i === 0 ? 0 : '50%',
              height: '50%',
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
        <PointText text={shot.text} index={shot.point_index} theme={theme} />
      </AbsoluteFill>
    );
  }
  if (shot.kind === 'broll') {
    return (
      <AbsoluteFill>
        <Footage layer={shot.layers[0]} zoom={false} />
        <AbsoluteFill style={{background: 'linear-gradient(180deg, rgba(0,0,0,0.55), rgba(0,0,0,0.25))'}} />
        <BigText text={shot.text} theme={theme} />
      </AbsoluteFill>
    );
  }
  return (
    <AbsoluteFill>
      <Footage layer={shot.layers[0]} zoom={shot.zoom} />
      {shot.point_index === null ? <BigText text={shot.text} theme={theme} /> : (
        <PointText text={shot.text} index={shot.point_index} theme={theme} />
      )}
    </AbsoluteFill>
  );
};

const WORDS_PER_GROUP = 3;

const Captions: React.FC<{words: CaptionWord[]; theme: Theme; safe: VideoProps['safeZone']}> = ({words, theme, safe}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const t = frame / fps;
  const current = words.findIndex((w) => t >= w.start && t < w.end + 0.15);
  if (current < 0) return null;
  const groupStart = current - (current % WORDS_PER_GROUP);
  const group = words.slice(groupStart, groupStart + WORDS_PER_GROUP);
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
        overflow: 'hidden',
        // Words are separate spans with no spaces between them, so wrapping must come from flex:
        // otherwise a wide group stays on one line and is clipped at the right safe-zone edge.
        display: 'flex',
        flexWrap: 'wrap',
        justifyContent: 'center',
        alignContent: 'flex-start',
        columnGap: 18,
        fontFamily: theme.font,
        fontSize: 72,
        fontWeight: 900,
        lineHeight: 1.15,
        textTransform: 'uppercase',
        WebkitTextStroke: '3px #000',
        textShadow: '0 4px 16px rgba(0,0,0,0.85)',
      }}
    >
      {group.map((w, i) => (
        <span key={i} style={{color: groupStart + i === current ? theme.accent : theme.text}}>
          {w.text}
        </span>
      ))}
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
      <Captions words={props.captions} theme={theme} safe={props.safeZone} />
      <Audio src={staticFile(props.voice)} />
      {props.music ? <Audio src={staticFile(props.music)} volume={props.musicVolume} loop /> : null}
    </AbsoluteFill>
  );
};

import React from 'react';
import {
  AbsoluteFill,
  Audio,
  Easing,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {Captions, SpokenText} from './captions';
import {Backdrop, BrowserCard, toFrames} from './footage';
import type {CaptionWord, Shot, Theme, Tool, VideoProps} from './types';

const LEFT = 65; // 6% of the width
const TEXT_WIDTH = 853; // up to the right 15%, which the apps cover with buttons (FR-RND-4)
const CARD = {left: 40, width: 1000};
const HOOK_CARD_TOP = 690;
const POINT_CARD_TOP = 340;
const CARD_BOTTOM = 1870;
const SPLIT = {top: 330, height: 440, gap: 24};
const MUSIC_FADE_S = 1;

const HookText: React.FC<{shot: Shot; words: CaptionWord[]; theme: Theme}> = ({shot, words, theme}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  // Starts almost full size: the first frame is also the cover people see while scrolling.
  const pop = spring({frame, fps, config: {damping: 13, stiffness: 160}});
  return (
    <div
      style={{
        position: 'absolute', top: 150, left: LEFT, width: TEXT_WIDTH, height: HOOK_CARD_TOP - 200,
        display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: 22,
        transform: `scale(${0.94 + 0.06 * pop})`, transformOrigin: 'left center',
      }}
    >
      {theme.badge ? (
        <span
          style={{
            alignSelf: 'flex-start', padding: '6px 20px', borderRadius: 99, background: theme.accent,
            color: theme.onAccent, fontFamily: theme.font, fontSize: 32, fontWeight: 900, letterSpacing: 1,
          }}
        >
          {theme.badge}
        </span>
      ) : null}
      <SpokenText text={shot.text} words={words} theme={theme} size={theme.hookSize} />
    </div>
  );
};

const PointHeader: React.FC<{shot: Shot; total: number; theme: Theme}> = ({shot, total, theme}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const slide = spring({frame, fps, config: {damping: 17, stiffness: 140}});
  const index = shot.point_index ?? 0;
  const fill = interpolate(frame, [0, durationInFrames], [0, 100], {extrapolateRight: 'clamp'});
  return (
    <div style={{position: 'absolute', top: 118, left: LEFT, width: TEXT_WIDTH}}>
      <div style={{display: 'flex', gap: 12, marginBottom: 22}}>
        {Array.from({length: total}, (_, i) => (
          <div key={i} style={{flex: 1, height: 9, borderRadius: 9, background: 'rgba(255,255,255,0.22)', overflow: 'hidden'}}>
            <div
              style={{height: '100%', borderRadius: 9, background: theme.accent, width: `${i < index ? 100 : i === index ? fill : 0}%`}}
            />
          </div>
        ))}
      </div>
      <div
        style={{
          display: 'flex', alignItems: 'center', gap: 24, height: 146,
          transform: `translateX(${(1 - slide) * -70}px)`, opacity: slide,
        }}
      >
        <span
          style={{
            flexShrink: 0, width: 88, height: 88, borderRadius: 26, display: 'grid', placeItems: 'center',
            background: theme.accent, color: theme.onAccent, fontFamily: theme.font, fontSize: 54, fontWeight: 900,
          }}
        >
          {index + 1}
        </span>
        <span
          style={{
            fontFamily: theme.font, color: theme.text, fontWeight: 850, lineHeight: 1.12, letterSpacing: -0.5,
            fontSize: shot.text.length > 34 ? 52 : 60,
          }}
        >
          {shot.text}
        </span>
      </div>
    </div>
  );
};

const Outro: React.FC<{shot: Shot; tools: Tool[]; theme: Theme}> = ({shot, tools, theme}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const rise = (delay: number) => {
    const p = spring({frame: frame - delay, fps, config: {damping: 15, stiffness: 150}});
    return {opacity: p, transform: `translateY(${(1 - p) * 50}px)`};
  };
  return (
    <div
      style={{
        position: 'absolute', top: 380, left: LEFT, width: TEXT_WIDTH,
        display: 'flex', flexDirection: 'column', gap: 30, fontFamily: theme.font, color: theme.text,
      }}
    >
      {tools.map((tool, i) => (
        <div
          key={tool.domain}
          style={{
            ...rise(i * 4), padding: tools.length > 1 ? '26px 36px' : '44px 44px', borderRadius: 34,
            background: 'rgba(12,13,18,0.86)', borderLeft: `12px solid ${theme.accent}`,
          }}
        >
          <div style={{fontSize: tools.length > 1 || tool.name.length > 26 ? 52 : 78, fontWeight: 900, lineHeight: 1.1}}>
            {tool.name}
          </div>
          <div style={{marginTop: 10, fontSize: 42, fontWeight: 700, color: theme.accent}}>{tool.domain}</div>
        </div>
      ))}
      <div
        style={{
          ...rise(10), marginTop: 12, fontSize: 72, fontWeight: 900, lineHeight: 1.14,
          textShadow: '0 6px 24px rgba(0,0,0,0.6)',
        }}
      >
        {shot.text}
      </div>
    </div>
  );
};

const domainOf = (shot: Shot, layer: number, tools: Tool[]) => {
  const match = /^rec_(\d+)\//.exec(shot.layers[layer]?.src ?? '');
  return tools[match ? Number(match[1]) : 0]?.domain ?? '';
};

const ShotView: React.FC<{shot: Shot; theme: Theme; tools: Tool[]; hook: CaptionWord[]; points: number}> = ({
  shot, theme, tools, hook, points,
}) => {
  const frame = useCurrentFrame();
  if (shot.kind === 'outro') return <Outro shot={shot} tools={tools} theme={theme} />;
  if (shot.kind === 'split') {
    return (
      <>
        {shot.layers.slice(0, 2).map((layer, i) => (
          <BrowserCard
            key={i} {...CARD} layer={layer} theme={theme} domain={domainOf(shot, i, tools)}
            top={SPLIT.top + i * (SPLIT.height + SPLIT.gap)} height={SPLIT.height} centerY={0.36}
            outlined={shot.active_layer === i}
            opacity={shot.active_layer === null || shot.active_layer === i ? 1 : 0.6}
          />
        ))}
        <PointHeader shot={shot} total={points} theme={theme} />
      </>
    );
  }
  if (shot.point_index === null) {
    return (
      <>
        <BrowserCard
          {...CARD} layer={shot.layers[0]} theme={theme} domain={domainOf(shot, 0, tools)}
          top={HOOK_CARD_TOP} height={CARD_BOTTOM - HOOK_CARD_TOP} zoom
        />
        <HookText shot={shot} words={hook} theme={theme} />
      </>
    );
  }
  // After the opening line the window grows to make room for the demo.
  const top =
    shot.point_index === 0
      ? interpolate(frame, [0, 14], [HOOK_CARD_TOP, POINT_CARD_TOP], {
          extrapolateRight: 'clamp',
          easing: Easing.out(Easing.cubic),
        })
      : POINT_CARD_TOP;
  return (
    <>
      <BrowserCard
        {...CARD} layer={shot.layers[0]} theme={theme} domain={domainOf(shot, 0, tools)}
        top={top} height={CARD_BOTTOM - top} zoom={shot.zoom}
      />
      <PointHeader shot={shot} total={points} theme={theme} />
    </>
  );
};

export const VideoTemplate: React.FC<{props: VideoProps; theme: Theme}> = ({props, theme}) => {
  const {fps, durationInFrames} = useVideoConfig();
  const points = props.shots.filter((s) => s.point_index !== null).length;
  // The opening and closing lines are already written large on screen.
  const lastSegment = Math.max(0, ...props.captions.map((c) => c.segment));
  const spoken = props.captions.filter((c) => c.segment > 0 && c.segment < lastSegment);
  const fadeFrom = durationInFrames - MUSIC_FADE_S * fps;
  return (
    <AbsoluteFill style={{background: theme.background[0]}}>
      <Backdrop theme={theme} clip={null} />
      {props.shots.map((shot, i) => (
        <Sequence
          key={i}
          from={toFrames(shot.start, fps)}
          durationInFrames={Math.max(1, toFrames(shot.end, fps) - toFrames(shot.start, fps))}
        >
          {shot.backdrop ? <Backdrop theme={theme} clip={shot.backdrop} dim={shot.kind === 'outro' ? 0.4 : 0.62} /> : null}
          <ShotView
            shot={shot} theme={theme} tools={props.tools} points={points}
            hook={props.captions.filter((c) => c.segment === 0)}
          />
        </Sequence>
      ))}
      <Captions words={spoken} theme={theme} safe={props.safeZone} />
      <Audio src={staticFile(props.voice)} />
      {props.music ? (
        <Audio
          src={staticFile(props.music)}
          volume={(f) => props.musicVolume * interpolate(f, [fadeFrom, durationInFrames], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'})}
          loop
        />
      ) : null}
    </AbsoluteFill>
  );
};

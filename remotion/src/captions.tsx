import React from 'react';
import {spring, useCurrentFrame, useVideoConfig} from 'remotion';
import type {CaptionWord, Theme, VideoProps} from './types';

const CAPTION_PX = 66;
const CHAR_EM = 0.66; // width of a heavy letter, on the safe side
const LINGER_S = 0.25; // keep a phrase up over short pauses, so captions do not flicker

const fontSizeFor = (words: string[], boxPx: number, max: number) =>
  Math.min(max, Math.floor(boxPx / (Math.max(1, ...words.map((w) => w.length)) * CHAR_EM)));

export const Captions: React.FC<{words: CaptionWord[]; theme: Theme; safe: VideoProps['safeZone']}> = ({
  words, theme, safe,
}) => {
  const frame = useCurrentFrame();
  const {fps, width} = useVideoConfig();
  const t = frame / fps;
  const started = words.filter((w) => t >= w.start);
  const current = started[started.length - 1];
  if (!current) return null;
  const group = words.filter((w) => w.group === current.group);
  if (t > group[group.length - 1].end + LINGER_S) return null;
  const pop = spring({frame: frame - group[0].start * fps, fps, config: {damping: 15, stiffness: 220}});
  const boxPx = (width * (100 - safe.captionLeftPct - safe.rightPct)) / 100 - 72;
  return (
    <div
      style={{
        // FR-RND-4: never in the bottom 20% or the right 15% of the frame.
        position: 'absolute',
        top: `${safe.captionTopPct}%`,
        left: `${safe.captionLeftPct}%`,
        width: `${100 - safe.captionLeftPct - safe.rightPct}%`,
        display: 'flex',
        justifyContent: 'center',
      }}
    >
      <div
        style={{
          display: 'flex', flexWrap: 'wrap', justifyContent: 'center', columnGap: 18,
          padding: '14px 36px 20px', borderRadius: 26, background: 'rgba(9,10,14,0.93)',
          boxShadow: '0 14px 40px rgba(0,0,0,0.45)',
          fontFamily: theme.font, fontWeight: 900, lineHeight: 1.16,
          fontSize: fontSizeFor(group.map((w) => w.text), boxPx, CAPTION_PX),
          transform: `scale(${0.92 + 0.08 * pop})`,
        }}
      >
        {group.map((w, i) => (
          <span key={i} style={{color: w === current ? theme.accent : theme.text}}>{w.text}</span>
        ))}
      </div>
    </div>
  );
};

/** The opening line, all on screen at once; each word lights up as it is spoken. */
export const SpokenText: React.FC<{text: string; words: CaptionWord[]; theme: Theme; size: number}> = ({
  text, words, theme, size,
}) => {
  const frame = useCurrentFrame();
  const {fps, width} = useVideoConfig();
  const t = frame / fps;
  const tokens = text.split(/\s+/);
  const timed = words.length === tokens.length;
  return (
    <div
      style={{
        display: 'flex', flexWrap: 'wrap', columnGap: size * 0.24,
        fontFamily: theme.font, fontWeight: 900, lineHeight: 1.12, letterSpacing: -1,
        fontSize: fontSizeFor(tokens, width * 0.79, size),
        textShadow: '0 6px 24px rgba(0,0,0,0.6)',
      }}
    >
      {tokens.map((token, i) => {
        const spoken = timed && t >= words[i].start && t < words[i].end + 0.05;
        return <span key={i} style={{color: spoken ? theme.accent : theme.text}}>{token}</span>;
      })}
    </div>
  );
};

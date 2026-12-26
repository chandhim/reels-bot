import React from 'react';
import {AbsoluteFill} from 'remotion';
import {BrandTag} from './brand';
import {Backdrop, BrowserCard} from './footage';
import {THEMES} from './formats';
import type {VideoProps} from './types';

const LEFT = 65;
const WIDTH = 950;
const CARDS = {top: 1010, bottom: 1800, gap: 24};

const headlineSize = (text: string) => (text.length > 34 ? 112 : text.length > 22 ? 132 : 154);

/** One layout for every video. The colour follows the format; the words and the page follow the video. */
export const Thumbnail: React.FC<VideoProps> = ({format, brand, tools, thumbnail}) => {
  const theme = THEMES[format] ?? THEMES.tool_spotlight;
  const covers = thumbnail.covers.slice(0, 3);
  const cardHeight = (CARDS.bottom - CARDS.top - CARDS.gap * (covers.length - 1)) / Math.max(1, covers.length);
  return (
    <AbsoluteFill style={{background: theme.background[0]}}>
      <Backdrop theme={theme} clip={null} />
      <div style={{position: 'absolute', top: 150, left: LEFT, width: WIDTH}}>
        <BrandTag brand={brand} theme={theme} size={44} />
      </div>
      <div
        style={{
          position: 'absolute', top: 250, left: LEFT, width: WIDTH, height: CARDS.top - 290,
          display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: 34, fontFamily: theme.font,
        }}
      >
        <div
          style={{
            color: theme.text, fontSize: headlineSize(thumbnail.headline), fontWeight: 900, lineHeight: 1.04,
            letterSpacing: -2, overflowWrap: 'break-word',
          }}
        >
          {thumbnail.headline}
        </div>
        <div style={{color: theme.accent, fontSize: tools.length > 1 ? 50 : 68, fontWeight: 900, lineHeight: 1.1}}>
          {tools.map((tool) => tool.name).join(format === 'tool_vs_tool' ? ' vs ' : ' · ')}
        </div>
      </div>
      {covers.map((layer, i) => (
        <BrowserCard
          key={layer.src} layer={layer} theme={theme} domain={tools[i]?.domain ?? ''}
          top={CARDS.top + i * (cardHeight + CARDS.gap)} left={40} width={1000} height={cardHeight}
        />
      ))}
    </AbsoluteFill>
  );
};

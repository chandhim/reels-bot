import React from 'react';
import {Composition, Still, type CalculateMetadataFunction} from 'remotion';
import {HiddenFeature, ThreeTools, ToolSpotlight, ToolVsTool} from './formats';
import {Thumbnail} from './thumbnail';
import type {VideoProps} from './types';

const defaults: VideoProps = {
  format: 'tool_spotlight',
  fps: 30,
  width: 1080,
  height: 1920,
  durationInFrames: 900,
  voice: 'voice/voice.wav',
  music: null,
  musicVolume: 0.1,
  shots: [],
  captions: [],
  tools: [],
  brand: '',
  thumbnail: {headline: '', covers: []},
  safeZone: {bottomPct: 20, rightPct: 15, captionTopPct: 65, captionLeftPct: 6},
};

const metadata: CalculateMetadataFunction<VideoProps> = ({props}) => ({
  durationInFrames: props.durationInFrames,
  fps: props.fps,
  width: props.width,
  height: props.height,
});

const COMPOSITIONS = [
  {id: 'ToolSpotlight', component: ToolSpotlight},
  {id: 'HiddenFeature', component: HiddenFeature},
  {id: 'ThreeTools', component: ThreeTools},
  {id: 'ToolVsTool', component: ToolVsTool},
] as const;

export const RemotionRoot: React.FC = () => (
  <>
    {COMPOSITIONS.map(({id, component}) => (
      <Composition
        key={id}
        id={id}
        component={component}
        durationInFrames={defaults.durationInFrames}
        fps={30}
        width={1080}
        height={1920}
        defaultProps={defaults}
        calculateMetadata={metadata}
      />
    ))}
    <Still id="Thumbnail" component={Thumbnail} width={1080} height={1920} defaultProps={defaults} />
  </>
);

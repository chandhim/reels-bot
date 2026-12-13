import React from 'react';
import {VideoTemplate} from './common';
import type {Theme, VideoProps} from './types';

// FR-FMT-1: each format has its own layout accents, colours and fonts.
export const THEMES: Record<string, Theme> = {
  tool_spotlight: {
    name: 'tool_spotlight', accent: '#FFD400', text: '#FFFFFF', panel: 'rgba(10,10,10,0.78)',
    font: '"Segoe UI", "Helvetica Neue", Arial, sans-serif', hookSize: 96, badge: null,
  },
  hidden_feature: {
    name: 'hidden_feature', accent: '#00E5A8', text: '#F4FFF9', panel: 'rgba(0,32,24,0.82)',
    font: 'Verdana, "Segoe UI", sans-serif', hookSize: 88, badge: 'HIDDEN FEATURE',
  },
  three_tools: {
    name: 'three_tools', accent: '#FF5C8A', text: '#FFFFFF', panel: 'rgba(40,0,20,0.8)',
    font: '"Trebuchet MS", "Segoe UI", sans-serif', hookSize: 92, badge: '3 AI TOOLS',
  },
  tool_vs_tool: {
    name: 'tool_vs_tool', accent: '#5CC8FF', text: '#FFFFFF', panel: 'rgba(0,16,40,0.82)',
    font: 'Georgia, "Times New Roman", serif', hookSize: 90, badge: 'VS',
  },
};

export const ToolSpotlight: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.tool_spotlight} />;
export const HiddenFeature: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.hidden_feature} />;
export const ThreeTools: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.three_tools} />;
export const ToolVsTool: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.tool_vs_tool} />;

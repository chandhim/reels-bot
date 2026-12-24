import React from 'react';
import {VideoTemplate} from './common';
import type {Theme, VideoProps} from './types';

// FR-FMT-1: each format has its own layout accents, colours and fonts.
export const THEMES: Record<string, Theme> = {
  tool_spotlight: {
    name: 'tool_spotlight', accent: '#FFD400', onAccent: '#1A1500', text: '#FFFFFF', background: ['#12131A', '#262A3D'],
    font: '"Segoe UI", "Helvetica Neue", Arial, sans-serif', hookSize: 98, badge: null,
  },
  hidden_feature: {
    name: 'hidden_feature', accent: '#00E5A8', onAccent: '#00261C', text: '#F4FFF9', background: ['#06201A', '#0F3F34'],
    font: 'Verdana, "Segoe UI", sans-serif', hookSize: 80, badge: 'HIDDEN FEATURE',
  },
  three_tools: {
    name: 'three_tools', accent: '#FF6B96', onAccent: '#2B0010', text: '#FFFFFF', background: ['#23091A', '#4A1535'],
    font: '"Trebuchet MS", "Segoe UI", sans-serif', hookSize: 90, badge: '3 AI TOOLS',
  },
  tool_vs_tool: {
    name: 'tool_vs_tool', accent: '#5CC8FF', onAccent: '#001A2B', text: '#FFFFFF', background: ['#081628', '#15345A'],
    font: '"Arial Black", "Segoe UI", sans-serif', hookSize: 78, badge: 'HEAD TO HEAD',
  },
};

export const ToolSpotlight: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.tool_spotlight} />;
export const HiddenFeature: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.hidden_feature} />;
export const ThreeTools: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.three_tools} />;
export const ToolVsTool: React.FC<VideoProps> = (p) => <VideoTemplate props={p} theme={THEMES.tool_vs_tool} />;

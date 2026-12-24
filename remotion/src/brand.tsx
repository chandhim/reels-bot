import React from 'react';
import type {Theme} from './types';

/** The channel's mark: the same shape and place in every video and thumbnail, in the format's own colour. */
export const BrandTag: React.FC<{brand: string; theme: Theme; size?: number}> = ({brand, theme, size = 32}) => {
  if (!brand && !theme.badge) return null;
  return (
    <div style={{display: 'flex', alignItems: 'center', gap: size * 0.5, fontFamily: theme.font, fontSize: size, fontWeight: 900}}>
      {brand ? (
        <span style={{display: 'flex', alignItems: 'center', gap: size * 0.4, color: theme.text}}>
          <span style={{width: size * 0.38, height: size * 1.1, borderRadius: size * 0.12, background: theme.accent}} />
          {brand}
        </span>
      ) : null}
      {theme.badge ? (
        <span
          style={{
            padding: `${size * 0.18}px ${size * 0.6}px`, borderRadius: 99, background: theme.accent,
            color: theme.onAccent, fontSize: size * 0.82, letterSpacing: 1,
          }}
        >
          {theme.badge}
        </span>
      ) : null}
    </div>
  );
};

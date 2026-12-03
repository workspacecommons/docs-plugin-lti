import type { CSSProperties, ElementType } from 'react';
import styled, { type RuleSet } from 'styled-components';

/**
 * The Docs La Suite CSS variables this plugin's pages use for their layout.
 * Each Docs spacing shorthand (`sm`, `xs`, `base`, ...) resolves to the
 * matching token variable so the pages keep the look of the Docs host.
 */
const SPACINGS: Record<string, string> = {
  '0': 'var(--c--globals--spacings--0)',
  '4xs': 'var(--c--globals--spacings--4xs)',
  '3xs': 'var(--c--globals--spacings--3xs)',
  '2xs': 'var(--c--globals--spacings--2xs)',
  xxs: 'var(--c--globals--spacings--xxs)',
  xs: 'var(--c--globals--spacings--xs)',
  sm: 'var(--c--globals--spacings--sm)',
  base: 'var(--c--globals--spacings--base)',
  md: 'var(--c--globals--spacings--md)',
  lg: 'var(--c--globals--spacings--lg)',
  xl: 'var(--c--globals--spacings--xl)',
  xxl: 'var(--c--globals--spacings--xxl)',
  none: 'var(--c--globals--spacings--none)',
  // Longer aliases Docs maps onto the named tokens.
  small: 'var(--c--globals--spacings--s)',
  big: 'var(--c--globals--spacings--b)',
  large: 'var(--c--globals--spacings--l)',
};

/** Resolve a Docs spacing shorthand to its token, passing CSS through. */
const spacing = (value?: string) =>
  value === undefined ? undefined : (SPACINGS[value] ?? value);

type SpacingSide = Partial<{
  all: string;
  horizontal: string;
  vertical: string;
  top: string;
  bottom: string;
  left: string;
  right: string;
}>;

export type Spacing = string | SpacingSide;

/** The value of one side of a Docs spacing shorthand. */
const sideOf = (
  value: SpacingSide,
  side: 'top' | 'bottom' | 'left' | 'right',
) =>
  side === 'top'
    ? (value.top ?? value.vertical ?? value.all)
    : side === 'bottom'
      ? (value.bottom ?? value.vertical ?? value.all)
      : side === 'left'
        ? (value.left ?? value.horizontal ?? value.all)
        : (value.right ?? value.horizontal ?? value.all);

/** CSS declarations for a Docs spacing shorthand on ``margin`` or ``padding``. */
const spacingRules = (property: 'margin' | 'padding', value?: Spacing) => {
  if (value === undefined) {
    return undefined;
  }
  if (typeof value === 'string') {
    const resolved = spacing(value);
    return resolved === undefined ? undefined : `${property}: ${resolved};`;
  }
  return (['top', 'right', 'bottom', 'left'] as const)
    .map((side) => {
      const resolved = spacing(sideOf(value, side));
      return resolved === undefined
        ? undefined
        : `${property}-${side}: ${resolved};`;
    })
    .filter((rule): rule is string => rule !== undefined)
    .join(' ');
};

const FONT_SIZES: Record<string, string> = {
  h4: '1.375rem',
  m: '1rem',
  s: '0.75rem',
  xs: '0.75rem',
};

export interface LayoutProps {
  as?: ElementType;
  $align?: CSSProperties['alignItems'];
  $background?: CSSProperties['background'];
  $border?: CSSProperties['border'];
  $css?: string | RuleSet<object>;
  $direction?: CSSProperties['flexDirection'];
  $gap?: string;
  $justify?: CSSProperties['justifyContent'];
  $margin?: Spacing;
  $maxWidth?: CSSProperties['maxWidth'];
  $minHeight?: CSSProperties['minHeight'];
  $padding?: Spacing;
  $radius?: CSSProperties['borderRadius'];
  $width?: CSSProperties['width'];
}

/** The Docs ``Box`` replacement: a flex container for the plugin's pages. */
export const Layout = styled('div')<LayoutProps>`
  display: flex;
  flex-direction: ${({ $direction }) => $direction || 'column'};
  ${({ $align }) => $align && `align-items: ${$align};`}
  ${({ $justify }) => $justify && `justify-content: ${$justify};`}
  ${({ $gap }) => $gap && `gap: ${spacing($gap)};`}
  ${({ $width }) => $width && `width: ${$width};`}
  ${({ $maxWidth }) => $maxWidth && `max-width: ${$maxWidth};`}
  ${({ $minHeight }) => $minHeight && `min-height: ${$minHeight};`}
  ${({ $margin }) => spacingRules('margin', $margin)}
  ${({ $padding }) => spacingRules('padding', $padding)}
  ${({ $radius }) => $radius && `border-radius: ${$radius};`}
  ${({ $border }) => $border && `border: ${$border};`}
  ${({ $background }) => $background && `background: ${$background};`}
  ${({ $css }) => $css && (typeof $css === 'string' ? `${$css};` : $css)}
`;

export interface TextStylingProps {
  $margin?: Spacing;
}

/** A ``Text`` base handing the ``margin="none"`` the pages use. */
const TextBase = styled('span')<TextStylingProps>`
  ${({ $margin }) => spacingRules('margin', $margin)}
`;

/** The page heading: Docs' ``Text`` ``$size="h4"`` ``$weight="700"``. */
export const PageTitle = styled(TextBase).attrs({ as: 'h1' })`
  font-size: ${FONT_SIZES.h4};
  font-weight: 700;
  line-height: normal;
`;

/** A body paragraph in the secondary color. */
export const Body = styled(TextBase).attrs({ as: 'p' })`
  font-size: ${FONT_SIZES.s};
  color: var(--c--contextuals--content--semantic--neutral--secondary);
`;

/** A medium emphasized line, e.g. the chosen document's title. */
export const Emphasized = styled(TextBase).attrs({ as: 'p' })`
  font-size: ${FONT_SIZES.m};
  font-weight: 600;
`;

/** Small dotted/secondary text, e.g. the last-update date. */
export const SmallText = styled(TextBase)`
  font-size: ${FONT_SIZES.xs};
  color: var(--c--contextuals--content--semantic--neutral--secondary);
`;

/** An error paragraph in the error color. */
export const ErrorText = styled(TextBase).attrs({ as: 'p' })`
  font-size: ${FONT_SIZES.s};
  color: var(--c--contextuals--content--semantic--error--primary);
`;

import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { LtiWaiting } from '../LtiWaiting';

describe('<LtiWaiting />', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders the waiting message for the learner', () => {
    render(<LtiWaiting />, { wrapper: AppWrapper });

    expect(screen.getByText('Waiting for your instructor')).toBeInTheDocument();
    expect(
      screen.getByText(
        'This activity is waiting for your instructor to open it for the first time.',
      ),
    ).toBeInTheDocument();
  });
});

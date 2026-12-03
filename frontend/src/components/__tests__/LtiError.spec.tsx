import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { LtiError } from '../LtiError';

/**
 * Point the page at ``/apps/lti/error/?reason=<reason>`` the way the backend
 * does for a refusal.
 */
const loadWithReason = (reason?: string) => {
  const search = reason === undefined ? '' : `?reason=${reason}`;
  window.history.replaceState(null, '', `/apps/lti/error/${search}`);
};

describe('<LtiError />', () => {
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
    window.history.replaceState(null, '', '/');
  });

  it('shows the message of the allow-listed reason', () => {
    const expectedMessages: Record<string, string> = {
      expired: 'Open the activity again from your course.',
      platform: 'Contact your administrator.',
      invalid: 'This link is invalid.',
      'not-configured':
        'This activity has not been configured yet. Contact your instructor.',
      'activation-refused':
        'You cannot activate this activity with your current rights.',
      'activation-invalid':
        'This activation link is no longer valid. Open the activity again from your course.',
    };

    for (const [reason, message] of Object.entries(expectedMessages)) {
      loadWithReason(reason);
      const { unmount } = render(<LtiError />, { wrapper: AppWrapper });
      expect(
        screen.getByRole('heading', { name: 'This activity cannot be opened' }),
      ).toBeInTheDocument();
      expect(screen.getByText(message)).toBeInTheDocument();
      unmount();
    }
  });

  it('falls back to the generic default for an unknown reason', () => {
    loadWithReason('some-internal-code');
    render(<LtiError />, { wrapper: AppWrapper });

    expect(
      screen.getByText('This activity cannot be opened.'),
    ).toBeInTheDocument();
    // The raw reason code is never shown to the user.
    expect(screen.queryByText('some-internal-code')).not.toBeInTheDocument();
  });

  it('falls back to the generic default for a hostile reason value', () => {
    loadWithReason('<script>alert("xss")</script>');
    render(<LtiError />, { wrapper: AppWrapper });

    expect(
      screen.getByText('This activity cannot be opened.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('<script>alert("xss")</script>'),
    ).not.toBeInTheDocument();
  });

  it('falls back to the generic default when no reason is present', () => {
    loadWithReason();
    render(<LtiError />, { wrapper: AppWrapper });

    expect(
      screen.getByText('This activity cannot be opened.'),
    ).toBeInTheDocument();
  });
});

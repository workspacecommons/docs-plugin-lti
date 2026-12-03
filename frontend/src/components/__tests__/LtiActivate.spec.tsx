import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockPerformActivate = vi.fn();
vi.mock('../../api', () => ({
  performActivate: (...args: unknown[]) => mockPerformActivate(...args),
  DEEP_LINK_MODES: ['collaborative', 'handout'],
}));

// Importing after the mock is declared.
import { LtiActivate } from '../LtiActivate';

/**
 * The ``activate`` page fragment (``#token=&document_title=&mode=``) that the
 * backend 303s to, decoded the way the browser hands it to the page.
 */
type Fragment = { token?: string; documentTitle?: string; mode?: string };

const encodeFragment = ({ token, documentTitle, mode }: Fragment) => {
  const parts = [
    token && `token=${encodeURIComponent(token)}`,
    documentTitle && `document_title=${encodeURIComponent(documentTitle)}`,
    mode && `mode=${mode}`,
  ].filter(Boolean);
  return parts.length ? `#${parts.join('&')}` : '';
};

describe('<LtiActivate />', () => {
  const originalLocation = window.location;
  // Capture navigation the way real ``window.location`` would perform it:
  // ``href`` for the success redirect, ``replace`` for the error-page one.
  const location = {
    hash: '',
    href: '',
    replace: vi.fn(),
  };

  /** Point the page at the given launch fragment. */
  const setFragment = (fragment: Fragment) => {
    location.hash = encodeFragment(fragment);
  };

  beforeEach(() => {
    vi.clearAllMocks();
    location.hash = '';
    location.href = '';
    location.replace.mockClear();
    // jsdom's Location object is not redefinable, so swap in a navigable mock.
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: location,
    });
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
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: originalLocation,
    });
  });

  it('shows the document title carried in the fragment', () => {
    setFragment({
      token: 'single-use-token',
      documentTitle: 'My activity',
      mode: 'handout',
    });

    render(<LtiActivate />, { wrapper: AppWrapper });

    expect(
      screen.getByRole('heading', { name: 'Activate the Docs activity' }),
    ).toBeInTheDocument();
    expect(screen.getByText('My activity')).toBeInTheDocument();
  });

  it('shows a placeholder title when the fragment carries none', () => {
    setFragment({ token: 'token', mode: 'collaborative' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    expect(screen.getByText('Untitled document')).toBeInTheDocument();
  });

  it('preselects the access mode given in the fragment', () => {
    setFragment({ token: 'token', mode: 'handout' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    expect(
      screen.getByRole('combobox', { name: 'Access mode' }),
    ).toHaveTextContent('Handout');
  });

  it.each(['', 'individual'])(
    'falls back to the collaborative mode when the fragment carries %j',
    async (mode) => {
      const user = userEvent.setup();
      mockPerformActivate.mockResolvedValue({
        redirect: 'https://docs.example/',
      });
      setFragment({ token: 'token', mode });

      render(<LtiActivate />, { wrapper: AppWrapper });

      expect(
        screen.getByRole('combobox', { name: 'Access mode' }),
      ).toHaveTextContent('Collaborative');
      await user.click(screen.getByRole('button', { name: 'Activate' }));
      await waitFor(() =>
        expect(mockPerformActivate).toHaveBeenCalledWith({
          token: 'token',
          mode: 'collaborative',
        }),
      );
    },
  );

  it('renders a hostile document title as literal text, never as HTML', () => {
    setFragment({
      token: 'token',
      documentTitle: '<img src=x onerror=alert(1)>',
    });

    render(<LtiActivate />, { wrapper: AppWrapper });

    expect(
      screen.getByText('<img src=x onerror=alert(1)>'),
    ).toBeInTheDocument();
  });

  it('posts the token and mode and opens the redirect url on success', async () => {
    const user = userEvent.setup();
    mockPerformActivate.mockResolvedValue({
      redirect: 'https://docs.example/doc/1',
    });
    setFragment({ token: 'single-use-token', mode: 'collaborative' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('button', { name: 'Activate' }));

    await waitFor(() => {
      expect(mockPerformActivate).toHaveBeenCalledWith({
        token: 'single-use-token',
        mode: 'collaborative',
      });
    });
    expect(location.href).toBe('https://docs.example/doc/1');
    expect(location.replace).not.toHaveBeenCalled();
  });

  it('posts the mode chosen in the select', async () => {
    const user = userEvent.setup();
    mockPerformActivate.mockResolvedValue({
      redirect: 'https://docs.example/',
    });
    setFragment({ token: 'token', mode: 'collaborative' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('combobox', { name: 'Access mode' }));
    await user.click(screen.getByRole('option', { name: 'Handout' }));
    await user.click(screen.getByRole('button', { name: 'Activate' }));

    await waitFor(() => {
      expect(mockPerformActivate).toHaveBeenCalledWith({
        token: 'token',
        mode: 'handout',
      });
    });
  });

  it('redirects to the error page when activation fails', async () => {
    const user = userEvent.setup();
    mockPerformActivate.mockRejectedValue(new Error('activation-invalid'));
    setFragment({ token: 'token', mode: 'collaborative' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('button', { name: 'Activate' }));

    await waitFor(() => {
      expect(location.replace).toHaveBeenCalledWith(
        '/apps/lti/error/?reason=activation-invalid',
      );
    });
    expect(location.href).toBe('');
  });

  it('redirects to the error page when the fragment carries no token, and posts nothing', async () => {
    const user = userEvent.setup();
    setFragment({ documentTitle: 'My activity', mode: 'collaborative' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    expect(location.replace).toHaveBeenCalledWith(
      '/apps/lti/error/?reason=activation-invalid',
    );
    await user.click(screen.getByRole('button', { name: 'Activate' }));
    expect(mockPerformActivate).not.toHaveBeenCalled();
  });

  it('offers no way to empty the access mode', () => {
    setFragment({ token: 'token', mode: 'handout' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    expect(
      screen.queryByRole('button', { name: /clear/i }),
    ).not.toBeInTheDocument();
  });

  it('disables the activate button while the request is in flight', async () => {
    const user = userEvent.setup();
    let resolve!: (value: { redirect: string }) => void;
    mockPerformActivate.mockReturnValue(
      new Promise((r) => {
        resolve = r;
      }),
    );
    setFragment({ token: 'token', mode: 'collaborative' });

    render(<LtiActivate />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('button', { name: 'Activate' }));

    expect(screen.getByRole('button', { name: 'Activating…' })).toBeDisabled();

    resolve({ redirect: 'https://docs.example/' });
  });
});

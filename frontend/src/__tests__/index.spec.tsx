import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render } from '@testing-library/react';
import { createElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import plugin from '../index';
import { useLaunchLanguage } from '../launchLanguage';

vi.mock('next/head', () => ({
  default: ({ children }: { children: React.ReactNode }) => children,
}));

vi.mock('../launchLanguage', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../launchLanguage')>()),
  useLaunchLanguage: vi.fn(),
}));

/**
 * Point the page at an LTI route so component and Head rendering behave like
 * the served app before each test.
 */
const pointAt = (path: string) => {
  window.history.replaceState(null, '', path);
};

describe('LTI plugin pages registration', () => {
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
    pointAt('/apps/lti/deep-link/');
    vi.mocked(useLaunchLanguage).mockClear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    pointAt('/');
  });

  it('registers deep-link, activate, waiting and error', () => {
    expect(Object.keys(plugin.pages).sort()).toEqual([
      'activate',
      'deep-link',
      'error',
      'waiting',
    ]);
  });

  it.each([
    ['activate', '/apps/lti/activate/#token=tok', 'Activate the Docs activity'],
    ['deep-link', '/apps/lti/deep-link/', 'Add a Docs activity'],
    [
      'error',
      '/apps/lti/error/?reason=invalid',
      'This activity cannot be opened',
    ],
    ['waiting', '/apps/lti/waiting/', 'Waiting for your instructor'],
  ] as const)(
    'titles the %s page, and words it in the language of the launch',
    (page, path, title) => {
      pointAt(path);

      render(createElement(plugin.pages[page]), { wrapper: AppWrapper });

      expect(document.title).toBe(`${title} - Docs`);
      expect(
        document.head
          .querySelector('meta[property="og:title"]')
          ?.getAttribute('content'),
      ).toBe(`${title} - Docs`);
      // The page of the instructor already runs in the session language.
      expect(useLaunchLanguage).toHaveBeenCalledTimes(
        page === 'deep-link' ? 0 : 1,
      );
    },
  );
});

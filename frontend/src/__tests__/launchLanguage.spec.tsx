import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  launchLanguageParam,
  readLaunchLanguage,
  useLaunchLanguage,
} from '../launchLanguage';

const changeLanguage = vi.fn();
let currentLanguage = 'en';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    i18n: { language: currentLanguage, changeLanguage },
  }),
}));

describe('the language of the launch', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/');
    changeLanguage.mockReset();
    currentLanguage = 'en';
  });

  it('is read from the query string', () => {
    window.history.replaceState(null, '', '/apps/lti/error/?reason=x&lang=de');
    expect(readLaunchLanguage()).toBe('de');
  });

  it('is read from the fragment', () => {
    window.history.replaceState(
      null,
      '',
      '/apps/lti/activate/#token=a&lang=fr-fr',
    );
    expect(readLaunchLanguage()).toBe('fr-fr');
  });

  it('is absent, or refused, when it is not a language tag', () => {
    expect(readLaunchLanguage()).toBeNull();
    window.history.replaceState(null, '', '/?lang=%3Cscript%3E');
    expect(readLaunchLanguage()).toBeNull();
  });

  it('is carried to the next page as a parameter', () => {
    expect(launchLanguageParam()).toBe('');
    window.history.replaceState(null, '', '/#lang=de');
    expect(launchLanguageParam()).toBe('&lang=de');
  });

  it.each([
    ['en', 'de', true],
    [undefined, 'de', true],
    ['de-DE', 'de', false],
    ['DE', 'de', false],
    ['de', 'de-CH', false],
    ['de', 'DE', false],
    ['fr', 'DE', true],
  ])(
    'with the page in %s and the launch in %s, changes the language: %s',
    (page, launch, changes) => {
      currentLanguage = page as string;
      window.history.replaceState(null, '', `/?lang=${launch}`);

      renderHook(() => useLaunchLanguage());

      expect(changeLanguage).toHaveBeenCalledTimes(changes ? 1 : 0);
    },
  );
});

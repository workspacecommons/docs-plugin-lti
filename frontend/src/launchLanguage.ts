import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';

/** A language tag such as ``de`` or ``de-de``, nothing else. */
const LANGUAGE_PATTERN = /^[a-z]{2,3}(-[a-z0-9]{2,8})?$/i;

/**
 * The language the LMS launched in, carried by the backend in the query
 * string or the fragment (``lang``) of the pages that run outside an embedded
 * session, which has no language to hand them.
 */
export const readLaunchLanguage = (): string | null => {
  const fromQuery = new URLSearchParams(window.location.search).get('lang');
  const fromFragment = new URLSearchParams(
    window.location.hash.replace(/^#/, ''),
  ).get('lang');
  const language = fromQuery ?? fromFragment;
  return language && LANGUAGE_PATTERN.test(language) ? language : null;
};

/**
 * Word the page in the language of the launch, when it carries one.
 *
 * Only the display language of this page changes: the profile of the user is
 * never written.
 */
export const useLaunchLanguage = () => {
  const { i18n } = useTranslation();

  useEffect(() => {
    const language = readLaunchLanguage();
    if (
      language &&
      !i18n.language
        ?.toLowerCase()
        .startsWith(language.slice(0, 2).toLowerCase())
    ) {
      void i18n.changeLanguage(language);
    }
  }, [i18n]);
};

/** ``suffix`` to append to a page URL so the next page keeps the language. */
export const launchLanguageParam = (): string => {
  const language = readLaunchLanguage();
  return language ? `&lang=${encodeURIComponent(language)}` : '';
};

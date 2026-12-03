import Head from 'next/head';
import { useTranslation } from 'react-i18next';

import { LtiError } from './components';
import { useLaunchLanguage } from './launchLanguage';

/**
 * LTI error page, at ``/apps/lti/error/``.
 *
 * The backend redirects every launch refusal here (with a user-facing
 * ``reason`` in the query string) and the ``activate`` page sends failures
 * here too. The screen explains the refusal without ever showing the
 * internal reason code.
 */
export const ErrorPage = () => {
  useLaunchLanguage();
  const { t } = useTranslation();

  return (
    <>
      <Head>
        <title>{`${t('This activity cannot be opened')} - ${t('Docs')}`}</title>
        <meta
          property="og:title"
          content={`${t('This activity cannot be opened')} - ${t('Docs')}`}
          key="title"
        />
      </Head>
      <LtiError />
    </>
  );
};

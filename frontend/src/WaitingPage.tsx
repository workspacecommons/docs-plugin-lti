import Head from 'next/head';
import { useTranslation } from 'react-i18next';

import { LtiWaiting } from './components';
import { useLaunchLanguage } from './launchLanguage';

/**
 * LTI waiting page, at ``/apps/lti/waiting/``.
 *
 * The backend redirects a learner here (303) when the activity's document is
 * still waiting for an instructor to open (and activate) it for the first
 * time. The screen carries the single waiting message of ``LtiWaiting``.
 */
export const WaitingPage = () => {
  useLaunchLanguage();
  const { t } = useTranslation();

  return (
    <>
      <Head>
        <title>{`${t('Waiting for your instructor')} - ${t('Docs')}`}</title>
        <meta
          property="og:title"
          content={`${t('Waiting for your instructor')} - ${t('Docs')}`}
          key="title"
        />
      </Head>
      <LtiWaiting />
    </>
  );
};

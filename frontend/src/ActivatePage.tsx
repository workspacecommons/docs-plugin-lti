import Head from 'next/head';
import { useTranslation } from 'react-i18next';

import { LtiActivate } from './components';
import { useLaunchLanguage } from './launchLanguage';

/**
 * LTI activation page, at ``/apps/lti/activate/``.
 *
 * The backend 303s a learner here when they open an activity by pasted URL
 * while its ``LtiLink`` row is still pending activation, carrying the
 * single-use token, document title and pre-selected mode in the URL fragment.
 * The screen lets the learner choose the access mode and activate the
 * activity (see ``LtiActivate``).
 */
export const ActivatePage = () => {
  useLaunchLanguage();
  const { t } = useTranslation();

  return (
    <>
      <Head>
        <title>{`${t('Activate the Docs activity')} - ${t('Docs')}`}</title>
        <meta
          property="og:title"
          content={`${t('Activate the Docs activity')} - ${t('Docs')}`}
          key="title"
        />
      </Head>
      <LtiActivate />
    </>
  );
};

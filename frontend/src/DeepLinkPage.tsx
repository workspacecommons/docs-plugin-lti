import Head from 'next/head';
import { useTranslation } from 'react-i18next';

import { LtiDeepLink } from './components';

/**
 * LTI Deep Linking page, at ``/apps/lti/deep-link/``.
 *
 * The LTI launch sends the instructor here when it carried a deep-linking
 * request (the backend stored the deep-link settings server-side). The
 * screen picks or creates the document of the activity; on submit the
 * backend returns a signed response JWT that the screen auto-posts to the LMS
 * return URL.
 */
export const DeepLinkPage = () => {
  const { t } = useTranslation();

  return (
    <>
      <Head>
        <title>{`${t('Add a Docs activity')} - ${t('Docs')}`}</title>
        <meta
          property="og:title"
          content={`${t('Add a Docs activity')} - ${t('Docs')}`}
          key="title"
        />
      </Head>
      <LtiDeepLink />
    </>
  );
};

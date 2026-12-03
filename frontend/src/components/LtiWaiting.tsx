/**
 * LTI "waiting for your instructor" screen.
 *
 * Rendered at ``/apps/lti/waiting/`` when a learner launches an activity
 * whose target document has not been opened (and so activated) by an
 * instructor yet. The screen is a single static message.
 */
import { useTranslation } from 'react-i18next';

import { Body, Layout, PageTitle } from './styled';

export const LtiWaiting = () => {
  const { t } = useTranslation();

  const containerProps = {
    $maxWidth: '640px',
    $width: '100%',
    $margin: 'auto',
    $padding: { horizontal: 'large', vertical: 'base' },
    $gap: 'sm',
    className: '--docs--lti-waiting',
  } as const;

  return (
    <Layout {...containerProps}>
      <PageTitle $margin="none">{t('Waiting for your instructor')}</PageTitle>
      <Body $margin="none">
        {t(
          'This activity is waiting for your instructor to open it for the first time.',
        )}
      </Body>
    </Layout>
  );
};

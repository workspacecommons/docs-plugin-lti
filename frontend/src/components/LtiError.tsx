/**
 * LTI error screen.
 *
 * Rendered at ``/apps/lti/error/`` when the backend refuses a launch (or the
 * ``activate`` page cannot complete the activation). The backend redirects
 * here with the user-facing ``reason`` in the query string; the screen shows
 * the message for that reason against a fixed allow-list and falls back to a
 * generic message for an absent or unknown value. The raw reason code is
 * never shown to the user.
 */
import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { Body, Layout, PageTitle } from './styled';

/** The user-facing ``reason`` kinds the error screen explains. */
export const ERROR_REASONS = [
  'expired',
  'platform',
  'invalid',
  'not-configured',
  'activation-refused',
  'activation-invalid',
] as const;
export type ErrorReason = (typeof ERROR_REASONS)[number];

/** Message shown for each allow-listed ``reason``. */
const REASON_MESSAGES: Record<ErrorReason, string> = {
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

export const LtiError = () => {
  const { t } = useTranslation();

  const message = useMemo(() => {
    const reason = new URLSearchParams(window.location.search).get('reason');
    if ((ERROR_REASONS as readonly string[]).includes(reason ?? '')) {
      return t(REASON_MESSAGES[reason as ErrorReason]);
    }
    return t('This activity cannot be opened.');
  }, [t]);

  const containerProps = {
    $maxWidth: '640px',
    $width: '100%',
    $margin: 'auto',
    $padding: { horizontal: 'large', vertical: 'base' },
    $gap: 'sm',
    className: '--docs--lti-error',
  } as const;

  return (
    <Layout {...containerProps}>
      <PageTitle $margin="none">
        {t('This activity cannot be opened')}
      </PageTitle>
      <Body $margin="none">{message}</Body>
    </Layout>
  );
};

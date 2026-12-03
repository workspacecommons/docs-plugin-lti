/**
 * LTI activation screen.
 *
 * Rendered at ``/apps/lti/activate/`` when a learner opens an activity by
 * pasted URL while its ``LtiLink`` row is still pending activation. The
 * backend 303s here with the single-use ``token``, the (arbitrary) document
 * title and the pre-selected ``mode`` in the URL fragment, out of server
 * and proxy logs. The screen shows the document title (user-controlled text,
 * rendered as literal plain JSX, never HTML), lets the learner choose the
 * access mode and POSTs ``{token, mode}`` to ``POST /api/v1.0/lti/activate/``.
 *
 * On success the backend answers ``{"redirect": <url>}`` — the URL the launch
 * finishes on — which the screen opens. Any failure (unknown/expired/used
 * token, invalid mode, rights that no longer hold) answers ``400`` with the
 * ``activation-invalid`` reason, which the screen turns into a redirect to
 * the error page so the learner is told to open the activity again.
 */
import { Button, Select } from '@gouvfr-lasuite/ui-components';
import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { DEEP_LINK_MODES, DeepLinkMode, performActivate } from '../api';
import { launchLanguageParam } from '../launchLanguage';

import { Body, Emphasized, Layout, PageTitle } from './styled';

const ERROR_PAGE_PATH = '/apps/lti/error/';

/**
 * The activity the learner pasted the URL of, read from the launch fragment.
 */
interface ActivationParams {
  token: string;
  documentTitle: string;
  mode: string;
}

/**
 * Parse the ``activate`` URL fragment (``#token=&document_title=&mode=``).
 *
 * The values are percent-encoded by the backend (the title, in particular, is
 * arbitrary text), so each is decoded; splitting on ``&``/``=`` is safe
 * because the encoder escapes any ``&`` or ``=`` inside a value.
 */
const readActivationParams = (hash: string): ActivationParams => {
  const fragment = new URLSearchParams(hash.replace(/^#/, ''));
  return {
    token: fragment.get('token') ?? '',
    documentTitle: fragment.get('document_title') ?? '',
    mode: fragment.get('mode') ?? '',
  };
};

export const LtiActivate = () => {
  const { t } = useTranslation();
  const params = useMemo(() => readActivationParams(window.location.hash), []);
  const [mode, setMode] = useState<DeepLinkMode>(
    DEEP_LINK_MODES.includes(params.mode as DeepLinkMode)
      ? (params.mode as DeepLinkMode)
      : 'collaborative',
  );
  const [isSubmitting, setIsSubmitting] = useState(false);

  const modeOptions = useMemo(
    () =>
      DEEP_LINK_MODES.map((value) => ({
        value,
        label: value === 'collaborative' ? t('Collaborative') : t('Handout'),
        render: () => (
          <span>
            {value === 'collaborative' ? t('Collaborative') : t('Handout')}
          </span>
        ),
      })),
    [t],
  );

  // Without a token there is nothing to activate: send the learner to the
  // error page, mirroring how the backend refuses an unusable activation.
  useEffect(() => {
    if (!params.token) {
      window.location.replace(
        `${ERROR_PAGE_PATH}?reason=activation-invalid${launchLanguageParam()}`,
      );
    }
  }, [params.token]);

  const handleSubmit = async () => {
    if (!params.token || isSubmitting) {
      return;
    }
    setIsSubmitting(true);
    try {
      const { redirect } = await performActivate({ token: params.token, mode });
      window.location.href = redirect;
    } catch {
      window.location.replace(
        `${ERROR_PAGE_PATH}?reason=activation-invalid${launchLanguageParam()}`,
      );
    }
  };

  const containerProps = {
    $maxWidth: '640px',
    $width: '100%',
    $margin: 'auto',
    $padding: { horizontal: 'large', vertical: 'base' },
    $gap: 'sm',
    className: '--docs--lti-activate',
  } as const;

  return (
    <Layout {...containerProps}>
      <PageTitle $margin="none">{t('Activate the Docs activity')}</PageTitle>
      <Body $margin="none">
        {t(
          'This activity has not been opened yet. Choose how learners access it from your learning platform, then activate it.',
        )}
      </Body>

      <Emphasized $margin="none">
        {params.documentTitle || t('Untitled document')}
      </Emphasized>

      <Select
        label={t('Access mode')}
        clearable={false}
        value={mode}
        options={modeOptions}
        onChange={(event) => setMode(event.target.value as DeepLinkMode)}
      />

      <Layout $direction="row" $gap="small" $padding={{ top: 'xs' }}>
        <Button onClick={handleSubmit} disabled={isSubmitting} fullWidth>
          {isSubmitting ? t('Activating…') : t('Activate')}
        </Button>
      </Layout>
    </Layout>
  );
};

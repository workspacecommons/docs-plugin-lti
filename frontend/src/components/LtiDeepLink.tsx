/**
 * LTI Deep Linking screen.
 *
 * Rendered at ``/apps/lti/deep-link/`` after a deep-linking launch (the backend
 * stored the deep-link settings server-side and sent the instructor here,
 *. It lets the instructor:
 *
 * - choose a title,
 * - pick the activity mode (``collaborative`` / ``handout``),
 * - create a new document, or pick or duplicate an existing root document,
 *   chosen on a page of its own (``LtiDocumentPicker``) so that the form
 *   fits the small frame of the platform,
 *
 * then submits the chosen action to the backend, which returns a signed
 * ``LtiDeepLinkingResponse`` JWT plus the LMS return URL. The screen
 * auto-posts the JWT back to the LMS (as the ``JWT`` form field) to complete
 * the IMS LTI Deep Linking flow.
 *
 * "Use existing" / "duplicate existing" are only available to matched users:
 * the backend list of pickable documents is empty for an LTI ghost, so those
 * actions are not offered until at least one document is available.
 */
import { Doc } from '@docs/plugin-sdk';
import {
  Button,
  Icon,
  IconSize,
  Input,
  Select,
} from '@gouvfr-lasuite/ui-components';
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { css } from 'styled-components';

import { DEEP_LINK_MODES, DeepLinkAction, DeepLinkMode } from '../api';
import { useDeepLinkAction } from '../hooks/useDeepLinkAction';
import { useDeepLinkDocuments } from '../hooks/useDeepLinkDocuments';

import { LtiDocumentItem } from './LtiDocumentItem';
import { LtiDocumentPicker } from './LtiDocumentPicker';
import { Body, ErrorText, Layout, PageTitle } from './styled';

const ACTION_OPTIONS: { value: DeepLinkAction; labelKey: string }[] = [
  { value: 'create', labelKey: 'Create a new document' },
  { value: 'use', labelKey: 'Use an existing document' },
  { value: 'duplicate', labelKey: 'Duplicate an existing document' },
];

export const LtiDeepLink = () => {
  const { t } = useTranslation();
  const [title, setTitle] = useState('');
  const [mode, setMode] = useState<DeepLinkMode>('collaborative');
  const [action, setAction] = useState<DeepLinkAction>('create');
  const [pickedDocument, setPickedDocument] = useState<Doc | undefined>(
    undefined,
  );
  const [picking, setPicking] = useState(false);
  // The title follows the chosen document until the instructor types one.
  const [titleTyped, setTitleTyped] = useState(false);

  // The first page without search, shared with the picker's cache: tells
  // whether there is anything to pick at all.
  const { data: firstPages } = useDeepLinkDocuments('');
  const { submit, isSubmitting, error } = useDeepLinkAction();

  const hasDocuments = (firstPages?.pages[0]?.count ?? 0) > 0;
  const needsDocument = action === 'use' || action === 'duplicate';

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

  // "use" / "duplicate" need at least one pickable document; a matched user
  // with none (and every ghost) is only offered "create". The options are
  // left out rather than disabled: the select shows a disabled option as an
  // empty line.
  const actionOptions = useMemo(
    () =>
      ACTION_OPTIONS.filter(
        (option) => option.value === 'create' || hasDocuments,
      ).map((option) => ({
        value: option.value,
        label: t(option.labelKey),
        render: () => <span>{t(option.labelKey)}</span>,
      })),
    [t, hasDocuments],
  );

  const canSubmit =
    action === 'create'
      ? title.trim().length > 0
      : needsDocument && !!pickedDocument;

  const handleSubmit = () => {
    if (!canSubmit) {
      return;
    }
    void submit({
      action,
      title: title.trim() || undefined,
      mode,
      document_id: needsDocument && pickedDocument ? pickedDocument.id : null,
    });
  };

  const containerProps = {
    $maxWidth: '640px',
    $width: '100%',
    $margin: 'auto',
    $padding: { horizontal: 'large', vertical: 'base' },
    $gap: 'sm',
    className: '--docs--lti-deep-link',
  } as const;

  // Choosing an existing document is a page of its own: the platform shows
  // this screen in a small frame, too small for the form and a long list.
  const openPicker = () => {
    setPicking(true);
    window.scrollTo(0, 0);
  };

  if (picking) {
    return (
      <Layout {...containerProps}>
        <Layout $direction="row" $align="center" $gap="xs">
          <Button
            variant="tertiary"
            size="small"
            icon={<Icon name="arrow_back" size={IconSize.SMALL} />}
            aria-label={t('Back to the activity')}
            onClick={() => setPicking(false)}
          />
          <PageTitle $margin="none">{t('Choose a document')}</PageTitle>
        </Layout>
        <LtiDocumentPicker
          selected={pickedDocument}
          onSelect={(doc) => {
            setPickedDocument(doc);
            if (!titleTyped) {
              setTitle(doc.title || '');
            }
            setPicking(false);
          }}
        />
      </Layout>
    );
  }

  return (
    <Layout {...containerProps}>
      <PageTitle $margin="none">{t('Configure the Docs activity')}</PageTitle>
      <Body $margin="none">
        {t(
          'Choose the document and the access mode for learners opening this activity from your learning platform.',
        )}
      </Body>

      <Select
        label={t('Document')}
        clearable={false}
        value={action}
        options={actionOptions}
        onChange={(event) => {
          const next = event.target.value as DeepLinkAction;
          setAction(next);
          if (next === 'create') {
            setPickedDocument(undefined);
            if (!titleTyped) {
              setTitle('');
            }
          } else if (!pickedDocument) {
            openPicker();
          }
        }}
      />

      {needsDocument && (
        <Layout
          $direction="row"
          $align="center"
          $justify="space-between"
          $gap="sm"
          $padding={{ horizontal: 'xs', vertical: '3xs' }}
          $css={css`
            border: 1px solid var(--c--contextuals--border--surface--primary);
            border-radius: var(--c--globals--spacings--3xs);
          `}
        >
          {pickedDocument ? (
            <LtiDocumentItem doc={pickedDocument} hideDate />
          ) : (
            <Body>{t('No document chosen yet')}</Body>
          )}
          <Button variant="secondary" size="small" onClick={openPicker}>
            {pickedDocument ? t('Change') : t('Choose a document')}
          </Button>
        </Layout>
      )}

      <Input
        label={t('Activity title')}
        value={title}
        onChange={(event) => {
          setTitle(event.target.value);
          setTitleTyped(true);
        }}
        placeholder={t('e.g. Course handout')}
        text={
          action === 'create'
            ? t('Also the title of the new document.')
            : undefined
        }
      />

      <Select
        label={t('Access mode')}
        clearable={false}
        value={mode}
        options={modeOptions}
        onChange={(event) => setMode(event.target.value as DeepLinkMode)}
      />

      {/* The hook keeps the technical cause; the instructor gets a message in
          their language. */}
      {error && (
        <ErrorText $margin="none">
          {t('The activity could not be added to the course. Try again.')}
        </ErrorText>
      )}

      <Layout $direction="row" $gap="small" $padding={{ top: 'xs' }}>
        <Button
          onClick={handleSubmit}
          disabled={!canSubmit || isSubmitting}
          fullWidth
        >
          {isSubmitting
            ? t('Submitting…')
            : t('Add the activity to the course')}
        </Button>
      </Layout>
    </Layout>
  );
};

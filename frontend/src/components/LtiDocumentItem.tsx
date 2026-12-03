import { Doc } from '@docs/plugin-sdk';
import { css } from 'styled-components';

import { Layout, SmallText } from './styled';

type LtiDocumentItemProps = {
  doc: Doc;
  isSelected?: boolean;
  /** Hide the last-update date, e.g. in the deep-link chosen-document box. */
  hideDate?: boolean;
};

/**
 * A picker document row: the title (as plain JSX text, never HTML) and the
 * last-update date. Used by the document picker and by the deep-link
 * chosen-document box to give every surface the same rendering of a document.
 */
export const LtiDocumentItem = ({
  doc,
  isSelected = false,
  hideDate = false,
}: LtiDocumentItemProps) => {
  // A document without a last-update date (a field that can be missing on a
  // freshly-created record) shows no date rather than crashing the row.
  const formattedDate =
    !hideDate &&
    doc.updated_at !== undefined &&
    new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(
      new Date(doc.updated_at),
    );

  return (
    <Layout
      $direction="row"
      $align="center"
      $justify="space-between"
      $gap="sm"
      $width="100%"
      $padding="3xs"
      aria-selected={isSelected || undefined}
      $css={css`
        border-radius: var(--c--globals--spacings--3xs);
        border: 1px solid
          ${
            isSelected
              ? 'var(--c--contextuals--border--semantic--brand--tertiary)'
              : 'transparent'
          };
        background-color: ${
          isSelected
            ? 'var(--c--contextuals--background--semantic--brand--tertiary)'
            : 'transparent'
        };
      `}
    >
      <span>{doc.title}</span>
      {formattedDate && (
        <SmallText>
          <time dateTime={doc.updated_at}>{formattedDate}</time>
        </SmallText>
      )}
    </Layout>
  );
};

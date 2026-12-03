/**
 * Picker of an existing document for the deep-link page.
 *
 * Built like the "move document" dialog of Docs: a search box, then the
 * documents shown as in the document list (title, icons, last update),
 * loaded page by page as the list is scrolled, and navigable with the
 * keyboard. The documents are the root documents the instructor owns or
 * administrates (the deep-link API), most recently updated first.
 *
 * The list has no height of its own: the platform shows this page in a
 * small frame, where a list scrolling inside a scrolling page would make two
 * scrollbars. It grows with the page, which loads more as it is scrolled.
 */

import { Doc } from '@docs/plugin-sdk';
import {
  QuickSearch,
  QuickSearchData,
  QuickSearchGroup,
} from '@gouvfr-lasuite/ui-components';
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { InView } from 'react-intersection-observer';
import { useDebouncedCallback } from 'use-debounce';

import { useDeepLinkDocuments } from '../hooks/useDeepLinkDocuments';

import { LtiDocumentItem } from './LtiDocumentItem';
import { Layout } from './styled';

type LtiDocumentPickerProps = {
  selected?: Doc;
  onSelect: (doc: Doc) => void;
};

export const LtiDocumentPicker = ({
  selected,
  onSelect,
}: LtiDocumentPickerProps) => {
  const { t } = useTranslation();
  const [title, setTitle] = useState('');
  const onFilter = useDebouncedCallback(setTitle, 300);
  const { data, isFetching, hasNextPage, fetchNextPage } =
    useDeepLinkDocuments(title);

  const group = useMemo<QuickSearchData<Doc>>(
    () => ({
      groupName: title ? t('Search results') : t('My documents'),
      elements: data?.pages.flatMap((page) => page.results) ?? [],
      emptyString: isFetching
        ? t('Loading documents…')
        : t('No document found'),
      // A group with no document must still show its empty string.
      showWhenEmpty: true,
      endActions: hasNextPage
        ? [
            {
              content: (
                <Layout $minHeight="1px">
                  <InView
                    onChange={(inView) => inView && void fetchNextPage()}
                  />
                </Layout>
              ),
            },
          ]
        : [],
    }),
    [data?.pages, fetchNextPage, hasNextPage, isFetching, t, title],
  );

  return (
    <Layout className="--docs--lti-document-picker">
      <QuickSearch
        label={t('Search for a doc...')}
        placeholder={t('Search for a doc...')}
        loading={isFetching}
        onFilter={onFilter}
      >
        <Layout $padding={{ top: 'base' }}>
          <QuickSearchGroup
            group={group}
            onSelect={onSelect}
            renderElement={(doc) => (
              <LtiDocumentItem doc={doc} isSelected={selected?.id === doc.id} />
            )}
          />
        </Layout>
      </QuickSearch>
    </Layout>
  );
};

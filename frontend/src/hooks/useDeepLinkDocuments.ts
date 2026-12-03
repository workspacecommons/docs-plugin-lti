/**
 * Deep-link documents hook.
 *
 * Fetches, page by page, the root documents the deep-link picker offers for
 * "use existing" and "duplicate existing" (matched users only; ghosts get an
 * empty list), narrowed by a title search. Pages are cached per search and
 * loaded as the list is scrolled, like the document list of Docs.
 */

import { useAPIInfiniteQuery } from '@docs/plugin-sdk';

import { getDeepLinkDocuments } from '../api';

export const KEY_DEEP_LINK_DOCUMENTS = 'lti-deep-link-documents';

export const useDeepLinkDocuments = (title: string) =>
  useAPIInfiniteQuery(KEY_DEEP_LINK_DOCUMENTS, getDeepLinkDocuments, {
    title: title || undefined,
  });

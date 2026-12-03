/**
 * LTI Deep Linking API client.
 *
 * Two endpoints, both mounted under ``/api/v1.0/lti/`` and reachable
 * only while the session carries an active deep-link session and an
 * authenticated user:
 *
 * - ``GET /api/v1.0/lti/deep-link/documents/?title=&page=``: the root documents an
 *   instructor may pick ("use") or duplicate, paginated and serialized like
 *   the document list of Docs, most recently updated first. Matched users
 *   only (owner/administrator); an LTI ghost gets an empty list.
 * - ``POST /api/v1.0/lti/deep-link/``: performs one of ``create`` / ``use`` /
 *   ``duplicate`` and returns the signed ``LtiDeepLinkingResponse`` JWT plus
 *   the LMS ``return_url`` the frontend auto-posts the JWT to (as the ``JWT``
 *   form field, per IMS LTI Deep Linking 2.0).
 */

import {
  APIError,
  APIList,
  Doc,
  errorCauses,
  fetchAPI,
} from '@docs/plugin-sdk';

/** A page of the root documents offered by the deep-link picker. */
export type DeepLinkDocumentsResponse = APIList<Doc>;

export interface DeepLinkDocumentsParams {
  /** Title filter, ignoring case and accents. */
  title?: string;
  page: number;
}

/** The two V1 activity modes selectable in the deep-link picker. */
export const DEEP_LINK_MODES = ['collaborative', 'handout'] as const;
export type DeepLinkMode = (typeof DEEP_LINK_MODES)[number];

/** One of the three deep-link actions the picker can perform. */
export type DeepLinkAction = 'create' | 'use' | 'duplicate';

/** Payload sent to ``POST /api/v1.0/lti/deep-link/``. */
export interface DeepLinkActionPayload {
  action: DeepLinkAction;
  /** Document title (for ``create``; the content-item title otherwise). */
  title?: string;
  /** Activity mode. */
  mode?: DeepLinkMode;
  /** Document id for ``use`` / ``duplicate`` (must be absent for ``create``). */
  document_id?: string | null;
}

/** Response of ``POST /api/v1.0/lti/deep-link/``. */
export interface DeepLinkActionResponse {
  /** Signed ``LtiDeepLinkingResponse`` JWT to auto-post to the LMS. */
  jwt: string;
  /** The LMS ``deep_link_return_url`` the JWT must be posted to. */
  return_url: string;
}

/**
 * Fetch the root documents an instructor may pick or duplicate.
 *
 * @param params - the page to fetch and an optional title filter.
 */
export const getDeepLinkDocuments = async ({
  title,
  page,
}: DeepLinkDocumentsParams): Promise<DeepLinkDocumentsResponse> => {
  const search = new URLSearchParams({ page: String(page) });
  if (title) {
    search.set('title', title);
  }
  const response = await fetchAPI(
    `lti/deep-link/documents/?${search.toString()}`,
  );

  if (!response.ok) {
    throw new APIError(
      'Failed to list the LTI deep-link documents',
      await errorCauses(response),
    );
  }

  return response.json() as Promise<DeepLinkDocumentsResponse>;
};

/**
 * Perform a deep-link ``create`` / ``use`` / ``duplicate`` action.
 *
 * Resolves with the signed response JWT and the LMS return URL. The caller
 * auto-posts the JWT to the return URL (as the ``JWT`` form field) to
 * complete the IMS Deep Linking flow back to the LMS.
 */
export const performDeepLinkAction = async (
  payload: DeepLinkActionPayload,
): Promise<DeepLinkActionResponse> => {
  const response = await fetchAPI('lti/deep-link/', {
    method: 'POST',
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    throw new APIError(
      'Failed to perform the LTI deep-link action',
      await errorCauses(response),
    );
  }

  return response.json() as Promise<DeepLinkActionResponse>;
};

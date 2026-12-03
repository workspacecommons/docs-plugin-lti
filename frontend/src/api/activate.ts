/**
 * LTI activation API client.
 *
 * ``POST /api/v1.0/lti/activate/`` consumes the single-use activation token
 * the ``activate`` plugin page received in its URL fragment, re-checks the
 * launcher's rights, activates the activity and finishes the launch exactly
 * like a normal resource-link launch. The token is the credential (10-minute
 * TTL, single-use), so the endpoint is a sessionless JSON API the page calls
 * once the learner has chosen a mode. Any failure (unknown/expired/used token,
 * invalid mode, rights that no longer hold, a cross-site POST) answers ``400``
 * with the same ``activation-invalid`` reason, which the page turns into an
 * error redirect.
 */

import { APIError, errorCauses, fetchAPI } from '@docs/plugin-sdk';

import { DeepLinkMode } from './deepLink';

/** Payload sent to ``POST /api/v1.0/lti/activate/``. */
export interface ActivatePayload {
  /** The single-use activation token read from the ``activate`` page fragment. */
  token: string;
  /** The access mode to activate the activity with. */
  mode: DeepLinkMode;
}

/** Response of ``POST /api/v1.0/lti/activate/`` on success. */
export interface ActivateResponse {
  /** The URL the launch finishes on; the page opens it once activation succeeds. */
  redirect: string;
}

/**
 * Consume the activation token and finish the launch.
 *
 * @param payload - the token and the chosen access mode.
 */
export const performActivate = async ({
  token,
  mode,
}: ActivatePayload): Promise<ActivateResponse> => {
  const response = await fetchAPI('lti/activate/', {
    method: 'POST',
    body: JSON.stringify({ token, mode }),
  });

  if (!response.ok) {
    throw new APIError(
      'Failed to activate the LTI activity',
      await errorCauses(response),
    );
  }

  return response.json() as Promise<ActivateResponse>;
};

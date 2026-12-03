/**
 * Deep-link action hook.
 *
 * Performs one ``create`` / ``use`` / ``duplicate`` action against the
 * backend, then auto-posts the signed ``LtiDeepLinkingResponse`` JWT back to
 * the LMS return URL — the final step of the IMS LTI Deep Linking flow. The
 * backend builds and signs the response; the browser only relays it (as the
 * ``JWT`` form field) to the LMS ``deep_link_return_url`` captured server-side
 * at launch, so a tampered client cannot redirect the response elsewhere.
 */

import { useState } from 'react';

import {
  DeepLinkAction,
  DeepLinkActionPayload,
  DeepLinkMode,
  performDeepLinkAction,
} from '../api';

type ActionState =
  | { status: 'idle' }
  | { status: 'submitting' }
  | { status: 'success' }
  | { status: 'error'; message?: string };

/**
 * Build a hidden form and auto-submit the given field/value to ``action``.
 *
 * Used to POST the signed JWT to the LMS return URL (same-origin not
 * required): the backend already validated the return URL at launch and
 * embedded it in the response, so reloading from the form action is safe.
 */
export const autoPost = (action: string, field: string, value: string) => {
  const form = document.createElement('form');
  form.method = 'POST';
  form.action = action;
  form.style.display = 'none';
  const input = document.createElement('input');
  input.type = 'hidden';
  input.name = field;
  input.value = value;
  form.appendChild(input);
  document.body.appendChild(form);
  form.submit();
};

export interface UseDeepLinkActionOptions {
  /** Called when the LMS return-URL submission has been dispatched. */
  onSuccess?: () => void;
}

export const useDeepLinkAction = (options?: UseDeepLinkActionOptions) => {
  const [state, setState] = useState<ActionState>({ status: 'idle' });

  const submit = async (
    input: Omit<DeepLinkActionPayload, 'action'> & { action: DeepLinkAction },
  ) => {
    setState({ status: 'submitting' });
    try {
      const { jwt, return_url } = await performDeepLinkAction(input);
      // Dispatch the auto-post to the LMS. We keep the state at "success"
      // (the flow completed from the frontend's perspective) even though the
      // navigation to the LMS happens immediately after.
      setState({ status: 'success' });
      options?.onSuccess?.();
      autoPost(return_url, 'JWT', jwt);
    } catch (error) {
      setState({
        status: 'error',
        message:
          error instanceof Error
            ? error.message
            : 'The deep-link action failed.',
      });
    }
  };

  return {
    submit,
    isSubmitting: state.status === 'submitting',
    isSuccess: state.status === 'success',
    error: state.status === 'error' ? state.message : null,
  };
};

export type { DeepLinkMode };

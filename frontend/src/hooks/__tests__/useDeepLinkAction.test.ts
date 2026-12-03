import { act, renderHook, waitFor } from '@testing-library/react';
import fetchMock from 'fetch-mock';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { LTI_API_URL } from '../../conf';
import { autoPost, useDeepLinkAction } from '../useDeepLinkAction';

describe('autoPost', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('builds and submits a hidden form with the given field/value to the action url', () => {
    const submitSpy = vi
      .spyOn(HTMLFormElement.prototype, 'submit')
      .mockImplementation(() => undefined);

    autoPost('https://lms.example/return', 'JWT', 'signed-jwt-value');

    const form = document.body.querySelector('form');
    expect(form).not.toBeNull();
    expect(form?.method).toBe('post');
    expect(form?.action).toBe('https://lms.example/return');
    const input = form?.querySelector('input[name="JWT"]');
    expect(input).not.toBeNull();
    expect((input as HTMLInputElement).value).toBe('signed-jwt-value');
    expect(submitSpy).toHaveBeenCalledTimes(1);

    submitSpy.mockRestore();
  });
});

describe('useDeepLinkAction', () => {
  let submitSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    fetchMock.hardReset();
    fetchMock.mockGlobal();
    document.body.innerHTML = '';
    submitSpy = vi
      .spyOn(HTMLFormElement.prototype, 'submit')
      .mockImplementation(() => undefined);
  });

  it('starts idle', () => {
    const { result } = renderHook(() => useDeepLinkAction());

    expect(result.current.isSubmitting).toBe(false);
    expect(result.current.isSuccess).toBe(false);
    expect(result.current.error).toBeNull();
  });

  it('submits the action, auto-posts the jwt, and reports success', async () => {
    fetchMock.post(`${LTI_API_URL}deep-link/`, {
      body: { jwt: 'signed-jwt', return_url: 'https://lms.example/return' },
    });
    const onSuccess = vi.fn();

    const { result } = renderHook(() => useDeepLinkAction({ onSuccess }));

    await act(async () => {
      await result.current.submit({
        action: 'create',
        title: 'My doc',
        mode: 'collaborative',
      });
    });

    await waitFor(() => {
      expect(result.current.isSuccess).toBe(true);
    });
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(result.current.error).toBeNull();

    const form = document.body.querySelector('form') as HTMLFormElement;
    expect(form.method).toBe('post');
    expect(form.action).toBe('https://lms.example/return');
    expect(form.style.display).toBe('none');
    const field = form.querySelector('input') as HTMLInputElement;
    expect([field.type, field.name, field.value]).toEqual([
      'hidden',
      'JWT',
      'signed-jwt',
    ]);
    expect(submitSpy).toHaveBeenCalledTimes(1);
  });

  it.each([undefined, {}])(
    'reports the submission in flight, and needs no callback to succeed (options: %j)',
    async (options) => {
      let answer: (value: { body: object }) => void = () => undefined;
      fetchMock.post(
        `${LTI_API_URL}deep-link/`,
        new Promise<{ body: object }>((resolve) => {
          answer = resolve;
        }),
      );
      const { result } = renderHook(() => useDeepLinkAction(options));

      let submitted: Promise<void> = Promise.resolve();
      act(() => {
        submitted = result.current.submit({ action: 'create', title: 'Doc' });
      });
      await waitFor(() => expect(result.current.isSubmitting).toBe(true));

      await act(async () => {
        answer({
          body: { jwt: 'signed-jwt', return_url: 'https://lms.example/return' },
        });
        await submitted;
      });

      expect(result.current.isSubmitting).toBe(false);
      expect(result.current.isSuccess).toBe(true);
    },
  );

  it('reports an error and does not auto-post when the backend call fails', async () => {
    fetchMock.post(`${LTI_API_URL}deep-link/`, { status: 400 });

    const { result } = renderHook(() => useDeepLinkAction());

    await act(async () => {
      await result.current.submit({ action: 'use', document_id: 'doc-1' });
    });

    await waitFor(() => {
      expect(result.current.error).not.toBeNull();
    });
    expect(result.current.isSuccess).toBe(false);
    expect(result.current.isSubmitting).toBe(false);
    expect(document.body.querySelector('input[name="JWT"]')).toBeNull();
  });

  it('gives a message when what failed carries none', async () => {
    fetchMock.post(`${LTI_API_URL}deep-link/`, { throws: 'down' });
    const { result } = renderHook(() => useDeepLinkAction());

    await act(async () => {
      await result.current.submit({ action: 'create', title: 'Doc' });
    });

    expect(result.current.error).toBeTruthy();
  });
});

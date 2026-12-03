import fetchMock from 'fetch-mock';
import { beforeEach, describe, expect, it } from 'vitest';

import { LTI_API_URL } from '../../conf';
import { performActivate } from '../activate';

describe('activate API', () => {
  beforeEach(() => {
    fetchMock.hardReset();
    fetchMock.mockGlobal();
  });

  it('posts the token and mode and resolves with the redirect url', async () => {
    fetchMock.post(`${LTI_API_URL}activate/`, {
      body: { redirect: 'https://docs.example/doc/1' },
    });

    const response = await performActivate({
      token: 'single-use-token',
      mode: 'collaborative',
    });

    expect(response).toEqual({ redirect: 'https://docs.example/doc/1' });

    const calls = fetchMock.callHistory.calls(`${LTI_API_URL}activate/`);
    expect(calls.length).toBe(1);
    expect(calls[0].options?.method?.toUpperCase()).toBe('POST');
    expect(JSON.parse(calls[0].options?.body as string)).toEqual({
      token: 'single-use-token',
      mode: 'collaborative',
    });
  });

  it('throws an APIError when the response is not ok', async () => {
    fetchMock.post(`${LTI_API_URL}activate/`, { status: 400 });

    await expect(
      performActivate({ token: 'token', mode: 'collaborative' }),
    ).rejects.toThrow('Failed to activate the LTI activity');
  });
});

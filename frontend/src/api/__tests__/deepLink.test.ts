import fetchMock from 'fetch-mock';
import { beforeEach, describe, expect, it } from 'vitest';

import { LTI_API_URL } from '../../conf';
import { getDeepLinkDocuments, performDeepLinkAction } from '../deepLink';

describe('deepLink API', () => {
  beforeEach(() => {
    fetchMock.hardReset();
    fetchMock.mockGlobal();
  });

  describe('getDeepLinkDocuments', () => {
    it('fetches a page of documents without a title filter', async () => {
      fetchMock.get(`${LTI_API_URL}deep-link/documents/?page=1`, {
        body: { count: 1, results: [{ id: 'doc-1', title: 'Doc 1' }] },
      });

      const response = await getDeepLinkDocuments({ page: 1 });

      expect(response.results).toEqual([{ id: 'doc-1', title: 'Doc 1' }]);
      expect(response.count).toBe(1);
    });

    it('sends the page and the encoded title filter', async () => {
      fetchMock.get(
        `${LTI_API_URL}deep-link/documents/?page=2&title=hello+world`,
        { body: { count: 0, results: [] } },
      );

      await getDeepLinkDocuments({ page: 2, title: 'hello world' });

      expect(
        fetchMock.callHistory.calls(
          `${LTI_API_URL}deep-link/documents/?page=2&title=hello+world`,
        ).length,
      ).toBe(1);
    });

    it('throws an APIError when the response is not ok', async () => {
      fetchMock.get(`${LTI_API_URL}deep-link/documents/?page=1`, {
        status: 500,
      });

      await expect(getDeepLinkDocuments({ page: 1 })).rejects.toThrow(
        'Failed to list the LTI deep-link documents',
      );
    });
  });

  describe('performDeepLinkAction', () => {
    it('posts the payload and resolves with the jwt and return_url', async () => {
      fetchMock.post(`${LTI_API_URL}deep-link/`, {
        body: { jwt: 'signed-jwt', return_url: 'https://lms.example/return' },
      });

      const response = await performDeepLinkAction({
        action: 'create',
        title: 'My doc',
        mode: 'collaborative',
      });

      expect(response).toEqual({
        jwt: 'signed-jwt',
        return_url: 'https://lms.example/return',
      });

      const calls = fetchMock.callHistory.calls(`${LTI_API_URL}deep-link/`);
      expect(calls.length).toBe(1);
      expect(calls[0].options?.method?.toUpperCase()).toBe('POST');
      expect(JSON.parse(calls[0].options?.body as string)).toEqual({
        action: 'create',
        title: 'My doc',
        mode: 'collaborative',
      });
    });

    it('throws an APIError when the response is not ok', async () => {
      fetchMock.post(`${LTI_API_URL}deep-link/`, { status: 400 });

      await expect(
        performDeepLinkAction({ action: 'use', document_id: 'doc-1' }),
      ).rejects.toThrow('Failed to perform the LTI deep-link action');
    });
  });
});

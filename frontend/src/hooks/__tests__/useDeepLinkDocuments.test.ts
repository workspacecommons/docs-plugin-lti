import { AppWrapper } from '@docs/plugin-sdk/testing';
import { act, renderHook, waitFor } from '@testing-library/react';
import fetchMock from 'fetch-mock';
import { beforeEach, describe, expect, it } from 'vitest';

import { LTI_API_URL } from '../../conf';
import { useDeepLinkDocuments } from '../useDeepLinkDocuments';

const URL = `${LTI_API_URL}deep-link/documents/`;

describe('useDeepLinkDocuments', () => {
  beforeEach(() => {
    fetchMock.hardReset();
    fetchMock.mockGlobal();
  });

  it('loads the documents page by page', async () => {
    fetchMock.get(`${URL}?page=1`, {
      body: { count: 2, next: `${URL}?page=2`, results: [{ id: 'doc-1' }] },
    });
    fetchMock.get(`${URL}?page=2`, {
      body: { count: 2, next: null, results: [{ id: 'doc-2' }] },
    });

    const { result } = renderHook(() => useDeepLinkDocuments(''), {
      wrapper: AppWrapper,
    });

    await waitFor(() => expect(result.current.hasNextPage).toBe(true));
    await act(() => result.current.fetchNextPage());

    await waitFor(() => {
      expect(
        result.current.data?.pages.flatMap((page) => page.results),
      ).toEqual([{ id: 'doc-1' }, { id: 'doc-2' }]);
    });
    expect(result.current.hasNextPage).toBe(false);
  });

  it('narrows the list by title', async () => {
    fetchMock.get(`${URL}?page=1&title=report`, {
      body: { count: 1, next: null, results: [{ id: 'doc-1' }] },
    });

    const { result } = renderHook(() => useDeepLinkDocuments('report'), {
      wrapper: AppWrapper,
    });

    await waitFor(() => {
      expect(result.current.data?.pages[0].results).toEqual([{ id: 'doc-1' }]);
    });
  });
});

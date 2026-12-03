import { Doc } from '@docs/plugin-sdk';
import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import fetchMock from 'fetch-mock';
import { mockAllIsIntersecting } from 'react-intersection-observer/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { LTI_API_URL } from '../../conf';
import { LtiDocumentPicker } from '../LtiDocumentPicker';

const URL = `${LTI_API_URL}deep-link/documents/`;

const doc = (id: string, title: string) =>
  ({
    id,
    title,
    link_reach: 'restricted',
    is_favorite: false,
    updated_at: new Date().toISOString(),
    abilities: {},
  }) as unknown as Doc;

describe('<LtiDocumentPicker />', () => {
  beforeEach(() => {
    fetchMock.hardReset();
    fetchMock.mockGlobal();
    // The command list of the quick search needs what jsdom lacks.
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists the documents like the document list and picks one', async () => {
    fetchMock.get(`${URL}?page=1`, {
      body: {
        count: 2,
        next: null,
        results: [doc('doc-1', 'Algebra'), doc('doc-2', 'Geometry')],
      },
    });
    const onSelect = vi.fn();
    const user = userEvent.setup();

    render(<LtiDocumentPicker onSelect={onSelect} />, { wrapper: AppWrapper });

    expect(await screen.findByText('Algebra')).toBeInTheDocument();
    expect(screen.getByText('Geometry')).toBeInTheDocument();
    // Nothing but the documents in the list, as there is no page after.
    expect(screen.getAllByRole('option')).toHaveLength(2);
    expect(screen.getByLabelText('Search for a doc...')).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText('Search for a doc...'),
    ).toBeInTheDocument();

    await user.click(screen.getByText('Geometry'));

    expect(onSelect).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'doc-2' }),
    );
  });

  it('narrows the list with the search box', async () => {
    fetchMock.get(`${URL}?page=1`, {
      body: { count: 1, next: null, results: [doc('doc-1', 'Algebra')] },
    });
    fetchMock.get(`${URL}?page=1&title=geo`, {
      body: { count: 1, next: null, results: [doc('doc-2', 'Geometry')] },
    });
    const user = userEvent.setup();

    render(<LtiDocumentPicker onSelect={vi.fn()} />, { wrapper: AppWrapper });
    await screen.findByText('Algebra');

    await user.type(screen.getByRole('combobox'), 'geo');

    expect(await screen.findByText('Geometry')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByText('Algebra')).not.toBeInTheDocument(),
    );
  });

  it('says when no document matches', async () => {
    fetchMock.get(`${URL}?page=1`, {
      body: { count: 0, next: null, results: [] },
    });

    render(<LtiDocumentPicker onSelect={vi.fn()} />, { wrapper: AppWrapper });

    expect(await screen.findByText('No document found')).toBeInTheDocument();
  });

  it('names the group after the search, and marks the document already chosen', async () => {
    fetchMock.get(`${URL}?page=1`, {
      body: {
        count: 2,
        next: null,
        results: [doc('doc-1', 'Algebra'), doc('doc-2', 'Geometry')],
      },
    });
    fetchMock.get(`${URL}?page=1&title=alg`, {
      body: { count: 1, next: null, results: [doc('doc-1', 'Algebra')] },
    });
    const user = userEvent.setup();

    const { container } = render(
      <LtiDocumentPicker
        selected={doc('doc-2', 'Geometry')}
        onSelect={vi.fn()}
      />,
      { wrapper: AppWrapper },
    );

    expect(await screen.findByText('My documents')).toBeInTheDocument();
    const geometry = await screen.findByText('Geometry');
    // The list highlights its first row on its own; the chosen one is marked too.
    expect(geometry.closest('[aria-selected="true"]')).not.toBeNull();
    expect(container.querySelectorAll('[aria-selected="true"]')).toHaveLength(
      2,
    );

    await user.type(screen.getByRole('combobox'), 'alg');

    expect(await screen.findByText('Search results')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByText('Geometry')).not.toBeInTheDocument(),
    );
  });

  it('loads the next page when the end of the list comes into view', async () => {
    fetchMock.get(`${URL}?page=1`, {
      body: {
        count: 2,
        next: `${URL}?page=2`,
        results: [doc('doc-1', 'Algebra')],
      },
    });
    fetchMock.get(`${URL}?page=2`, {
      body: { count: 2, next: null, results: [doc('doc-2', 'Geometry')] },
    });

    render(<LtiDocumentPicker onSelect={vi.fn()} />, { wrapper: AppWrapper });
    await screen.findByText('Algebra');

    mockAllIsIntersecting(false);
    expect(fetchMock.callHistory.called(`${URL}?page=2`)).toBe(false);

    mockAllIsIntersecting(true);
    expect(await screen.findByText('Geometry')).toBeInTheDocument();
  });

  it('says that the documents are loading before they come', async () => {
    fetchMock.get(`${URL}?page=1`, new Promise(() => undefined));

    render(<LtiDocumentPicker onSelect={vi.fn()} />, { wrapper: AppWrapper });

    expect(await screen.findByText('Loading documents…')).toBeInTheDocument();
  });
});

import { Doc } from '@docs/plugin-sdk';
import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseDeepLinkDocuments = vi.fn();
vi.mock('../../hooks/useDeepLinkDocuments', () => ({
  useDeepLinkDocuments: (...args: unknown[]) =>
    mockUseDeepLinkDocuments(...args),
}));

const mockSubmit = vi.fn();
const mockUseDeepLinkAction = vi.fn();
vi.mock('../../hooks/useDeepLinkAction', () => ({
  useDeepLinkAction: (...args: unknown[]) => mockUseDeepLinkAction(...args),
}));

// Importing after the mocks are declared.

import { LtiDeepLink } from '../LtiDeepLink';

/** What the paginated documents hook returns for ``results``. */
const documentsPages = (results: Partial<Doc>[]) => ({
  data: { pages: [{ count: results.length, next: null, results }] },
  isFetching: false,
  hasNextPage: false,
  fetchNextPage: vi.fn(),
});

describe('<LtiDeepLink />', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // The command list of the document picker needs what jsdom lacks.
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    Element.prototype.scrollIntoView = vi.fn();
    mockUseDeepLinkDocuments.mockReturnValue(documentsPages([]));
    mockUseDeepLinkAction.mockReturnValue({
      submit: mockSubmit,
      isSubmitting: false,
      error: null,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('defaults to "create" and only requires a title to submit', async () => {
    const user = userEvent.setup();
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    const submitButton = screen.getByRole('button', {
      name: 'Add the activity to the course',
    });
    expect(submitButton).toBeDisabled();

    expect(
      screen.queryByText('No document chosen yet'),
    ).not.toBeInTheDocument();
    const titleInput = screen.getByLabelText('Activity title');
    await user.type(titleInput, 'My activity');

    expect(submitButton).not.toBeDisabled();

    await user.click(submitButton);

    expect(mockSubmit).toHaveBeenCalledWith({
      action: 'create',
      title: 'My activity',
      mode: 'collaborative',
      document_id: null,
    });
  });

  it('disables "use" and "duplicate" when no pickable document exists (ghost user)', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue(documentsPages([]));
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('combobox', { name: 'Document' }));

    const useOption = screen.getByRole('option', {
      name: 'Use an existing document',
    });
    const duplicateOption = screen.getByRole('option', {
      name: 'Duplicate an existing document',
    });

    expect(useOption).toHaveAttribute('aria-disabled', 'true');
    expect(duplicateOption).toHaveAttribute('aria-disabled', 'true');
    expect(
      screen.getByRole('option', { name: 'Create a new document' }),
    ).not.toHaveAttribute('aria-disabled', 'true');
  });

  it.each([
    ['use', 'Use an existing document'],
    ['duplicate', 'Duplicate an existing document'],
  ])(
    'enables "%s" and requires a document pick for matched users',
    async (action, optionName) => {
      const user = userEvent.setup();
      mockUseDeepLinkDocuments.mockReturnValue(
        documentsPages([
          {
            id: 'doc-1',
            title: 'Existing doc',
            link_reach: 'restricted',
            updated_at: new Date().toISOString(),
          } as Partial<Doc>,
        ]),
      );

      render(<LtiDeepLink />, { wrapper: AppWrapper });

      await user.click(screen.getByRole('combobox', { name: 'Document' }));
      const useOption = screen.getByRole('option', { name: optionName });
      expect(useOption).not.toHaveAttribute('aria-disabled', 'true');
      await user.click(useOption);

      // Choosing to use an existing document opens the page to pick it.
      expect(
        screen.getByRole('heading', { name: 'Choose a document' }),
      ).toBeInTheDocument();
      await user.click(screen.getByText('Existing doc'));

      // Back on the form, with the document shown and the title filled in.
      expect(
        screen.getByRole('heading', { name: 'Configure the Docs activity' }),
      ).toBeInTheDocument();
      expect(screen.getByText('Existing doc')).toBeInTheDocument();
      expect(screen.getByLabelText('Activity title')).toHaveValue(
        'Existing doc',
      );
      const submitButton = screen.getByRole('button', {
        name: 'Add the activity to the course',
      });
      expect(submitButton).not.toBeDisabled();
      await user.click(submitButton);

      expect(mockSubmit).toHaveBeenCalledWith({
        action,
        title: 'Existing doc',
        mode: 'collaborative',
        document_id: 'doc-1',
      });
    },
  );

  it('comes back to the form without a document, which then cannot be submitted', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue(
      documentsPages([{ id: 'doc-1', title: 'Existing doc' }]),
    );
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('combobox', { name: 'Document' }));
    await user.click(
      screen.getByRole('option', { name: 'Duplicate an existing document' }),
    );
    await user.click(
      screen.getByRole('button', { name: 'Back to the activity' }),
    );

    expect(screen.getByText('No document chosen yet')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add the activity to the course' }),
    ).toBeDisabled();

    await user.click(screen.getByRole('button', { name: 'Choose a document' }));
    expect(
      screen.getByRole('heading', { name: 'Choose a document' }),
    ).toBeInTheDocument();
  });

  it('fills the title from the chosen document until the instructor types one', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue(
      documentsPages([
        { id: 'doc-1', title: 'Algebra' },
        { id: 'doc-2', title: 'Geometry' },
      ]),
    );
    render(<LtiDeepLink />, { wrapper: AppWrapper });
    const title = () => screen.getByLabelText('Activity title');

    await user.click(screen.getByRole('combobox', { name: 'Document' }));
    await user.click(
      screen.getByRole('option', { name: 'Use an existing document' }),
    );
    await user.click(screen.getByText('Algebra'));
    expect(title()).toHaveValue('Algebra');

    // Another document: the title follows it.
    await user.click(screen.getByRole('button', { name: 'Change' }));
    await user.click(screen.getByText('Geometry'));
    expect(title()).toHaveValue('Geometry');

    // A title typed by the instructor is kept.
    await user.clear(title());
    await user.type(title(), 'Week 3');
    await user.click(screen.getByRole('button', { name: 'Change' }));
    await user.click(screen.getByText('Algebra'));
    expect(title()).toHaveValue('Week 3');
  });

  it('submits the title trimmed with the mode chosen, and refuses a blank title', async () => {
    const user = userEvent.setup();
    render(<LtiDeepLink />, { wrapper: AppWrapper });
    const submitButton = screen.getByRole('button', {
      name: 'Add the activity to the course',
    });

    await user.type(screen.getByLabelText('Activity title'), '   ');
    expect(submitButton).toBeDisabled();

    await user.type(screen.getByLabelText('Activity title'), ' Week 3 ');
    await user.click(screen.getByRole('combobox', { name: 'Access mode' }));
    expect(
      screen.getByRole('option', { name: 'Collaborative' }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('option', { name: 'Handout' }));
    await user.click(submitButton);

    expect(mockSubmit).toHaveBeenCalledWith({
      action: 'create',
      title: 'Week 3',
      mode: 'handout',
      document_id: null,
    });
  });

  it('forgets the chosen document when going back to a new one', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue(
      documentsPages([{ id: 'doc-1', title: 'Algebra' }]),
    );
    render(<LtiDeepLink />, { wrapper: AppWrapper });
    const choose = async (name: string) => {
      await user.click(screen.getByRole('combobox', { name: 'Document' }));
      await user.click(screen.getByRole('option', { name }));
    };

    await choose('Use an existing document');
    await user.click(screen.getByText('Algebra'));
    expect(screen.getByLabelText('Activity title')).toHaveValue('Algebra');

    await choose('Create a new document');

    expect(screen.queryByText('Algebra')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Activity title')).toHaveValue('');
    const submitButton = screen.getByRole('button', {
      name: 'Add the activity to the course',
    });
    expect(submitButton).toBeDisabled();

    await user.type(screen.getByLabelText('Activity title'), 'Fresh');
    await user.click(submitButton);
    expect(mockSubmit).toHaveBeenCalledWith({
      action: 'create',
      title: 'Fresh',
      mode: 'collaborative',
      document_id: null,
    });
  });

  it('keeps the title typed by the instructor when going back to a new document', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue(
      documentsPages([{ id: 'doc-1', title: 'Algebra' }]),
    );
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    await user.type(screen.getByLabelText('Activity title'), 'Week 3');
    await user.click(screen.getByRole('combobox', { name: 'Document' }));
    await user.click(
      screen.getByRole('option', { name: 'Duplicate an existing document' }),
    );
    await user.click(screen.getByText('Algebra'));
    await user.click(screen.getByRole('combobox', { name: 'Document' }));
    await user.click(
      screen.getByRole('option', { name: 'Create a new document' }),
    );

    expect(screen.getByLabelText('Activity title')).toHaveValue('Week 3');
  });

  it('keeps the chosen document when the action changes between the ones that need it', async () => {
    const user = userEvent.setup();
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    mockUseDeepLinkDocuments.mockReturnValue(
      documentsPages([{ id: 'doc-1', title: 'Algebra' }]),
    );
    render(<LtiDeepLink />, { wrapper: AppWrapper });
    const choose = async (name: string) => {
      await user.click(screen.getByRole('combobox', { name: 'Document' }));
      await user.click(screen.getByRole('option', { name }));
    };

    await choose('Use an existing document');
    // The page of the picker opens at its top, in the small frame.
    expect(scrollTo).toHaveBeenCalledWith(0, 0);
    await user.click(screen.getByText('Algebra'));
    expect(
      screen.queryByText('Also the title of the new document.'),
    ).not.toBeInTheDocument();

    await choose('Duplicate an existing document');
    expect(
      screen.queryByRole('heading', { name: 'Choose a document' }),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Algebra')).toBeInTheDocument();

    // Going through a new document forgets it: the next choice asks again.
    await choose('Create a new document');
    await choose('Use an existing document');
    expect(
      screen.getByRole('heading', { name: 'Choose a document' }),
    ).toBeInTheDocument();
  });

  it('needs no title to use a document, and leaves a document without title untitled', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue(
      documentsPages([{ id: 'doc-1', title: undefined }]),
    );
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('combobox', { name: 'Document' }));
    await user.click(
      screen.getByRole('option', { name: 'Use an existing document' }),
    );
    await user.click(screen.getByRole('option'));

    expect(screen.getByLabelText('Activity title')).toHaveValue('');
    await user.click(
      screen.getByRole('button', { name: 'Add the activity to the course' }),
    );
    expect(mockSubmit).toHaveBeenCalledWith({
      action: 'use',
      title: undefined,
      mode: 'collaborative',
      document_id: 'doc-1',
    });
  });

  it('copes with a list of documents that has no page yet', async () => {
    const user = userEvent.setup();
    mockUseDeepLinkDocuments.mockReturnValue({
      ...documentsPages([]),
      data: { pages: [] },
    });

    render(<LtiDeepLink />, { wrapper: AppWrapper });
    await user.click(screen.getByRole('combobox', { name: 'Document' }));

    expect(
      screen.getByRole('option', { name: 'Use an existing document' }),
    ).toHaveAttribute('aria-disabled', 'true');
  });

  it('offers no way to empty the required choices', () => {
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    expect(
      screen.queryByRole('button', { name: /clear/i }),
    ).not.toBeInTheDocument();
  });

  it('tells that the title also names a new document', async () => {
    render(<LtiDeepLink />, { wrapper: AppWrapper });

    expect(
      screen.getByText('Also the title of the new document.'),
    ).toBeInTheDocument();
  });

  it('shows the error message returned by the submit hook', () => {
    mockUseDeepLinkAction.mockReturnValue({
      submit: mockSubmit,
      isSubmitting: false,
      error: 'The deep-link action failed.',
    });

    render(<LtiDeepLink />, { wrapper: AppWrapper });

    expect(
      screen.getByText('The deep-link action failed.'),
    ).toBeInTheDocument();
  });

  it('disables the submit button while submitting', () => {
    mockUseDeepLinkAction.mockReturnValue({
      submit: mockSubmit,
      isSubmitting: true,
      error: null,
    });

    render(<LtiDeepLink />, { wrapper: AppWrapper });

    expect(screen.getByRole('button', { name: 'Submitting…' })).toBeDisabled();
  });
});

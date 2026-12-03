import { Doc } from '@docs/plugin-sdk';
import { AppWrapper } from '@docs/plugin-sdk/testing';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { LtiDocumentItem } from '../LtiDocumentItem';
import {
  Body,
  Emphasized,
  ErrorText,
  Layout,
  PageTitle,
  SmallText,
} from '../styled';
const doc = (title: string, updatedAt = '2026-01-02T10:30:00Z') =>
  ({
    id: 'doc-1',
    title,
    link_reach: 'restricted',
    is_favorite: false,
    updated_at: updatedAt,
    abilities: {},
  }) as unknown as Doc;

describe('<LtiDocumentItem />', () => {
  it('renders the title and the last-update date', () => {
    render(<LtiDocumentItem doc={doc('Algebra')} />, { wrapper: AppWrapper });

    expect(screen.getByText('Algebra')).toBeInTheDocument();
    expect(screen.getByRole('time')).toHaveAttribute(
      'dateTime',
      '2026-01-02T10:30:00Z',
    );
    // A readable date ("Jan 2, 2026"), not the numeric default of the locale.
    expect(screen.getByRole('time')).toHaveTextContent(
      new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(
        new Date('2026-01-02T10:30:00Z'),
      ),
    );
  });

  it('hides the date in the chosen-document mode', () => {
    render(<LtiDocumentItem doc={doc('Algebra')} hideDate />, {
      wrapper: AppWrapper,
    });

    expect(screen.getByText('Algebra')).toBeInTheDocument();
    expect(screen.queryByRole('time')).not.toBeInTheDocument();
  });

  it('hides the date without requiring an updated_at on the doc', () => {
    render(
      <LtiDocumentItem
        doc={{ id: 'doc-1', title: 'Algebra' } as unknown as Doc}
        hideDate
      />,
      { wrapper: AppWrapper },
    );

    expect(screen.getByText('Algebra')).toBeInTheDocument();
    expect(screen.queryByRole('time')).not.toBeInTheDocument();
  });

  it('renders only the title when the doc has no updated_at', () => {
    render(
      <LtiDocumentItem
        doc={{ id: 'doc-1', title: 'Algebra' } as unknown as Doc}
      />,
      { wrapper: AppWrapper },
    );

    expect(screen.getByText('Algebra')).toBeInTheDocument();
    expect(screen.queryByRole('time')).not.toBeInTheDocument();
  });

  it('marks the selected row for assistive tech', () => {
    const { container } = render(
      <LtiDocumentItem doc={doc('Algebra')} isSelected />,
      { wrapper: AppWrapper },
    );

    expect(container.querySelector('[aria-selected]')).toHaveAttribute(
      'aria-selected',
      'true',
    );
  });

  it('leaves an unselected row unmarked', () => {
    const { container } = render(<LtiDocumentItem doc={doc('Algebra')} />, {
      wrapper: AppWrapper,
    });

    expect(container.querySelector('[aria-selected]')).toBeNull();
  });

  it('renders a hostile title as literal text, never HTML', () => {
    render(<LtiDocumentItem doc={doc('<script>alert("xss")</script>')} />, {
      wrapper: AppWrapper,
    });

    expect(
      screen.getByText('<script>alert("xss")</script>'),
    ).toBeInTheDocument();
    expect(document.querySelector('script')).not.toBeInTheDocument();
  });
});

describe('shared layout and text wrappers', () => {
  it('renders the layout container and the text primitives', () => {
    render(
      <Layout>
        <PageTitle>Heading</PageTitle>
        <Body>Secondary body</Body>
        <Emphasized>Emphasized line</Emphasized>
        <SmallText>Small secondary text</SmallText>
        <ErrorText>An error</ErrorText>
      </Layout>,
      { wrapper: AppWrapper },
    );

    expect(screen.getByText('Heading')).toBeInTheDocument();
    expect(screen.getByText('Secondary body')).toBeInTheDocument();
    expect(screen.getByText('Emphasized line')).toBeInTheDocument();
    expect(screen.getByText('Small secondary text')).toBeInTheDocument();
    expect(screen.getByText('An error')).toBeInTheDocument();
  });
});

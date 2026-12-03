/**
 * LTI 1.3 e2e.
 *
 * Exercises the real Docs LTI tool flow against the fake LMS (the
 * `compose-e2e.yml` service `fake-lms`, exposed on localhost:8084) running
 * on a second origin. The Docs backend is the `impress:backend-lti` image, built
 * with the LTI plugin installed from this repository's package (advertised under
 * the `docs.third_party_apps` entry point; see `make docs-images`), and an
 * `LTI_PLATFORMS` entry for the fake LMS (see the `e2e/compose-e2e.lti.yml`
 * overlay).
 *
 * The fake LMS signs id_tokens with its own key and exposes a test control
 * endpoint (`POST /api/setup/`, `GET /api/state/`) so a test can point an
 * activity at a Docs URL and change an activity's `sub`/`role` between
 * scenarios — see `src/backend/lti/fake_lms/server.py`.
 *
 * The platform matches users on their email: an activity that sends no email
 * is a course-scoped `ghost` (derived from the LMS subject + context), one
 * that sends the email of an existing Docs account is a matched user. Ghosts
 * can only create documents through deep linking; the *pasted-URL activation
 * screen* needs a matched owner/administrator, so those
 * scenarios use the Docs account the Playwright session is logged in as.
 *
 * Not covered here (documented, not claimed): probe failure → new-tab
 * fallback (Chromium accepts the partitioned cookie), deactivating a link in
 * the Django admin, two users collaborating and images in the embedded view.
 */
import {
  APIRequestContext,
  Browser,
  Page,
  expect,
  test,
} from '@playwright/test';

import { createDoc } from 'docs-e2e/utils-common';

const LMS_URL = 'http://localhost:8084';

const SHOTS_DIR =
  process.env.LTI_E2E_SHOTS_DIR ?? 'test-results/lti-screenshots';
const shotCounts = new Map<string, number>();
const slug = (text: string) =>
  text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 60);

/**
 * Save a screenshot of the step just verified, in a folder per test and
 * numbered in the order of the steps, for `make e2e` to gather in a gallery.
 */
const shot = async (page: Page, label: string) => {
  const info = test.info();
  const count = (shotCounts.get(info.testId) ?? 0) + 1;
  shotCounts.set(info.testId, count);
  await page.screenshot({
    path: `${SHOTS_DIR}/${slug(info.title)}/${String(count).padStart(2, '0')}-${slug(label)}.png`,
  });
};

/**
 * The LTI flows run in a browser with no Docs session, like a real LMS user's
 * browser. A top-level LTI launch replaces the Docs session the browser sends
 * (documented limitation of the new-tab fallback), so it must never run with
 * the shared logged-in session of the other e2e specs: it would invalidate it
 * for every test that follows.
 */
test.use({ storageState: { cookies: [], origins: [] } });

/**
 * Point an activity at a Docs URL by configuring the fake LMS. `role` is
 * "Instructor" or "Learner".
 */
const configureActivity = async (
  request: APIRequestContext,
  key: string,
  config: {
    sub?: string;
    email?: string | null;
    role?: 'Instructor' | 'Learner';
    /** The whole `roles` claim, in order: a user may hold several roles. */
    roles?: ('Instructor' | 'Learner')[];
    target_link_uri?: string;
    /** The BCP 47 `locale` the LMS sends as `launch_presentation.locale`. */
    locale?: string;
  } = {},
) => {
  const res = await request.post(`${LMS_URL}/api/setup/`, {
    data: { activities: { [key]: config } },
  });
  expect(res.ok()).toBeTruthy();
};

/** Read an activity's current configuration from the fake LMS state. */
const readActivity = async (request: APIRequestContext, key: string) => {
  const res = await request.get(`${LMS_URL}/api/state/`);
  expect(res.ok()).toBeTruthy();
  const state = await res.json();
  return state.activities[key];
};

/** The Docs iframe the fake LMS embeds an activity in (`course_view`). */
const docsFrame = (page: Page) => page.frameLocator('iframe[name="docs"]');

/**
 * Drive the LTI deep-link flow to *create* a new document for an activity,
 * record its original Docs URL on the activity, and activate it by launching
 * the activity once as the same (ghost) instructor. Returns the created
 * Docs document URL (e.g. `http://localhost:8085/docs/<uuid>/`).
 *
 * Deep link `create` is the only action a ghost can take on the picker —
 * "use"/"duplicate" are disabled for ghosts because they own no documents.
 */
const deepLinkCreateAndActivate = async ({
  page,
  request,
  course,
  activity,
  title,
  mode,
  sub,
  locale,
}: {
  page: Page;
  request: APIRequestContext;
  course: string;
  activity: string;
  title: string;
  mode: 'collaborative' | 'handout';
  sub: string;
  locale?: string;
}) => {
  // The deep-linking (and later activating) ghost must carry the instructor
  // role so the pending row is consumed at launch (step 1, ghosts included).
  await configureActivity(request, `${course}:${activity}`, {
    sub,
    role: 'Instructor',
    ...(locale ? { locale } : {}),
  });

  // Start the deep-link flow: sets the LMS cookie, redirects into Docs.
  await page.goto(
    `${LMS_URL}/course/${course}/dl/launch/?activity=${activity}`,
  );

  const deepLinkHeading = page.getByRole('heading', {
    name: 'Configure the Docs activity',
  });
  await expect(deepLinkHeading).toBeVisible({ timeout: 20000 });
  await shot(page, 'Deep link page');

  // Title, access mode, keep action=create, submit.
  await page.getByLabel('Activity title').fill(title);
  await page.getByRole('combobox', { name: 'Access mode' }).click();
  await page
    .getByRole('option', {
      name: mode === 'handout' ? 'Handout' : 'Collaborative',
    })
    .click();

  const submitButton = page.getByRole('button', {
    name: 'Add the activity to the course',
  });
  await expect(submitButton).toBeEnabled({ timeout: 10000 });
  await submitButton.click();

  // The signed deep-link response is auto-posted to the LMS, which records
  // the activity's Docs URL and shows the confirmation page.
  await expect(
    page.getByRole('heading', { name: 'Activity added' }),
  ).toBeVisible({ timeout: 20000 });
  await shot(page, 'Activity added');

  const activityState = await readActivity(request, `${course}:${activity}`);
  const url = activityState.target_link_uri as string;
  expect(url).toMatch(/\/docs\/[0-9a-f-]{36}\/$/);
  // The content item URL is the original Docs URL.
  expect(url.startsWith('http://localhost:8085/docs/')).toBeTruthy();

  // The selecting instructor's *first* launch activates the pending link.
  await page.goto(`${LMS_URL}/course/${course}/launch/?activity=${activity}`);

  return url;
};

test.describe('LTI embedded launch', () => {
  test('deep-links a new doc, records the original Docs URL, and a reader opens it read-only', async ({
    page,
    request,
  }) => {
    // Set up a fresh document for reader-activity (handout mode) and activate
    // it as a ghost instructor.
    await deepLinkCreateAndActivate({
      page,
      request,
      course: 'course-reader',
      activity: 'reader-activity',
      title: 'Reader handout',
      mode: 'handout',
      sub: 'instructor-reader',
    });

    // Flip the same activity to its learner launch.
    await configureActivity(request, 'course-reader:reader-activity', {
      sub: 'learner-reader',
      role: 'Learner',
    });

    await page.goto(
      `${LMS_URL}/course/course-reader/view/?activity=reader-activity`,
    );
    const frame = docsFrame(page);

    // The learner lands on the launched document inside the LMS iframe, on
    // the embedded layout: an editor renders and the share entry is gone.
    await expect(frame.getByRole('main')).toBeVisible({
      timeout: 20000,
    });
    await shot(page, 'Docs page');
    await expect(frame.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');
    await expect(frame.getByRole('button', { name: 'Share' })).toHaveCount(0);
  });

  test('an editor opens a collaborative doc and its new sub-doc, both embedded', async ({
    page,
    request,
  }) => {
    const url = await deepLinkCreateAndActivate({
      page,
      request,
      course: 'course-editor',
      activity: 'editor-activity',
      title: 'Editor doc',
      mode: 'collaborative',
      sub: 'instructor-editor',
    });
    const docId = url.match(/\/docs\/([0-9a-f-]{36})\/$/)![1];

    // The activating instructor, logged in by the launch, goes through the
    // entry page to /docs/<docId>/, embedded, with the collaborative editor.
    // Create a sub-doc from within the editor and open it.
    // Wait for the URL only, the editor below proves the page loaded.
    await page.waitForURL(
      new RegExp(`^http://localhost:8085/docs/${docId}/?$`),
      {
        timeout: 20000,
        waitUntil: 'commit',
      },
    );
    await expect(page.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');

    const editor = page.locator('.ProseMirror');
    await editor.click();
    await page.keyboard.press('Enter');
    await page.keyboard.type('/');
    const suggestionMenu = page.locator('.bn-suggestion-menu');
    await suggestionMenu.getByText('New sub-doc', { exact: true }).click();

    // The new sub-doc opens embedded too: no share button.
    await expect(page).toHaveURL(
      new RegExp(`/docs/(?!${docId})[0-9a-f-]{36}/$`),
      { timeout: 20000 },
    );
    await expect(page.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');
    await expect(page.getByRole('button', { name: 'Share' })).toHaveCount(0);
  });
});

test.describe('LTI state binding through the platform storage', () => {
  test('a launch works when the LMS offers lti_storage_target (postMessage storage)', async ({
    page,
    request,
  }) => {
    await deepLinkCreateAndActivate({
      page,
      request,
      course: 'course-storage',
      activity: 'storage-activity',
      title: 'Storage doc',
      mode: 'collaborative',
      sub: 'instructor-storage',
    });
    await configureActivity(request, 'course-storage:storage-activity', {
      sub: 'learner-storage',
      role: 'Learner',
    });

    // `storage=1`: the LMS login initiation carries `lti_storage_target`, so
    // Docs stores the OIDC state in the LMS window (lti.put_data) and reads it
    // back at launch (lti.get_data) instead of server-side, inside the iframe.
    await page.goto(
      `${LMS_URL}/course/course-storage/view/?activity=storage-activity&storage=1`,
    );
    const frame = docsFrame(page);
    await expect(frame.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');
  });
});

test.describe('LTI waiting state', () => {
  test('a learner launching before the instructor-activated launch sees "waiting for your instructor"', async ({
    page,
    request,
  }) => {
    // Deep-link create a document for course-dl but do NOT launch it as the
    // instructor: the pending row is created but never activated.
    await configureActivity(request, 'course-dl:dl-activity', {
      sub: 'instructor-1',
      role: 'Instructor',
    });
    await page.goto(
      `${LMS_URL}/course/course-dl/dl/launch/?activity=dl-activity`,
    );
    await expect(
      page.getByRole('heading', { name: 'Configure the Docs activity' }),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'Configure the Docs activity');
    await page.getByLabel('Activity title').fill('Pending doc');
    await page
      .getByRole('button', { name: 'Add the activity to the course' })
      .click();
    await expect(
      page.getByRole('heading', { name: 'Activity added' }),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'Activity added');

    // A different learner launches the same activity before any instructor
    // activation: the pending row is not theirs, so they wait.
    await configureActivity(request, 'course-dl:dl-activity', {
      sub: 'learner-pending',
      role: 'Learner',
    });

    await page.goto(`${LMS_URL}/course/course-dl/view/?activity=dl-activity`);
    const frame = docsFrame(page);
    // The waiting page is served framed by the backend.
    await expect(
      frame.getByText(
        'This activity is waiting for your instructor to open it for the first time.',
      ),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'This activity is waiting for your instructor to open it for the first time.');
  });
});

/**
 * A document owned by the Docs account of the shared e2e login, and that
 * account's email (the LMS user is matched on it). Created in its own browser
 * context so the LTI flows never touch that login.
 */
const createOwnedDoc = async (
  browser: Browser,
  browserName: string,
  title: string,
) => {
  const context = await browser.newContext({
    storageState: test.info().project.use.storageState as string,
  });
  try {
    const page = await context.newPage();
    await page.goto('http://localhost:3000/');
    await createDoc(page, title, browserName, 1);
    await page.waitForURL(/\/docs\/[0-9a-f-]{36}\//);
    const docId = page.url().match(/\/docs\/([0-9a-f-]{36})\//)![1];
    const me = await page.request.get(
      'http://localhost:8071/api/v1.0/users/me/',
    );
    expect(me.ok()).toBeTruthy();
    const { email } = await me.json();
    return { docId, email: email as string };
  } finally {
    await context.close();
  }
};

test.describe('LTI with a matched instructor (pasted Docs URL)', () => {
  test('activates a pasted URL with a chosen mode, then a learner reads it', async ({
    page,
    request,
    browser,
    browserName,
  }) => {
    const { docId, email } = await createOwnedDoc(
      browser,
      browserName,
      'lti-pasted',
    );
    const docUrl = `http://localhost:8085/docs/${docId}/`;

    // An instructor matched to the owner pastes the Docs URL in the LMS.
    await configureActivity(request, 'course-collab:shared-activity', {
      sub: 'instructor-pasted',
      email,
      role: 'Instructor',
      target_link_uri: docUrl,
    });
    await page.goto(
      `${LMS_URL}/course/course-collab/launch/?activity=shared-activity`,
    );

    // First launch: the activation plugin page asks for the mode.
    await expect(
      page.getByRole('combobox', { name: 'Access mode' }),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'Access mode');
    await page.getByRole('combobox', { name: 'Access mode' }).click();
    await page.getByRole('option', { name: 'Handout' }).click();
    await page.getByRole('button', { name: 'Activate' }).click();
    await page.waitForURL(
      new RegExp(`^http://localhost:8085/docs/${docId}/?$`),
      {
        timeout: 20000,
        waitUntil: 'commit',
      },
    );
    await expect(page.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');
    // No Docs onboarding for an embedded document.
    await expect(page.getByText('Discover Docs')).toHaveCount(0);

    // A learner of the same activity now gets in, read-only (Handout).
    await configureActivity(request, 'course-collab:shared-activity', {
      sub: 'learner-pasted',
      email: null,
      role: 'Learner',
    });
    await page.goto(
      `${LMS_URL}/course/course-collab/view/?activity=shared-activity`,
    );
    const frame = docsFrame(page);
    await expect(frame.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');
    await expect(frame.locator('.ProseMirror')).toHaveAttribute(
      'contenteditable',
      'false',
    );
  });

  test('a copied activity is pending until an owner instructor opens it', async ({
    page,
    request,
    browser,
    browserName,
  }) => {
    const { docId, email } = await createOwnedDoc(
      browser,
      browserName,
      'lti-copied',
    );
    const docUrl = `http://localhost:8085/docs/${docId}/`;

    // The copy in another course points at the same Docs URL; a learner
    // opens it before any instructor did: they wait.
    await configureActivity(request, 'course-copy:copied-activity', {
      sub: 'learner-copy',
      email: null,
      role: 'Learner',
      target_link_uri: docUrl,
    });
    await page.goto(
      `${LMS_URL}/course/course-copy/view/?activity=copied-activity`,
    );
    await expect(
      docsFrame(page).getByText(
        'This activity is waiting for your instructor to open it for the first time.',
      ),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'This activity is waiting for your instructor to open it for the first time.');

    // The owner instructor opens the copy in the new course and activates it.
    await configureActivity(request, 'course-copy:copied-activity', {
      sub: 'instructor-copy',
      email,
      role: 'Instructor',
    });
    await page.goto(
      `${LMS_URL}/course/course-copy/launch/?activity=copied-activity`,
    );
    await expect(
      page.getByRole('combobox', { name: 'Access mode' }),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'Access mode');
    await page.getByRole('button', { name: 'Activate' }).click();
    await page.waitForURL(
      new RegExp(`^http://localhost:8085/docs/${docId}/?$`),
      {
        timeout: 20000,
        waitUntil: 'commit',
      },
    );

    // The learner now opens the same document.
    await configureActivity(request, 'course-copy:copied-activity', {
      sub: 'learner-copy',
      email: null,
      role: 'Learner',
    });
    await page.goto(
      `${LMS_URL}/course/course-copy/view/?activity=copied-activity`,
    );
    await expect(docsFrame(page).locator('.ProseMirror')).toBeVisible({
      timeout: 30000,
    });
    await shot(page, 'document');
  });

  test('an instructor listed after a learner role still activates', async ({
    page,
    request,
    browser,
    browserName,
  }) => {
    const { docId, email } = await createOwnedDoc(
      browser,
      browserName,
      'lti-roles',
    );

    // The LMS sends the user's roles as a list, learner first: the standard
    // does not order them, and the instructor role must still count.
    await configureActivity(request, 'course-collab:shared-activity-b', {
      sub: 'instructor-two-roles',
      email,
      roles: ['Learner', 'Instructor'],
      target_link_uri: `http://localhost:8085/docs/${docId}/`,
    });
    await page.goto(
      `${LMS_URL}/course/course-collab/launch/?activity=shared-activity-b`,
    );

    // Activation screen (a learner would be told to wait), then the document.
    await expect(
      page.getByRole('combobox', { name: 'Access mode' }),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'Access mode');
    await page.getByRole('button', { name: 'Activate' }).click();
    await page.waitForURL(
      new RegExp(`^http://localhost:8085/docs/${docId}/?$`),
      {
        timeout: 20000,
        waitUntil: 'commit',
      },
    );
    await expect(page.locator('.ProseMirror')).toBeVisible({ timeout: 30000 });
    await shot(page, 'document');
  });
});

/**
 * Read the shared e2e account's email and interface language in a fresh,
 * non-embedded context, so `/users/me/` returns the profile language rather
 * than an embedded-session one.
 */
const sharedAccount = async (browser: Browser) => {
  const context = await browser.newContext({
    storageState: test.info().project.use.storageState as string,
  });
  try {
    const page = await context.newPage();
    const me = await page.request.get(
      'http://localhost:8071/api/v1.0/users/me/',
    );
    expect(me.ok()).toBeTruthy();
    const { email, language } = await me.json();
    return { email: email as string, language: language as string | null };
  } finally {
    await context.close();
  }
};

test.describe('LTI launch language', () => {
  test('a German launch renders the embedded document in German and leaves the profile language alone', async ({
    page,
    request,
    browser,
  }) => {
    const { email, language: profileLanguage } = await sharedAccount(browser);

    // Deep-link create and activate a handout doc as a ghost instructor with
    // no locale, so the picker and the first launch keep the default language.
    await deepLinkCreateAndActivate({
      page,
      request,
      course: 'course-instructor',
      activity: 'instructor-activity',
      title: 'Locale doc',
      mode: 'handout',
      sub: 'instructor-locale',
    });

    // A matched learner then opens the same doc; the LMS sends the German
    // `launch_presentation.locale`, so the embedded Docs session renders in
    // German (de → de-de) without ever writing the user's profile.
    await configureActivity(request, 'course-instructor:instructor-activity', {
      sub: 'learner-locale',
      email,
      role: 'Learner',
      locale: 'de',
    });

    await page.goto(
      `${LMS_URL}/course/course-instructor/view/?activity=instructor-activity`,
    );
    const frame = docsFrame(page);
    await expect(frame.locator('.ProseMirror')).toBeVisible({
      timeout: 30000,
    });
    await shot(page, 'document');
    // The whole Docs interface (plugin page included) switches to German.
    await expect(frame.locator('html')).toHaveAttribute('lang', 'de');
    await expect(frame.getByRole('button', { name: 'Share' })).toHaveCount(0);

    // The launch only set the embedded-session language: the profile
    // language, read back outside the embedded session, is unchanged.
    const after = await sharedAccount(browser);
    expect(after.language).toBe(profileLanguage);
    expect(after.language).not.toBe('de-de');
  });

  test('a German launch words the waiting page in German too', async ({
    page,
    request,
  }) => {
    // The waiting page runs outside an embedded session: the backend carries
    // the launch language to it in the query string.
    await configureActivity(request, 'course-waiting-locale:waiting-activity', {
      sub: 'instructor-waiting-locale',
      role: 'Instructor',
    });
    await page.goto(
      `${LMS_URL}/course/course-waiting-locale/dl/launch/?activity=waiting-activity`,
    );
    await expect(
      page.getByRole('heading', { name: 'Configure the Docs activity' }),
    ).toBeVisible({ timeout: 20000 });
    await page.getByLabel('Activity title').fill('Waiting locale doc');
    await page
      .getByRole('button', { name: 'Add the activity to the course' })
      .click();
    await expect(
      page.getByRole('heading', { name: 'Activity added' }),
    ).toBeVisible({ timeout: 20000 });

    // A learner launches it, in German, before any instructor activation.
    await configureActivity(
      request,
      'course-waiting-locale:waiting-activity',
      { sub: 'learner-waiting-locale', role: 'Learner', locale: 'de' },
    );

    await page.goto(
      `${LMS_URL}/course/course-waiting-locale/view/?activity=waiting-activity`,
    );
    const frame = docsFrame(page);
    await expect(
      frame.getByText(
        'Diese Aktivität wartet darauf, dass Ihr Kursleiter sie zum ersten Mal öffnet.',
      ),
    ).toBeVisible({ timeout: 20000 });
    await shot(page, 'Waiting page in German');
  });
});

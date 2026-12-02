"""
Does the dashboard actually RUN?

`node --check` proves a file parses. It cannot see a ReferenceError to a
function that was never defined, or an insertBefore against a node that is not
yet in the DOM — and both shipped in one day:

  * reviews.js called load(), which does not exist in that module. It would
    have thrown on every successful merge and undo, AFTER the write had
    committed, so the data was correct while the screen appeared to hang.
  * browse.js inserted the column bar before a <table> wrapper it had not yet
    appended, which threw during render and left Browse showing
    "Couldn't load startups". Reported by the owner, not by any check here.

Both are invisible to syntax checking and obvious the moment a page is loaded,
so this loads the pages.

Skipped when the API is not running — it is a smoke test against the live
dashboard, not a unit test, and a missing server is not a test failure.
"""
import os
import urllib.error
import urllib.request

import pytest

# HUBDRIVE_SMOKE_BASE points the test at a second copy of the API (e.g. one
# started from a working tree on :8765) instead of the live one.
BASE = os.environ.get("HUBDRIVE_SMOKE_BASE", "http://localhost:8000")
VIEWS = ["browse", "reviews", "overview", "ingestion", "sources", "regional", "guide", "activity", "trash", "ask", "usecases",
         "people"]


def _api_up() -> bool:
    try:
        with urllib.request.urlopen(f"{BASE}/health", timeout=4) as r:
            return r.status == 200
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _api_up(), reason="dashboard API not running")


# Everyone signs in (Dec 2026). The pages are loaded as a throwaway admin,
# made directly in the database for this module and removed after it. Not
# "pytest…": tests/conftest.py removes those after every single test.
SMOKE = "smoke-test@example.invalid"
SMOKE_SIGNIN = "smoke-signin@example.invalid"
SMOKE_PASSWORD = "smoke test long password"


def _remove_smoke_people():
    from database.connection import SessionLocal
    from database.models import AuditEvent, Person
    db = SessionLocal()
    try:
        db.query(Person).filter(Person.email.like("smoke-%@example.invalid")).delete(synchronize_session=False)
        db.query(AuditEvent).filter(AuditEvent.user_name.like("smoke-%@example.invalid")).delete(
            synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _set_up(email, role="admin"):
    """A person who has finished setup → (Person, session token)."""
    import time
    from database.connection import SessionLocal
    from processing import accounts
    db = SessionLocal()
    try:
        person, invite = accounts.add_person(db, email, "", role, by="smoke test")
        code = accounts.code_at(person.totp_secret, int(time.time() // accounts.STEP))
        person, token = accounts.accept_invite(db, invite, SMOKE_PASSWORD, code)
        db.refresh(person)          # the commit expired it; read it before letting go
        db.expunge(person)
        return person, token
    finally:
        db.close()


class _SignedIn:
    """The browser, with every new context already signed in."""

    def __init__(self, browser, state):
        self.browser, self.state, self._contexts = browser, state, []

    def new_context(self, **kw):
        ctx = self.browser.new_context(storage_state=self.state, **kw)
        self._contexts.append(ctx)
        return ctx

    def new_page(self, **kw):
        return self.new_context(**kw).new_page()

    def close(self):
        for ctx in self._contexts:
            try:
                ctx.close()
            except Exception:
                pass


@pytest.fixture(scope="module")
def browser():
    import time
    pw = pytest.importorskip("playwright.sync_api")
    _remove_smoke_people()
    _, token = _set_up(SMOKE)
    state = {"cookies": [{"name": "hubdrive_session", "value": token, "domain": "localhost", "path": "/",
                          "httpOnly": True, "secure": False, "sameSite": "Lax", "expires": time.time() + 3600}],
             "origins": []}
    try:
        with pw.sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            signed_in = _SignedIn(b, state)
            yield signed_in
            signed_in.close()
            b.close()
    finally:
        _remove_smoke_people()


def test_signing_in_on_the_page_opens_the_dashboard(browser):
    from processing import accounts
    person, _ = _set_up(SMOKE_SIGNIN, "member")
    ctx = browser.browser.new_context()            # signed out
    page = ctx.new_page()
    page.goto(f"{BASE}/dashboard/#/browse", wait_until="networkidle", timeout=45000)
    page.wait_for_url("**/signin.html**", timeout=10000)
    page.fill("input[name=email]", SMOKE_SIGNIN)
    page.fill("input[name=password]", SMOKE_PASSWORD)
    if page.locator("input[name=code]").is_visible():      # only while settings.signin_phone_code is on
        page.fill("input[name=code]", accounts.code_at(person.totp_secret, person.totp_last_step + 1))
    page.click("button[type=submit]")
    page.wait_for_url("**/index.html#/browse", timeout=15000)
    page.wait_for_timeout(1500)
    shown = page.inner_text("#topbar-user")
    people_link = page.locator('a[data-route="people"]').is_visible()
    ctx.close()
    assert shown == SMOKE_SIGNIN
    assert not people_link, "members don't see the People page"


def test_the_setup_page_asks_for_a_password(browser):
    from database.connection import SessionLocal
    from processing import accounts
    db = SessionLocal()
    try:
        _, invite = accounts.add_person(db, "smoke-invite@example.invalid", "", "member", by="smoke test")
    finally:
        db.close()
    ctx = browser.browser.new_context()
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{BASE}/dashboard/setup.html#{invite}", wait_until="networkidle", timeout=45000)
    page.wait_for_selector("#setup-form:not([hidden])", timeout=10000)
    email = page.inner_text("#setup-email")
    address = page.url
    phone_asked = page.locator("#setup-phone").is_visible()
    qr_shown = page.locator("#setup-qr svg").count() > 0
    ctx.close()
    from config import settings
    assert not errors and email == "smoke-invite@example.invalid"
    assert invite not in address, "the one-time token leaves the address bar at once"
    assert phone_asked == qr_shown == settings.signin_phone_code, "the phone step only while codes are on"


def _fresh_page(browser):
    """
    A page with its own empty HTTP cache.

    The browser fixture is module-scoped, so pages share a cache — and the
    dashboard's ES modules are cached aggressively. After editing a .js file
    a test could keep exercising the PREVIOUS version and pass (or, worse,
    fail against code that is already fixed on disk). A fresh context per
    test removes that whole class of false result. Caller must close the
    returned context.
    """
    ctx = browser.new_context()
    return ctx, ctx.new_page()


def _load(browser, route):
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(f"console.error: {m.text}")
            if m.type == "error" else None)
    page.goto(f"{BASE}/dashboard/#/{route}", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(2500)
    body = page.inner_text("body")
    page.close()
    return errors, body


@pytest.mark.parametrize("route", VIEWS)
def test_view_loads_without_a_runtime_error(browser, route):
    errors, body = _load(browser, route)
    assert not errors, f"{route} raised: {errors[:3]}"
    # The banner the owner actually saw. A view can render with zero JS errors
    # and still be showing a failure message from a caught exception.
    assert "Couldn't load" not in body, f"{route} shows a load-failure banner"


def test_browse_renders_rows_and_the_column_picker(browser):
    """
    The specific regression: Browse threw during render, so the table never
    appeared at all.
    """
    page = browser.new_page()
    page.goto(f"{BASE}/dashboard/#/browse", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3500)
    rows = page.locator("table.table tbody tr").count()
    picker = page.locator("#col-toggle").count()
    page.close()
    assert rows > 0, "Browse rendered no rows"
    assert picker == 1, "the Columns button is missing"


def test_per_field_controls_render_and_history_loads(browser):
    """
    Per-field resolve: each field in a grouped review gets its own Apply /
    Reject and an expandable history. Clicking into a group and opening the
    history panel is the part `node --check` cannot see — the toggle fetches
    and renders on demand, so a bad selector or a bad response shape only
    shows up here.

    Skips rather than fails when the queue has no grouped field_update rows
    left: an empty inbox is a good outcome, not a broken dashboard.
    """
    ctx, page = _fresh_page(browser)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(f"console.error: {m.text}")
            if m.type == "error" else None)

    page.goto(f"{BASE}/dashboard/#/reviews", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3000)

    # Grouped (field_update) rows only — singles have no per-field controls.
    page.select_option("#f-type", "field_update")
    page.wait_for_timeout(3000)

    rows = page.locator("#review-list .row-item, #review-list [data-entry-id]")
    if rows.count() == 0:
        ctx.close()
        pytest.skip("no pending grouped field_update reviews to exercise")

    rows.first.click()
    page.wait_for_timeout(1800)

    apply_btns = page.locator("[data-apply-field]").count()
    reject_btns = page.locator("[data-reject-field]").count()
    toggles = page.locator("[data-history-toggle]")

    assert apply_btns > 0, "no per-field Apply button rendered"
    assert reject_btns == apply_btns, "Apply/Reject buttons are not paired per field"

    # Open the history panel — the on-demand fetch + render path.
    toggles.first.click()
    page.wait_for_timeout(2000)
    panel_text = page.locator("[data-history-panel]").first.inner_text()

    ctx.close()
    assert not errors, f"per-field controls raised: {errors[:3]}"
    assert "loading…" not in panel_text, "history panel never resolved"
    assert "Couldn't load history" not in panel_text, f"history fetch failed: {panel_text[:120]}"


def test_merge_field_by_field_actually_renders(browser):
    """
    The reported bug: clicking "Merge field by field…" showed a spinner
    forever. draw() was defined and then only re-entered from its own
    show-matching-fields toggle, so it was never called once — the preview
    request succeeded and nothing consumed it. Zero JS errors, zero syntax
    errors, permanently blank screen.

    So this clicks the button and asserts the table is really on screen.
    """
    ctx, page = _fresh_page(browser)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(f"console.error: {m.text}")
            if m.type == "error" else None)

    page.goto(f"{BASE}/dashboard/#/reviews", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3000)
    page.select_option("#f-type", "possible_duplicate")
    page.wait_for_timeout(3000)

    rows = page.locator("#review-list [data-entry-id]")
    merge_btn = None
    for i in range(min(rows.count(), 8)):
        rows.nth(i).click()
        page.wait_for_timeout(1200)
        if page.locator("#merge-fields-btn").count():
            merge_btn = page.locator("#merge-fields-btn")
            break
    if merge_btn is None:
        ctx.close()
        pytest.skip("no pending duplicate with an incoming record to merge")

    merge_btn.click()
    page.wait_for_timeout(2500)

    body = page.inner_text("body")
    has_table = page.locator("#m-go").count()      # the merge submit button
    ctx.close()

    assert not errors, f"merge screen raised: {errors[:3]}"
    assert has_table == 1, "merge screen never rendered past the spinner"
    assert "Merge field by field" in body, "merge screen heading missing"
    assert "NaN" not in body, "a NaN% bar rendered in the evidence panel"


def test_field_pick_survives_the_background_poll(browser):
    """
    The 10s poll repaints the detail pane. An unsubmitted radio pick used to
    be reset to its default on that repaint — silent loss of work. Pick a
    non-default candidate, wait past a poll tick, and check it is still picked.
    """
    ctx, page = _fresh_page(browser)
    page.goto(f"{BASE}/dashboard/#/reviews", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3000)
    page.select_option("#f-type", "field_update")
    page.wait_for_timeout(3000)

    rows = page.locator("#review-list [data-entry-id]")
    if rows.count() == 0:
        ctx.close()
        pytest.skip("no grouped field_update reviews")
    rows.first.click()
    page.wait_for_timeout(1500)

    reject = page.locator('input[type="radio"][value="__reject__"]').first
    if reject.count() == 0:
        ctx.close()
        pytest.skip("no field picker in this group")
    reject.check()
    name = reject.get_attribute("name")
    page.wait_for_timeout(12000)   # > one 10s poll tick

    still = page.locator(f'input[name="{name}"][value="__reject__"]').first.is_checked()
    ctx.close()
    assert still, "the poll repaint reset an unsubmitted field pick"


def test_recent_merges_are_listed_with_an_undo_button(browser):
    """
    The nightly job merges without asking, so 'every merge can be undone' is
    only true if the button is where a person will look. It was missing: the
    only Undo was a bar that appeared after a MANUAL merge, and the card even
    claimed otherwise. Skips when nothing has been merged yet.
    """
    ctx, page = _fresh_page(browser)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{BASE}/dashboard/#/reviews", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3500)
    if page.locator("#merge-list").count() == 0:
        ctx.close()
        pytest.skip("no merges have happened yet")
    page.locator("#merge-list summary").click()
    page.wait_for_timeout(500)
    undo_buttons = page.locator("[data-undo-merge]").count()
    visible = page.locator("#merge-list [data-undo-merge]").first.is_visible()
    ctx.close()
    assert not errors, f"merge list raised: {errors[:3]}"
    assert undo_buttons > 0 and visible, "the merge list has no visible Undo button"


def test_browse_deduplicate_panel_previews_all_and_selected(browser):
    """
    The Deduplicate button: opens a panel, offers All / Only-selected, and a
    Preview that writes nothing. Deliberately NEVER clicks the merge button —
    this runs against the live database, and applying would merge real records.
    """
    ctx, page = _fresh_page(browser)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
    page.goto(f"{BASE}/dashboard/#/browse", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3500)

    page.locator("#dedup-toggle").click()
    assert page.locator("#dedup-panel").inner_text().strip(), "the panel did not open"
    # nothing selected yet: 'Only the selected' must be unavailable
    assert page.locator('input[name="dd-scope"][value="selected"]').is_disabled()

    page.locator("#dd-preview").click()
    page.wait_for_selector("#dedup-panel :text('safe to merge')", timeout=60000)
    all_text = page.locator("#dedup-panel").inner_text()
    assert "of " in all_text and "records" in all_text

    # select one row: the option unlocks and a selected-scope preview works
    page.locator("table.table tbody tr .row-select").first.check()
    page.wait_for_timeout(600)
    assert not page.locator('input[name="dd-scope"][value="selected"]').is_disabled()
    assert "Only the 1 selected" in page.locator("#dedup-panel").inner_text()
    page.locator('input[name="dd-scope"][value="selected"]').check()
    page.locator("#dd-preview").click()
    page.wait_for_selector("#dedup-panel :text('safe to merge')", timeout=60000)

    # changing the selection must discard the preview, so a stale one can't be applied
    page.locator("table.table tbody tr .row-select").nth(1).check()
    page.wait_for_timeout(600)
    assert page.locator("#dd-apply").count() == 0, "a preview survived a selection change"
    ctx.close()
    assert not errors, f"deduplicate panel raised: {errors[:3]}"


def test_duplicates_show_one_row_per_company_with_a_column_per_copy(browser):
    """27 Oct 2026: a company seen several times is ONE inbox row, and opening
    it shows every copy as a column with a pick per field."""
    ctx, page = _fresh_page(browser)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{BASE}/dashboard/#/reviews", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3000)
    groups = page.locator("[data-entry-id^='dup:']")
    if not groups.count():
        ctx.close()
        pytest.skip("no pending duplicates to show")
    groups.first.click()
    page.wait_for_timeout(2500)
    copies = page.locator("#dg-table thead th").count() - 1
    picks = page.locator("#dg-table .dg-pick").count()
    ctx.close()
    assert not errors, errors[:3]
    assert copies >= 2 and picks > 0


def test_every_list_has_range_select_and_esc_clears(browser):
    """The common list behaviour (selection.js) on every view that lists rows."""
    for route in ("reviews", "browse", "regional", "onepager"):
        ctx, page = _fresh_page(browser)
        page.goto(f"{BASE}/dashboard/#/{route}", wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(3000)
        if page.locator(".row-select:visible").count() < 3:
            ctx.close()
            continue
        page.locator(".row-select:visible").nth(0).click()
        page.locator(".row-select:visible").nth(2).click(modifiers=["Shift"])
        page.wait_for_timeout(400)
        ticked = sum(page.locator(".row-select:visible").nth(i).is_checked() for i in range(3))
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        left = sum(page.locator(".row-select:visible").nth(i).is_checked() for i in range(3))
        ctx.close()
        assert ticked == 3, f"{route}: Shift+click did not select the range"
        assert left == 0, f"{route}: Esc did not clear the selection"


def test_browse_search_ranks_and_never_blanks_the_table(browser):
    """27 Oct 2026: typing keeps the table on screen and shows best matches
    first; a typo still finds the startup."""
    ctx, page = _fresh_page(browser)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{BASE}/dashboard/#/browse", wait_until="networkidle", timeout=45000)
    page.wait_for_selector("table.table tbody tr", timeout=15000)
    import re
    names = page.locator("table.table tbody tr td.cell-company strong").all_inner_texts()
    name = next((n for n in names if re.fullmatch(r"[A-Za-z]{6,}", n)), None)
    if name is None:
        ctx.close()
        pytest.skip("no plain one-word name on the first page to search for")
    page.click("#q-input")
    page.keyboard.type(name[:-1], delay=40)            # one letter short: still found
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('#results-region').innerText.includes('results for')",
                           timeout=10000)
    assert page.locator("table.table").count() == 1, "the results table vanished"
    assert "best match first" in page.inner_text("#results-region")
    ctx.close()
    assert not errors, errors[:3]


# ── Narrow windows and quiet polls (11 Nov 2026) ─────────────────────────────
# The shell had min-width: 1100px, so a smaller window pushed Refresh, Export,
# "Next →", "Create draft" … off the right edge; and the 10s/15s polls rebuilt
# pages whose data had not changed (scroll reset, detail pane flashing, and
# over TeamViewer the whole screen re-sent).

_CUT_OFF = """() => {
  const vw = document.documentElement.clientWidth;
  const out = [];
  for (const e of document.querySelectorAll('#view button, #view select, #view input, .topbar button')) {
    if (e.offsetParent === null || e.type === 'checkbox') continue;
    let p = e.parentElement, inScrollBox = false;
    while (p && p !== document.body) {
      const ox = getComputedStyle(p).overflowX;
      if ((ox === 'auto' || ox === 'scroll') && p.scrollWidth > p.clientWidth + 1) { inScrollBox = true; break; }
      p = p.parentElement;
    }
    if (!inScrollBox && e.getBoundingClientRect().right > vw + 1)
      out.push((e.innerText || e.placeholder || e.getAttribute('aria-label') || e.tagName).trim().slice(0, 30));
  }
  return {pageW: document.documentElement.scrollWidth, vw, out};
}"""


@pytest.mark.parametrize("width", [1024, 800])
def test_nothing_is_cut_off_in_a_narrow_window(browser, width):
    ctx = browser.new_context(viewport={"width": width, "height": 700})
    page = ctx.new_page()
    problems = {}
    for route in VIEWS + ["onepager"]:
        page.goto(f"{BASE}/dashboard/#/{route}", wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(1500)
        r = page.evaluate(_CUT_OFF)
        if r["out"] or r["pageW"] > r["vw"]:
            problems[route] = r
    ctx.close()
    assert not problems, f"controls off the right edge at {width}px: {problems}"


def test_the_menu_opens_and_closes_in_a_narrow_window(browser):
    ctx = browser.new_context(viewport={"width": 800, "height": 700})
    page = ctx.new_page()
    page.goto(f"{BASE}/dashboard/#/overview", wait_until="networkidle", timeout=45000)
    nav = page.locator('.nav__item[data-route="sources"]')
    assert not nav.is_visible(), "below 900px the sidebar starts closed"
    page.click("#menu-btn")
    page.wait_for_timeout(400)
    assert nav.is_visible(), "☰ opens the sidebar"
    nav.click()
    page.wait_for_timeout(600)
    on_sources = page.evaluate("location.hash") == "#/sources"
    closed = not page.evaluate("document.body.classList.contains('nav-open')")
    ctx.close()
    assert on_sources and closed, "choosing a page navigates and closes the menu"


def test_an_unchanged_poll_does_not_redraw_the_open_review(browser):
    ctx, page = _fresh_page(browser)
    page.goto(f"{BASE}/dashboard/#/reviews", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(3000)
    if page.locator("#review-list [data-entry-id]").count() == 0:
        ctx.close()
        pytest.skip("no pending reviews")
    page.evaluate("document.querySelector('#review-detail').firstElementChild.dataset.probe = 'kept'")
    page.wait_for_timeout(12000)   # > one 10s poll tick
    kept = page.evaluate("!!document.querySelector('#review-detail [data-probe=\"kept\"]')")
    ctx.close()
    assert kept, "the background poll rebuilt the open review although nothing changed"


def test_the_menu_button_only_appears_in_a_narrow_window(browser):
    shown = {}
    for width in (1280, 1024, 800):
        ctx = browser.new_context(viewport={"width": width, "height": 700})
        page = ctx.new_page()
        page.goto(f"{BASE}/dashboard/#/overview", wait_until="networkidle", timeout=45000)
        shown[width] = page.locator("#menu-btn").is_visible()
        ctx.close()
    assert shown == {1280: False, 1024: False, 800: True}, shown


# ── Deutsch / English and the GT Hub look (Dec 2026) ─────────────────────────

def test_the_language_switch_turns_the_page_german_and_back(browser):
    ctx = browser.new_context(locale="en-US")
    page = ctx.new_page()
    page.goto(f"{BASE}/dashboard/#/overview", wait_until="networkidle", timeout=45000)
    assert page.locator("#topbar-title").inner_text() == "Overview"
    with page.expect_navigation():
        page.click(".lang button:text-is('DE')")
    page.wait_for_load_state("networkidle")
    german = (page.locator("#topbar-title").inner_text(),
              page.locator('.nav__item[data-route="trash"] .nav__label').inner_text(),
              page.evaluate("document.documentElement.lang"))
    page.reload(wait_until="networkidle")
    kept = page.locator("#topbar-title").inner_text()
    with page.expect_navigation():
        page.click(".lang button:text-is('EN')")
    page.wait_for_load_state("networkidle")
    back = page.locator("#topbar-title").inner_text()
    ctx.close()
    assert german == ("Übersicht", "Papierkorb", "de")
    assert kept == "Übersicht", "the choice is remembered"
    assert back == "Overview"


def test_a_german_browser_gets_the_sign_in_page_in_german(browser):
    ctx = browser.browser.new_context(locale="de-DE")      # not signed in
    page = ctx.new_page()
    page.goto(f"{BASE}/dashboard/signin.html", wait_until="networkidle", timeout=45000)
    title = page.locator("#signin-form .gate__title").inner_text()
    setup_shown = page.locator("#setup-needed").is_visible()
    ctx.close()
    assert title == "Anmelden"
    assert not setup_shown, "a hidden box stays hidden ([hidden] beats .stack)"


def test_the_gt_hub_colours_hold_in_both_themes(browser):
    seen = {}
    for scheme in ("light", "dark"):
        ctx = browser.new_context(color_scheme=scheme)
        page = ctx.new_page()
        page.goto(f"{BASE}/dashboard/#/overview", wait_until="networkidle", timeout=45000)
        seen[scheme] = page.evaluate("""() => ({
            ground: getComputedStyle(document.body).backgroundColor,
            active: getComputedStyle(document.querySelector('.nav__item.is-active')).backgroundColor,
            text: getComputedStyle(document.querySelector('.nav__item.is-active')).color,
            font: getComputedStyle(document.body).fontFamily })""")
        ctx.close()
    lime, black = "rgb(215, 241, 89)", "rgb(0, 0, 0)"
    assert seen["dark"]["ground"] == black and seen["light"]["ground"] != black
    for scheme in seen:
        assert seen[scheme]["active"] == lime and seen[scheme]["text"] == black, scheme
        assert seen[scheme]["font"].startswith('"Work Sans"'), scheme

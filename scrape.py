from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.webdriver import WebDriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException

import os, shutil, time, random
from urllib.parse import urlparse
from datetime import date, datetime


from helpers import url_path_join

BASE_URL = 'https://www.btwb.com'

def _extract_workout_id_from_href(href: str | None) -> int | None:
    """
    Extract the workout id from a workout link.

    Some links end in `/edit`, e.g. `/workouts/123/edit`. We take the last numeric
    path segment instead of naively splitting on `/` and taking the tail.
    """
    if not href:
        return None

    try:
        path = urlparse(href).path or ""
    except Exception:
        path = href

    parts = [p for p in path.split("/") if p]
    for p in reversed(parts):
        if p.isdigit():
            return int(p)
    return None

def _events_to_workouts(events):
    workouts: dict[int, str] = {}
    for event in events:
        try:
            link = event.find_element(By.TAG_NAME, 'a').get_attribute('href')
            workout_id = _extract_workout_id_from_href(link)
            if workout_id is None:
                continue
            description = event.find_element(By.CLASS_NAME, 'description_track_event').text
            workouts[workout_id] = description
        except Exception:
            continue
    return workouts

def _wait_for_plan_loaded(driver: WebDriver, timeout_s: int = 20) -> str:
    """
    Wait until the plan page has loaded enough for scraping.

    This is intentionally conservative: we wait for document readiness plus
    the key panels used by our element locators.
    """
    def _detect_state(d: WebDriver) -> str | None:
        # If we got bounced to signin (expired session), handle upstream.
        try:
            if "/signin" in (d.current_url or ""):
                return "signin"
        except Exception:
            pass

        # Prefer DOM checks over readyState == complete (often too strict for JS apps).
        left_ok = False
        center_ok = False
        try:
            left_ok = len(d.find_elements(By.CLASS_NAME, "plan-left-panel")) > 0
            center_ok = len(d.find_elements(By.CLASS_NAME, "plan-center-panel")) > 0
        except Exception:
            pass
        if left_ok and center_ok:
            return "plan"

        # Heuristic: obvious server error pages sometimes have a different title/markup.
        try:
            title = (d.title or "").lower()
            if "internal server error" in title or title.strip() == "500":
                return "server_error"
        except Exception:
            pass

        return None

    # Wait until the DOM is at least interactive, then wait for either plan DOM or a known alternate state.
    WebDriverWait(driver, timeout_s).until(
        lambda d: (d.execute_script("return document.readyState") in ("interactive", "complete"))
    )
    state = WebDriverWait(driver, timeout_s).until(lambda d: _detect_state(d))
    return str(state)

def launch_driver(headless: bool = True, width: int = 1800, height: int = 800) -> WebDriver:
    """launch the selenium Chrome driver"""
    chromedriver_path = os.environ.get("CHROMEDRIVER_PATH") or shutil.which("chromedriver")
    if chromedriver_path:
        service = Service(chromedriver_path)
    else:
        # Fallback (useful on dev machines); less ideal for serverless/container runs
        service = Service(ChromeDriverManager().install())

    ## set driver options
    options = Options()
    if headless:
        options.add_argument("--headless=new")
    options.add_argument(f"--window-size={width},{height}")
    # Recommended for Cloud Run / containerized Chrome
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")

    chrome_bin = os.environ.get("CHROME_BIN") or shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("chromium-browser")
    if chrome_bin:
        options.binary_location = chrome_bin

    ## Initialize the Chrome browser instance using the automatically managed driver
    driver = webdriver.Chrome(service=service, options=options)
    return driver  

def login_to_btwb(
    driver: WebDriver,
    login: str | None = None,
    password: str | None = None,
    *,
    timeout_s: int = 30,
):
    if login is None:
        login = os.environ.get("BTWB_LOGIN")
    if password is None:
        password = os.environ.get("BTWB_PASSWORD")
    if not login or not password:
        raise ValueError(
            "Missing BTWB credentials. Set environment variables BTWB_LOGIN and BTWB_PASSWORD "
            "or pass login=... and password=... explicitly."
        )

    ## navigate to login page
    driver.get(url_path_join(BASE_URL, 'signin'))

    ## wait for input elements to load
    form = WebDriverWait(driver, timeout_s).until(
        EC.visibility_of_element_located((By.TAG_NAME, 'form'))
    )
    input_elements = form.find_elements(By.TAG_NAME, 'input')

    ## enter user login information into the bar
    login_inputs = [ie for ie in input_elements if (ie.get_attribute('name') or '').find('login') != -1]
    assert len(login_inputs) == 1, 'cannot find login input bar'
    login_inputs[0].send_keys(login)

    ## enter password into the bar
    password_inputs = [ie for ie in input_elements if (ie.get_attribute('name') or '').find('password') != -1]
    assert len(password_inputs) == 1, 'cannot find password input bar'
    password_inputs[0].send_keys(password)

    ## click the signin button
    commit_inputs = [ie for ie in input_elements if (ie.get_attribute('name') or '').find('commit') != -1]
    assert len(commit_inputs) == 1, 'cannot find signin button'
    commit_inputs[0].click()

    ## find the member name
    member_name_element = WebDriverWait(driver, timeout_s).until(
        EC.visibility_of_element_located((By.CLASS_NAME, 'name'))
    )
    member_name = member_name_element.text

    ## extract the member id from the link
    link = member_name_element.find_element(By.TAG_NAME, 'a').get_attribute('href')
    member_id = int(link.split('/')[-1])

    return member_id, member_name

def navigate_to_plan(
    driver: WebDriver,
    date: date | datetime | None = None
):
    """
    Navigate to the plan day page.
    """
    if date is not None and isinstance(date, datetime):
        date = date.date()

    path = ('plan', 'calendar', 'day')
    if date is not None:
        path += (date.year, date.month, date.day)
    
    url = url_path_join(BASE_URL, *path)
    driver.get(url)
    state = _wait_for_plan_loaded(driver, timeout_s=20)
    if state == "signin":
        # Session may have expired mid-run; re-login once.
        login_to_btwb(driver)
        driver.get(url)
        state = _wait_for_plan_loaded(driver, timeout_s=20)
    if state != "plan":
        raise RuntimeError(f"Unexpected page state while loading plan: {state}")

    return

def navigate_to_plan_retry(
    driver: WebDriver,
    date: date | datetime | None = None,
    *,
    max_attempts: int = 5,
    timeout_s: int = 20,
    base_sleep_s: float = 0.75,
):
    """
    Navigate to the plan day page with retries.

    Common transient failures here are slow loads/timeouts and occasional redirects
    back to signin (expired session). Selenium doesn't reliably expose HTTP status
    codes, so we treat certain DOM/URL states as retryable.
    """
    if date is not None and isinstance(date, datetime):
        date = date.date()

    path = ("plan", "calendar", "day")
    if date is not None:
        path += (date.year, date.month, date.day)

    url = url_path_join(BASE_URL, *path)
    last_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            driver.get(url)
            state = _wait_for_plan_loaded(driver, timeout_s=timeout_s)

            if state == "signin":
                login_to_btwb(driver)
                driver.get(url)
                state = _wait_for_plan_loaded(driver, timeout_s=timeout_s)

            if state != "plan":
                raise RuntimeError(f"Unexpected page state while loading plan: {state}")

            return
        except (TimeoutException, StaleElementReferenceException) as e:
            last_exc = e
        except Exception as e:
            last_exc = e

        try:
            driver.refresh()
        except Exception:
            pass

        sleep_s = min(10.0, base_sleep_s * (2 ** (attempt - 1)))
        sleep_s += random.uniform(0.0, 0.35)
        time.sleep(sleep_s)

    raise RuntimeError(f"Failed to load plan page for {date} ({url})") from last_exc

def _get_personal_track_checkbox(driver: WebDriver):
    """
    Locate the personal-track checkbox robustly.

    Approach:
    - Find the "Personal Track" label in the left panel
    - Read its `for` attribute (input id)
    - Re-find that checkbox directly by id (avoids iterating many stale inputs)
    """
    last_exc: Exception | None = None
    deadline = time.time() + 10

    while time.time() < deadline:
        try:
            side_panel = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.CLASS_NAME, 'plan-left-panel'))
            )

            track_labels = side_panel.find_elements(By.CLASS_NAME, 'form-check-label')
            personal_track_labels = [label for label in track_labels if 'Personal Track' in label.text]
            if len(personal_track_labels) != 1:
                time.sleep(0.05)
                continue

            checkbox_id = personal_track_labels[0].get_attribute('for')
            if not checkbox_id:
                time.sleep(0.05)
                continue

            checkbox = driver.find_element(By.ID, checkbox_id)
            return checkbox
        except (StaleElementReferenceException, TimeoutException) as e:
            last_exc = e
            time.sleep(0.05)

    raise Exception('cannot find personal track checkbox') from last_exc

def _activate_personal_track(driver: WebDriver):
    checkbox = _get_personal_track_checkbox(driver)
    checkbox_id = checkbox.get_attribute('id')
    assert checkbox_id, 'personal track checkbox missing id'

    # Avoid stale element issues by re-finding the checkbox after UI updates.
    if not checkbox.is_selected():
        checkbox.click()

    WebDriverWait(driver, 10).until(lambda d: d.find_element(By.ID, checkbox_id).is_selected())
    track_id = checkbox_id.split('_')[-1]
    return int(track_id)

def _find_personal_track(driver: WebDriver):
    # Ensure the checkbox is checked so the personal track appears.
    _activate_personal_track(driver)

    # Find the dropdown toggle whose text contains "Personal Track", then return its enclosing
    # token-list container. This is much less brittle than scanning every div and asserting.
    dropdown = driver.find_element(
        By.XPATH,
        (
            "//div[contains(@class,'plan-center-panel')]"
            "//div[contains(@data-controller,'popup') and contains(@data-controller,'token-list')]"
            "//div[@data-bs-toggle='dropdown' and contains(normalize-space(.), 'Personal Track')]"
        ),
    )
    personal_track = dropdown.find_element(
        By.XPATH,
        "./ancestor::div[contains(@data-controller,'popup') and contains(@data-controller,'token-list')][1]",
    )
    return personal_track

def _find_personal_track_retry(
    driver: WebDriver,
    max_attempts: int = 6,
    base_sleep_s: float = 0.5,
    refresh_each_attempt: bool = True,
    ):
    personal_track = None
    last_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            state = _wait_for_plan_loaded(driver, timeout_s=20)
            if state == "signin":
                login_to_btwb(driver)
                continue
            if state != "plan":
                raise RuntimeError(f"Unexpected page state while finding personal track: {state}")
            personal_track = _find_personal_track(driver)
            return personal_track
        except (StaleElementReferenceException, TimeoutException, AssertionError) as e:
            last_exc = e
        except Exception as e:
            # Treat unknown selenium/UI errors as retryable here; caller decides when to give up.
            last_exc = e

        if refresh_each_attempt:
            try:
                driver.refresh()
            except Exception:
                pass

        # Exponential backoff with a sensible cap.
        sleep_s = min(8.0, base_sleep_s * (2 ** (attempt - 1)))
        time.sleep(sleep_s)

    raise Exception('Failed to find personal track') from last_exc

def _parse_personal_track_workouts(driver):
    _activate_personal_track(driver)

    center_panel = WebDriverWait(driver, 10).until(
        EC.presence_of_element_located((By.CLASS_NAME, 'plan-center-panel'))
    )
    calendar_track_events = center_panel.find_elements(By.CLASS_NAME, 'calendar_track_event')
    
    completed_events = []
    for event in calendar_track_events:
        spans = event.find_elements(By.TAG_NAME, 'span')
        if any('badge' in span.get_attribute('class') for span in spans):
            completed_events.append(event)

    workouts = _events_to_workouts(completed_events)
    return workouts

def get_personal_track_workouts(
    driver: WebDriver,
    *,
    max_attempts: int = 4,
    base_sleep_s: float = 0.5,
):
    """
    Return a map of workout_id -> description for the day's Personal Track.

    We used to locate a specific token-list dropdown labeled "Personal Track".
    In practice, that label is not always present, but the events are still in the
    center panel. This implementation activates the Personal Track checkbox and
    then scrapes the visible track events from the plan center panel, retrying a
    few times on transient UI timing issues.
    """
    last_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            workouts = _parse_personal_track_workouts(driver)
            # If there are truly no events, treat it as an empty day; but allow a couple
            # quick retries in case the UI is still rendering.
            if workouts:
                return workouts
            if attempt >= 2:
                return {}
        except (StaleElementReferenceException, TimeoutException) as e:
            last_exc = e
        except Exception as e:
            last_exc = e

        try:
            driver.refresh()
        except Exception:
            pass

        sleep_s = min(8.0, base_sleep_s * (2 ** (attempt - 1)))
        sleep_s += random.uniform(0.0, 0.25)
        time.sleep(sleep_s)

    # Fall back to the prior behavior (may still succeed on some layouts).
    try:
        personal_track = _find_personal_track_retry(driver)
        events = [
            d for d in personal_track.find_elements(By.TAG_NAME, 'div')
            if d.get_attribute('data-controller') == 'plan--popup-menu'
        ]
        workouts = _events_to_workouts(events)
        if workouts:
            return workouts
    except Exception as e:
        last_exc = last_exc or e

    raise Exception('Failed to find personal track') from last_exc

def get_workouts_for_day(
    driver: WebDriver,
    day: date,
):
    navigate_to_plan_retry(driver, day)
    workouts = get_personal_track_workouts(driver)
    return workouts
    
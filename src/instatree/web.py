"""Instagram as a `Source`, through the endpoints the website itself uses."""

import html
import json
import re
from collections.abc import Callable

import requests

from instatree.config import DEFAULT, FOLLOWER_PAGE_MAX
from instatree.models import Blocked, Person, PrivateAccount
from instatree.session import Pacer

_API = "https://www.instagram.com/api/v1"
_PAGE_ID = re.compile(r'"(?:profilePage_|profile_id":")(\d+)"')
_META = re.compile(r"<meta\s[^>]*>")
_ATTRIBUTE = re.compile(r'([\w:-]+)="([^"]*)"')
_COUNT = r"([\d.,]+[KMB]?)\s+"
_BIOGRAPHY = re.compile(r'"biography":("(?:[^"\\]|\\.)*")')
_SEARCH_PAGES = 3  # per follower search
_SUFFIXES = {"K": 10**3, "M": 10**6, "B": 10**9}
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
)
# Like the Follower Export Tool: these statuses are worth waiting out.
_RETRY = {429: "throttle", 565: "throttle", 572: "throttle", 502: "transient", 503: "transient", 504: "transient"}
_BLOCK_MARKERS = (
    "feedback_required",
    "checkpoint_required",
    "challenge_required",
    "login_required",
    "Please wait a few minutes",
)

Get = Callable[[str, dict], dict]
Page = Callable[[str], str]
OnPage = Callable[[list[Person], str | None], None]


def error_for(status: int, text: str) -> Exception | None:
    """The exception a response calls for, or None if it is fine."""
    ok = 200 <= status < 300
    # A private account that has not accepted the viewer (or no longer does).
    if "not authorized to view user" in text.lower():
        return PrivateAccount("not authorized to view user")
    if _failed(text):
        return Blocked(f"Instagram refused the request (HTTP {status})")
    if ok:
        return None
    marker = next((m for m in _BLOCK_MARKERS if m in text), None)
    if marker:
        # "Please wait a few minutes" is Instagram's own rate limit; the others need a person.
        retry = "throttle" if marker == "Please wait a few minutes" else None
        return Blocked(f"Instagram says {marker} (HTTP {status})", retry)
    if status == 404:
        return KeyError("not found on Instagram")
    return Blocked(f"HTTP {status} from Instagram", _RETRY.get(status))


def _failed(text: str) -> bool:
    try:
        body = json.loads(text)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("status") == "fail"


def http_get(session: requests.Session) -> Get:
    """A `get(url, params)` over `session` that returns parsed JSON."""

    def get(url: str, params: dict) -> dict:
        try:
            response = session.get(url, params=params, timeout=30)
            if error := error_for(response.status_code, response.text):
                raise error
            return response.json()
        except requests.RequestException as error:
            # The type only: request errors can quote headers or URLs.
            raise Blocked(f"request failed: {type(error).__name__}", "transient") from None

    return get


def http_page(session: requests.Session) -> Page:
    """A `page(url)` that loads a page the way a browser tab does."""
    navigate = {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "none",
    }

    def page(url: str) -> str:
        try:
            response = session.get(url, headers=navigate, timeout=30)
        except requests.RequestException as error:
            raise Blocked(f"request failed: {type(error).__name__}", "transient") from None
        if response.status_code == 404:
            raise KeyError(url)
        if error := error_for(response.status_code, ""):
            raise error
        return response.text

    return page


def new_web_session(cookies: dict) -> requests.Session:
    """A requests session that looks like the website in a browser."""
    session = requests.Session()
    for name, value in cookies.items():
        session.cookies.set(name, value, domain=".instagram.com")
    session.headers.update(
        {
            "user-agent": _USER_AGENT,
            "x-ig-app-id": "936619743392459",
            "x-requested-with": "XMLHttpRequest",
            "x-csrftoken": cookies.get("csrftoken", ""),
            "x-asbd-id": "198387",
            "x-ig-www-claim": "0",
            "x-instagram-ajax": "1",
            "referer": "https://www.instagram.com/",
            "accept": "application/json, text/plain, */*",
            "accept-language": "en-US,en;q=0.9",
            # Without these Instagram answers with its web page instead of the API.
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        }
    )
    return session


class WebSource:
    """`Source` backed by the website's JSON endpoints."""

    def __init__(
                self,
        get: Get,
        viewer: str,
        pacer: Pacer | None = None,
        page_size: int = DEFAULT.page_size,
        page: Page | None = None,
        viewer_id: str | None = None,
    ) -> None:
        self.viewer = viewer
        self.viewer_id = viewer_id  # the logged-in account, whose following list unlocks private ones
        self._readable: set[str] = set()
        self._get = get
        self._pacer = pacer
        self.pacer = pacer  # read by progress displays
        self._page_size = page_size
        self._page = page
        self._known: dict[str, Person] = {}

    def profile(self, key: str) -> Person:
        """Profile by id or username, without counts.

        Like the browser extension, this never calls the profile endpoints, which
        Instagram throttles far sooner than the follower lists.
        """
        if key.isdigit():
            return self._known.get(key) or Person(key, key)
        for person in self._known.values():
            if person.username.lower() == key.lower():
                return person
        return self._by_name(key)

    def followers(
        self, id: str, limit: int, on_page: OnPage | None = None, cursor: str | None = None
    ) -> list[Person]:
        """Up to `limit` followers, starting at `cursor`."""
        return self._people(id, "followers", limit, on_page, cursor)

    def following(self, id: str, on_page: OnPage | None = None, cursor: str | None = None) -> list[Person]:
        """Everyone the account follows, starting at `cursor`."""
        return self._people(id, "following", None, on_page, cursor)

    def search_followers(self, id: str, query: str) -> list[Person]:
        """The followers the list's search box finds, some of them left out of the list itself."""
        self._check_visible(id)
        people: list[Person] = []
        cursor = None
        for _ in range(_SEARCH_PAGES):
            params: dict = {"count": 50, "query": query, "search_surface": "follow_list_page"}
            if cursor:
                params["max_id"] = cursor
            page, cursor = self._user_page(f"friendships/{id}/followers", params)
            people += page
            if not cursor:
                break
        return people

    def remember(self, person: Person) -> None:
        """Learn about a person listed in an earlier run."""
        self._known.setdefault(person.id, person)

    def details(self, id: str) -> Person | None:
        """Counts, full name, bio and picture from one load of the profile page."""
        known = self._known.get(id)
        if known is None or self._page is None:
            return None
        return _parse_profile(self._profile_page(known.username), known)

    def lookup(self, username: str) -> Person:
        """A person by username with everything their profile page says, from one load."""
        username = username.lower()
        if self._page is None:
            raise KeyError(username)
        page = self._profile_page(username)
        found = _page_person(page, username)
        person = _parse_profile(page, found) or found
        self._known[person.id] = person
        return person

    def _profile_page(self, username: str) -> str:
        return self._paced(lambda: self._page(f"https://www.instagram.com/{username}/"))

    def _request(self, path: str, params: dict) -> dict:
        return self._paced(lambda: self._get(f"{_API}/{path}/", params))

    def _paced(self, call: Callable):
        """One request after the pacer's wait; rate limits and hiccups are waited out and retried."""
        while True:
            if self._pacer:
                self._pacer.wait()
            try:
                result = call()
            except Blocked as error:
                if self._pacer and error.retry and self._pacer.back_off(error.retry):
                    continue
                raise
            if self._pacer:
                self._pacer.succeeded()
            return result

    def _by_name(self, username: str) -> Person:
        """The id from the profile page itself, a plain page load."""
        if self._page is None:
            raise KeyError(username)
        person = _page_person(self._profile_page(username), username)
        self._known[person.id] = person
        return person

    def allow_private(self, id: str) -> None:
        """Read this private account's lists: the viewer follows it."""
        self._readable.add(id)

    def _check_visible(self, id: str) -> None:
        """Raise `PrivateAccount` for private accounts the viewer is not known to follow.

        Lists do not say whether the viewer follows a private account; the cache
        works that out from the viewer's own following list and calls `allow_private`.
        """
        if id in self._readable or id == self.viewer_id:
            return
        person = self._known.get(id)
        if person and person.private and person.username.lower() != self.viewer.lower():
            raise PrivateAccount(person.username)

    def _people(
        self, id: str, kind: str, limit: int | None, on_page: OnPage | None, cursor: str | None
    ) -> list[Person]:
        self._check_visible(id)
        people: list[Person] = []
        while limit is None or len(people) < limit:
            size = min(self._page_size, FOLLOWER_PAGE_MAX) if kind == "followers" else self._page_size
            params: dict = {"count": size}
            if cursor:
                params["max_id"] = cursor
            page, cursor = self._user_page(f"friendships/{id}/{kind}", params)
            if limit is not None:
                page = page[: limit - len(people)]
            people += page
            if on_page:
                on_page(page, cursor)
            if not cursor:
                break
        return people

    def _user_page(self, path: str, params: dict) -> tuple[list[Person], str | None]:
        """One page of a user list, and where the next one starts."""
        response = self._request(path, params)
        try:
            page = [self._listed(user) for user in response["users"]]
        except (KeyError, TypeError) as error:
            raise _unexpected(error) from error
        return page, str(response.get("next_max_id") or "") or None

    def _listed(self, user: dict) -> Person:
        id = str(user.get("pk") or user["pk_id"])
        person = Person(
            id,
            user["username"],
            private=user.get("is_private", False),
            full_name=user.get("full_name") or None,
            pic_url=user.get("profile_pic_url"),
            verified=bool(user.get("is_verified", False)),
        )
        self._known[id] = person
        return person


def _page_person(page: str, username: str) -> Person:
    """Who a profile page is about: the id, and whether the account is private."""
    match = _PAGE_ID.search(page)
    if not match:
        raise KeyError(username)
    return Person(match.group(1), username, private=_is_private(page, username))


def _is_private(page: str, username: str) -> bool:
    """Only signs tied to this account count: the page also describes the viewer."""
    if any("This account is private" in text for text in _meta(page, "og:description", "description")):
        return True
    name = rf'"username":"{re.escape(username)}"'
    flag = r'"is_private":true'
    return bool(re.search(rf"{name}[^{{}}]*{flag}|{flag}[^{{}}]*{name}", page, re.IGNORECASE))


def _parse_profile(page: str, known: Person) -> Person | None:
    """What a profile page says about `known`, or None if it says nothing."""
    descriptions = _meta(page, "og:description", "description")
    counted = next((text for text in descriptions if "Followers" in text), "")
    followers = _count(counted, "Followers")
    following = _count(counted, "Following")
    handle = rf"\(@{re.escape(known.username)}\)"
    full_name = _first(rf"from (.+?) {handle}", descriptions)
    bio = _first(rf'{handle} on Instagram: "(.*)"', descriptions) or _embedded_bio(page)
    if followers is None and following is None and full_name is None and bio is None:
        return None
    return Person(
        known.id,
        known.username,
        followers,
        following,
        known.private or _is_private(page, known.username),
        full_name,
        next(iter(_meta(page, "og:image")), None) or None,
        bio=bio,
        verified=known.verified,
    )


def _meta(page: str, *names: str) -> list[str]:
    """The content of the meta tags called `names`, unescaped."""
    found = []
    for tag in _META.findall(page):
        attributes = dict(_ATTRIBUTE.findall(tag))
        if (attributes.get("property") or attributes.get("name")) in names:
            found.append(html.unescape(attributes.get("content", "")))
    return found


def _first(pattern: str, texts: list[str]) -> str | None:
    for text in texts:
        if match := re.search(pattern, text, re.IGNORECASE | re.DOTALL):
            return match.group(1)
    return None


def _embedded_bio(page: str) -> str | None:
    """The biography in the page's data, skipping the logged-in viewer's own."""
    for match in _BIOGRAPHY.finditer(page):
        if "PolarisViewer" not in page[max(0, match.start() - 3000) : match.start()]:
            return json.loads(match.group(1))
    return None


def _count(description: str, label: str) -> int | None:
    """'1,234' exactly; '1.2K' and '3M' approximately."""
    match = re.search(_COUNT + label, description)
    if not match:
        return None
    number = match.group(1).replace(",", "")
    scale = _SUFFIXES.get(number[-1], 1)
    return round(float(number.rstrip("KMB")) * scale)


def _unexpected(error: Exception) -> Blocked:
    return Blocked(f"unexpected response from Instagram: {type(error).__name__} {error}")

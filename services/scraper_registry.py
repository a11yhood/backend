"""The scrapers the backend can run.

Add a scraper by adding one entry to ``SCRAPERS`` (and a ``scrape_<name>`` method
on ``ScraperService``). The trigger and cron endpoints, the admin UI and the
auth checks all read from here.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ScraperInfo:
    name: str
    label: str
    # True: the scraper cannot run without an authorized OAuth token.
    requires_oauth: bool = False
    # True: a token is used when present (e.g. higher rate limits) but not needed.
    oauth_optional: bool = False
    has_search_terms: bool = True

    @property
    def uses_oauth(self) -> bool:
        return self.requires_oauth or self.oauth_optional


SCRAPERS: tuple[ScraperInfo, ...] = (
    ScraperInfo("github", "GitHub", oauth_optional=True),
    ScraperInfo("thingiverse", "Thingiverse", requires_oauth=True),
    ScraperInfo("ravelry", "Ravelry", requires_oauth=True),
)

SCRAPER_NAMES: frozenset[str] = frozenset(info.name for info in SCRAPERS)


def get_scraper(name: str) -> ScraperInfo | None:
    return next((info for info in SCRAPERS if info.name == name), None)


def is_scraper(name: str) -> bool:
    return name in SCRAPER_NAMES


def requires_oauth(name: str) -> bool:
    info = get_scraper(name)
    return bool(info and info.requires_oauth)


def uses_oauth(name: str) -> bool:
    info = get_scraper(name)
    return bool(info and info.uses_oauth)

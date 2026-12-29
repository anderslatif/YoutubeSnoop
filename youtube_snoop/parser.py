"""Parsing utilities for extracting metadata from titles and descriptions."""

import datetime
import re
from typing import Dict, List, Optional, Tuple


# A separator between artist, album and title. A hyphen needs spaces around it, so that
# names such as "Jay-Z" or "Sigur-Rós" are not split; an en or em dash does not.
SEPARATOR = r'(?:\s+-\s+|\s*[–—]\s*)'

# The last part of "Artist - Song - Remastered 2011" is a version of the song, not a song
# from the album "Song"
VERSION_PATTERN = re.compile(
    r'\b(?:remaster(?:ed)?|live|version|edit|mix|remix|mono|stereo|demo|acoustic|instrumental)\b',
    re.IGNORECASE
)


class MetadataParser:
    """Extract artist, album, track info from video/playlist titles."""

    # Common patterns for video titles. The three-part pattern comes first: the
    # two-part pattern would otherwise always match it.
    PATTERNS = [
        # "Artist - Album - Track"
        re.compile(rf'^(?P<artist>.+?){SEPARATOR}(?P<album>.+?){SEPARATOR}(?P<title>.+)$'),
        # "Artist - Song Title"
        re.compile(rf'^(?P<artist>.+?){SEPARATOR}(?P<title>.+)$'),
        # "01. Song Title" or "1. Song Title"
        re.compile(r'^\d+\.\s*(?P<title>.+)$'),
    ]

    # Patterns for playlist titles
    PLAYLIST_PATTERNS = [
        # "Artist - Album (Year)" or "Artist - Album [Year]"
        re.compile(rf'^(?P<artist>.+?){SEPARATOR}(?P<album>.+?)\s*[\(\[](?P<year>\d{{4}})[\)\]]'),
        # "Album (Year)" or "Album [Year]"
        re.compile(r'^(?P<album>.+?)\s*[\(\[](?P<year>\d{4})[\)\]]'),
        # "Artist - Album"
        re.compile(rf'^(?P<artist>.+?){SEPARATOR}(?P<album>.+)$'),
    ]

    @staticmethod
    def clean_artist_name(name: Optional[str]) -> str:
        """Remove the " - Topic" that YouTube adds to the channels it makes for artists."""
        return re.sub(r'\s+-\s+Topic$', '', (name or '').strip())

    @staticmethod
    def clean_title(title: str) -> str:
        """Remove common extra text from titles.

        Args:
            title: Raw title string

        Returns:
            Cleaned title
        """
        # Remove common suffixes
        suffixes = [
            r'\s*\(Official.*?\)',
            r'\s*\[Official.*?\]',
            r'\s*\(Audio\)',
            r'\s*\[Audio\]',
            r'\s*\(HD\)',
            r'\s*\[HD\]',
            r'\s*\(Lyric.*?\)',
            r'\s*\[Lyric.*?\]',
            r'\s*\(Full Album\)',
            r'\s*\[Full Album\]',
        ]

        for suffix in suffixes:
            title = re.sub(suffix, '', title, flags=re.IGNORECASE)

        title = title.strip()
        # A full stop after a closing quote: “Vaklbarn”. becomes “Vaklbarn”
        title = re.sub(r'([”"’\'»])\.$', r'\1', title)
        return title

    @staticmethod
    def parse_video_title(title: str) -> Dict[str, str]:
        """Parse artist and title from video title.

        Args:
            title: Video title

        Returns:
            Dictionary with parsed metadata
        """
        title = MetadataParser.clean_title(title)

        for pattern in MetadataParser.PATTERNS:
            match = pattern.match(title)
            if not match:
                continue
            parsed = match.groupdict()
            if 'album' in parsed and VERSION_PATTERN.search(parsed['title']):
                # "Artist - Song - Live": keep the version as part of the title
                return {'artist': parsed['artist'], 'title': f"{parsed['album']} - {parsed['title']}"}
            return parsed

        # If no pattern matches, return title as-is
        return {'title': title}

    @staticmethod
    def parse_playlist_title(title: str) -> Dict[str, str]:
        """Parse artist, album, year from playlist title.

        Args:
            title: Playlist title

        Returns:
            Dictionary with parsed metadata
        """
        for pattern in MetadataParser.PLAYLIST_PATTERNS:
            match = pattern.match(title)
            if match:
                return match.groupdict()

        # If no pattern matches, assume title is album name
        return {'album': title}

    # "Released on: 1980-03-01" (YouTube's auto-generated "Topic" uploads), "Release date: 1980"
    RELEASE_DATE_PATTERN = re.compile(
        r'\brelease(?:d| date)?(?:\s+on)?\s*[:\-]?\s*(?P<year>(?:19|20)\d{2})(?!\d)',
        re.IGNORECASE
    )
    # A year in brackets in a title: "Album (1980)" or "Album [1980]"
    TITLE_YEAR_PATTERN = re.compile(r'[\(\[](?P<year>(?:19|20)\d{2})[\)\]]')
    ANY_YEAR_PATTERN = re.compile(r'(?<!\d)(?P<year>(?:19|20)\d{2})(?!\d)')

    @staticmethod
    def suggest_year(
        titles: List[Optional[str]],
        descriptions: List[Optional[str]],
        upload_date: Optional[str]
    ) -> Tuple[str, Optional[str]]:
        """Suggest a release year and say how sure the suggestion is.

        In order: a year in brackets in a title, a release date in a description, any
        year in a description, the upload year. The upload year of an old release
        uploaded recently is decades too late, so it is only the last resort.

        Args:
            titles: Playlist or video titles to look in
            descriptions: Playlist or video descriptions to look in
            upload_date: Upload date in YYYYMMDD format

        Returns:
            The year, or '' if none was found, and a note for the prompt when the
            year should be checked (None when it came from a title or release date)
        """
        current_year = datetime.date.today().year

        def plausible(year: str) -> bool:
            return int(year) <= current_year

        for title in titles:
            for match in MetadataParser.TITLE_YEAR_PATTERN.finditer(title or ''):
                if plausible(match.group('year')):
                    return match.group('year'), None
        for description in descriptions:
            for match in MetadataParser.RELEASE_DATE_PATTERN.finditer(description or ''):
                if plausible(match.group('year')):
                    return match.group('year'), None
        for description in descriptions:
            for match in MetadataParser.ANY_YEAR_PATTERN.finditer(description or ''):
                if plausible(match.group('year')):
                    return match.group('year'), "found in the description, check it"
        upload_year = MetadataParser.extract_year_from_date(upload_date or '')
        if upload_year:
            return upload_year, "upload year, check it"
        return '', None

    @staticmethod
    def extract_year_from_date(date_str: str) -> Optional[str]:
        """Extract year from date string (e.g., '20231215').

        Args:
            date_str: Date string in YYYYMMDD format

        Returns:
            Year as string, or None
        """
        if date_str and len(date_str) >= 4:
            return date_str[:4]
        return None

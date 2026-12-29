"""Split a video that holds a whole album into one file per track.

The tracks come from the video's chapters or from a tracklist with timestamps in its
description.
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional
from youtube_snoop.parser import MetadataParser

# At least this many tracks are needed for a tracklist to be worth splitting on
MINIMUM_TRACK_COUNT = 2

# Track lengths in a description may add up to the video's length with this much
# difference, in seconds per track, for rounding and silence between tracks
DURATION_TOLERANCE_SECONDS_PER_TRACK = 3

TIMESTAMP = r'\(?\[?(?P<timestamp>(?:\d{1,2}:)?\d{1,2}:\d{2})\]?\)?'
TRACK_NUMBER = r'(?:\d{1,3}\s*[.)]\s*|\d{1,3}\s+[-–—]\s*)?'
SEPARATOR = r'\s*[-–—|:.]?\s*'

# "00:00 Title", "1. 00:00 - Title" or "[00:00] Title"
TIMESTAMP_FIRST = re.compile(rf'^\s*{TRACK_NUMBER}{TIMESTAMP}{SEPARATOR}(?P<title>.+?)\s*$')
# "1. Title 3:45" or "Title - 3:45" or "Title (3:45)"
TIMESTAMP_LAST = re.compile(rf'^\s*{TRACK_NUMBER}(?P<title>.+?){SEPARATOR}{TIMESTAMP}\s*$')


class Track(NamedTuple):
    """One track of a video, by its start and end in seconds."""
    title: str
    start: float
    # None means the end of the video
    end: Optional[float]

    @property
    def length(self) -> Optional[float]:
        return self.end - self.start if self.end is not None else None


def clean_track_title(title: str) -> str:
    """Clean a chapter or tracklist title the same way as a video title."""
    parsed = MetadataParser.parse_video_title(title)
    return parsed.get('title') or title.strip()


def tracks_from_chapters(chapters: Optional[List[Dict]], duration: Optional[float]) -> List[Track]:
    """Make tracks from the chapters yt-dlp lists for a video."""
    if not chapters or len(chapters) < MINIMUM_TRACK_COUNT:
        return []
    tracks = []
    for chapter in chapters:
        end = chapter.get('end_time')
        if end is not None and duration is not None and end >= duration:
            end = None
        tracks.append(Track(
            title=clean_track_title(chapter.get('title') or f"Track {len(tracks) + 1}"),
            start=float(chapter.get('start_time') or 0),
            end=float(end) if end is not None else None,
        ))
    return tracks


def parse_timestamp(timestamp: str) -> int:
    """Turn "1:02:03" or "3:45" into seconds."""
    seconds = 0
    for part in timestamp.split(':'):
        seconds = seconds * 60 + int(part)
    return seconds


def tracks_from_description(description: Optional[str], duration: Optional[float]) -> List[Track]:
    """Find a tracklist with timestamps in a video description.

    The timestamps are taken as start times when the first is 0:00 and each is later
    than the one before. Otherwise they are taken as track lengths when they add up
    to the length of the video.
    """
    if not description:
        return []

    best_entries: List[tuple] = []
    for pattern in (TIMESTAMP_FIRST, TIMESTAMP_LAST):
        entries = []
        for line in description.splitlines():
            match = pattern.match(line)
            if match:
                entries.append((match.group('title'), parse_timestamp(match.group('timestamp'))))
        if len(entries) > len(best_entries):
            best_entries = entries

    if len(best_entries) < MINIMUM_TRACK_COUNT:
        return []

    titles = [clean_track_title(title) for title, _ in best_entries]
    timestamps = [timestamp for _, timestamp in best_entries]

    increasing = all(earlier < later for earlier, later in zip(timestamps, timestamps[1:]))
    if timestamps[0] == 0 and increasing and (duration is None or timestamps[-1] < duration):
        starts = timestamps
    elif duration and abs(sum(timestamps) - duration) <= DURATION_TOLERANCE_SECONDS_PER_TRACK * len(timestamps):
        starts = [sum(timestamps[:index]) for index in range(len(timestamps))]
    else:
        return []

    ends: List[Optional[float]] = list(starts[1:]) + [None]
    return [Track(title, float(start), float(end) if end is not None else None)
            for title, start, end in zip(titles, starts, ends)]


def split_audio(source: Path, tracks: List[Track], output_dir: Path) -> List[Path]:
    """Cut an audio file into one FLAC file per track with ffmpeg.

    The audio is decoded and encoded again, which loses nothing with FLAC and cuts at
    the exact time rather than at the nearest frame.

    Returns:
        The track files, in track order
    """
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError("ffmpeg is needed to split the video into tracks, but it was not found")

    track_files = []
    for number, track in enumerate(tracks, 1):
        track_file = output_dir / f"{source.stem}_track_{number:03d}.flac"
        command = [ffmpeg, '-loglevel', 'error', '-y', '-i', str(source), '-ss', str(track.start)]
        if track.end is not None:
            command += ['-to', str(track.end)]
        # -map_metadata -1 drops the whole video's tags, so each track starts without them
        command += ['-map_metadata', '-1', '-c:a', 'flac', str(track_file)]
        subprocess.run(command, check=True)
        track_files.append(track_file)
    return track_files

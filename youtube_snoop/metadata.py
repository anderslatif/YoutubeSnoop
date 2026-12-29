"""Metadata extraction, prompting, and tagging functionality."""

from pathlib import Path
from typing import Dict, Optional, List, NamedTuple
import questionary
from questionary import Style
from mutagen.flac import FLAC
import musicbrainzngs
import click
from youtube_snoop.utils import configure_musicbrainz, create_track_filename

# A file matches a MusicBrainz track when their lengths differ by at most this many seconds
TRACK_LENGTH_TOLERANCE_SECONDS = 5


class ReleaseTrack(NamedTuple):
    """One track of a MusicBrainz release."""
    disc_number: int
    track_number: int
    title: str
    length_seconds: Optional[float]


class CorrectionResult(NamedTuple):
    """The outcome of the MusicBrainz correction."""
    # The release the user selected and applied, or None
    release_id: Optional[str]
    # The audio files in track order, with their paths after any renaming
    files: List[Path]


def release_tracks(release: Dict) -> List[ReleaseTrack]:
    """List the tracks of every disc of a MusicBrainz release, in order."""
    tracks = []
    for medium_index, medium in enumerate(release.get('medium-list', []), 1):
        disc_number = int(medium.get('position') or medium_index)
        for track_index, track in enumerate(medium.get('track-list', []), 1):
            recording = track.get('recording', {})
            length = track.get('length') or recording.get('length')
            tracks.append(ReleaseTrack(
                disc_number=disc_number,
                track_number=int(track.get('position') or track_index),
                # The title on this release, which can differ from the recording's title
                title=track.get('title') or recording.get('title', ''),
                length_seconds=int(length) / 1000 if length else None,
            ))
    return tracks


def release_genre(release: Dict) -> Optional[str]:
    """Take the most voted tag of a release and its release group as the genre.

    MusicBrainz tags are votes by users, so the most voted one is nearly always a genre
    ("alternative rock") rather than a description ("melancholic").
    """
    votes: Dict[str, int] = {}
    tag_lists = [release.get('tag-list', []), release.get('release-group', {}).get('tag-list', [])]
    for tag_list in tag_lists:
        for tag in tag_list:
            name = tag.get('name', '').strip()
            if name:
                votes[name] = votes.get(name, 0) + int(tag.get('count') or 0)
    if not votes:
        return None
    genre = max(votes, key=lambda name: votes[name])
    # Capitalise each word but leave the rest alone, so "80s pop" becomes "80s Pop", not "80S Pop"
    return ' '.join(word[:1].upper() + word[1:] for word in genre.split(' '))


def lengths_match(file_length: float, track: ReleaseTrack) -> bool:
    """Check that a file and a release track are the same length, within the tolerance."""
    return (
        track.length_seconds is not None
        and abs(file_length - track.length_seconds) <= TRACK_LENGTH_TOLERANCE_SECONDS
    )


def match_in_order(file_lengths: List[float], tracks: List[ReleaseTrack]) -> Optional[List[ReleaseTrack]]:
    """Match file N to track N when the counts are equal and every length matches."""
    if len(file_lengths) != len(tracks):
        return None
    if all(lengths_match(length, track) for length, track in zip(file_lengths, tracks)):
        return list(tracks)
    return None


def match_by_length(file_lengths: List[float], tracks: List[ReleaseTrack]) -> Optional[List[ReleaseTrack]]:
    """Match each file to the track closest in length.

    This works when the playlist is in another order or misses tracks. It fails when
    two files would get the same track or a file has no track of its length.
    """
    if len(file_lengths) > len(tracks):
        return None
    tracks_with_length = [track for track in tracks if track.length_seconds is not None]
    if not tracks_with_length:
        return None

    matched_tracks = []
    for length in file_lengths:
        closest = min(tracks_with_length, key=lambda track: abs(length - track.length_seconds))
        if not lengths_match(length, closest) or closest in matched_tracks:
            return None
        matched_tracks.append(closest)
    return matched_tracks


def format_length(seconds: Optional[float]) -> str:
    """Format a length in seconds as m:ss, or ?:?? when unknown."""
    if seconds is None:
        return "?:??"
    minutes, remaining_seconds = divmod(round(seconds), 60)
    return f"{minutes}:{remaining_seconds:02d}"


def year_question(suggestions: Dict[str, str]) -> str:
    """The year prompt, marked when the suggested year should be checked."""
    note = suggestions.get('year_note')
    return f"Year ({note}):" if note else "Year:"


class MetadataManager:
    """Handles metadata prompting and file tagging."""

    def __init__(self, interactive: bool = True):
        self.interactive = interactive
        configure_musicbrainz()
        # Bright style for important selections
        self.selection_style = Style([
            ('qmark', 'fg:#ff00ff bold'),       # Bright magenta question mark
            ('question', 'fg:#00ffff bold'),    # Bright cyan question
            ('answer', 'fg:#00ff00 bold'),      # Bright green answer
            ('pointer', 'fg:#ff00ff bold'),     # Bright magenta pointer
            ('highlighted', 'fg:#ffff00 bold'), # Bright yellow highlight
            ('selected', 'fg:#00ff00'),         # Green selected
        ])

    def prompt_album_info(self, suggestions: Dict[str, str]) -> Dict[str, str]:
        """Prompt user for album-level metadata.

        Args:
            suggestions: Dictionary with suggested values

        Returns:
            Dictionary with confirmed metadata (artist, album, year)
        """
        if not self.interactive:
            return suggestions

        artist = questionary.text(
            "Artist name:",
            default=suggestions.get('artist', '')
        ).ask()

        album = questionary.text(
            "Album name:",
            default=suggestions.get('album', '')
        ).ask()

        year = questionary.text(
            year_question(suggestions),
            default=suggestions.get('year', '')
        ).ask()

        return {
            'artist': artist,
            'album': album,
            'year': year
        }

    def prompt_single_video_info(self, suggestions: Dict[str, str], ask_album: bool = True) -> Dict[str, str]:
        """Prompt user for single video metadata.

        Args:
            suggestions: Dictionary with suggested values
            ask_album: Ask for the album too (audio downloads, which are tagged
                as an album of one track)

        Returns:
            Dictionary with confirmed metadata (artist, title, album, year)
        """
        if not self.interactive:
            return suggestions

        artist = questionary.text(
            "Artist name:",
            default=suggestions.get('artist', '')
        ).ask()

        title = questionary.text(
            "Song title:",
            default=suggestions.get('title', '')
        ).ask()

        album = None
        if ask_album:
            album = questionary.text(
                "Album name:",
                default=suggestions.get('album', '')
            ).ask()

        year = questionary.text(
            year_question(suggestions),
            default=suggestions.get('year', '')
        ).ask()

        return {
            'artist': artist,
            'title': title,
            'album': album,
            'year': year
        }

    def confirm(self, question: str, default: bool = True) -> bool:
        """Ask a yes or no question. Without interaction the default is the answer."""
        if not self.interactive:
            return default
        return bool(questionary.confirm(question, default=default).ask())

    def prompt_track_info(self, track_number: int, suggestion: str, auto_accept: bool = True) -> str:
        """Prompt user to confirm/edit track title.

        Args:
            track_number: Track number
            suggestion: Suggested track title
            auto_accept: If True, only prompt if suggestion seems unclear

        Returns:
            Confirmed track title
        """
        if not self.interactive:
            return suggestion

        # Auto-accept if the suggestion looks good (not empty, not just "Track N")
        if auto_accept and suggestion and not suggestion.startswith('Track '):
            return suggestion

        title = questionary.text(
            f"Track {track_number} title:",
            default=suggestion
        ).ask()

        return title

    def tag_flac(self, file_path: Path, metadata: Dict[str, str]):
        """Write metadata tags to FLAC file.

        Args:
            file_path: Path to FLAC file
            metadata: Dictionary containing tags (artist, albumartist, album, title,
                tracknumber, discnumber, date, genre). Empty values are not written.
        """
        audio = FLAC(file_path)

        for field in ('artist', 'albumartist', 'album', 'title', 'tracknumber', 'discnumber', 'date', 'genre'):
            value = metadata.get(field)
            # Leave a field out instead of writing an empty tag
            if value is None or str(value).strip() == '':
                continue
            audio[field] = str(value).strip()

        audio.save()

    def correct_metadata_interactive(self, path: Path, files: Optional[List[Path]] = None) -> CorrectionResult:
        """Search MusicBrainz and correct metadata for files in place.

        Args:
            path: Path to file or directory containing FLAC files
            files: The album's FLAC files in playlist order. Without it the
                folder's FLAC files are used, sorted by name.

        Returns:
            The release the user selected and applied, if any, and the files in
            track order with their current paths
        """
        if path.is_file():
            flac_files = [path]
        else:
            flac_files = list(files) if files is not None else sorted(path.glob('*.flac'))
        unchanged = CorrectionResult(None, flac_files)

        if not self.interactive or not flac_files:
            return unchanged

        # Get list of FLAC files
        if path.is_file():
            if path.suffix.lower() != '.flac':
                return unchanged
            # For single file, extract metadata
            audio = FLAC(path)
            artist = audio.get('artist', [''])[0]
            title = audio.get('title', [''])[0]
            album = audio.get('album', [''])[0]
        else:
            # For album, get metadata from first file
            audio = FLAC(flac_files[0])
            artist = audio.get('artist', [''])[0]
            album = audio.get('album', [''])[0]
            title = None

        if not artist or (not album and not title):
            click.echo("⚠️  No existing metadata found to search with")
            return unchanged

        # Search MusicBrainz
        click.echo(f"\n🔍 Searching MusicBrainz for: {artist} - {album or title}")

        try:
            if album:
                # Search for album/release
                results = musicbrainzngs.search_releases(
                    artist=artist,
                    release=album,
                    limit=5
                )

                if not results.get('release-list'):
                    click.echo("❌ No matches found on MusicBrainz")
                    return unchanged

                # Present options to user
                choices = []
                for release in results['release-list'][:5]:
                    artist_name = release.get('artist-credit', [{}])[0].get('artist', {}).get('name', 'Unknown')
                    release_name = release.get('title', 'Unknown')
                    date = release.get('date', 'Unknown year')
                    score = release.get('ext:score', '0')
                    label = f"{artist_name} - {release_name} ({date}) [Match: {score}%]"
                    choices.append((label, release))

                choices.append(("Skip - Keep current metadata", None))

                selected = questionary.select(
                    "Select the correct release:",
                    choices=[c[0] for c in choices],
                    style=self.selection_style
                ).ask()

                if not selected or selected.startswith("Skip"):
                    click.echo("⏭️  Skipping metadata correction")
                    return unchanged

                # Get the selected release
                selected_idx = [c[0] for c in choices].index(selected)
                release = choices[selected_idx][1]

                # Get full release details with recordings
                release_id = release['id']
                release_details = musicbrainzngs.get_release_by_id(
                    release_id,
                    # tags and release-groups give the tags of the release and of its
                    # release group, which the genre is taken from
                    includes=['recordings', 'artist-credits', 'tags', 'release-groups']
                )['release']


            else:
                # Search for single recording
                results = musicbrainzngs.search_recordings(
                    artist=artist,
                    recording=title,
                    limit=5
                )

                if not results.get('recording-list'):
                    click.echo("❌ No matches found on MusicBrainz")
                    return unchanged

                # Present options to user
                choices = []
                for recording in results['recording-list'][:5]:
                    artist_name = recording.get('artist-credit', [{}])[0].get('artist', {}).get('name', 'Unknown')
                    title_name = recording.get('title', 'Unknown')
                    score = recording.get('ext:score', '0')
                    label = f"{artist_name} - {title_name} [Match: {score}%]"
                    choices.append((label, recording))

                choices.append(("Skip - Keep current metadata", None))

                selected = questionary.select(
                    "Select the correct recording:",
                    choices=[c[0] for c in choices],
                    style=self.selection_style
                ).ask()

                if not selected or selected.startswith("Skip"):
                    click.echo("⏭️  Skipping metadata correction")
                    return unchanged

                # Get the selected recording
                selected_idx = [c[0] for c in choices].index(selected)
                recording = choices[selected_idx][1]

                # Apply metadata to single file
                self._apply_recording_metadata(flac_files[0], recording)
                click.echo("✅ Metadata corrected from MusicBrainz")
                return unchanged

        except musicbrainzngs.WebServiceError as error:
            # musicbrainzngs already waits and retries when MusicBrainz is busy (503),
            # so an error here means it kept failing
            click.echo(f"⚠️  MusicBrainz could not be reached or kept refusing the request: {error}")
            click.echo("   No correction was made. The tags from YouTube are kept.")
            return unchanged
        except Exception as error:
            click.echo(f"⚠️  Error while searching MusicBrainz: {error}")
            click.echo("   No correction was made. The tags from YouTube are kept.")
            return unchanged

        # Outside the try block: an error while tagging or renaming must not be
        # reported as a MusicBrainz error
        return self._apply_release_metadata(flac_files, release_details)

    def _apply_release_metadata(self, flac_files: List[Path], release: Dict) -> CorrectionResult:
        """Match the release's tracks to the files, then tag and rename the files.

        Titles are only overwritten when the files and tracks match by length, or
        when the user agrees after seeing both lists.
        """
        tracks = release_tracks(release)
        file_lengths = [FLAC(flac_file).info.length for flac_file in flac_files]
        titles = [FLAC(flac_file).get('title', [flac_file.stem])[0] for flac_file in flac_files]

        matched_tracks = match_in_order(file_lengths, tracks)
        if matched_tracks:
            click.echo("✓ The release's tracks match the files in order")
        else:
            matched_tracks = match_by_length(file_lengths, tracks)
            if matched_tracks:
                click.echo("The release's tracks match the files by length, but in another order:")
                self._show_matches(titles, file_lengths, matched_tracks)
                if not questionary.confirm("Apply this matching?", default=True).ask():
                    matched_tracks = None
            else:
                click.echo("⚠️  The release's tracks do not match the downloaded files:")
                self._show_side_by_side(titles, file_lengths, tracks)
                matched_tracks = self._ask_how_to_apply_mismatched(flac_files, tracks)
                if matched_tracks is False:
                    click.echo("⏭️  Skipping metadata correction")
                    return CorrectionResult(None, flac_files)

        artist = release.get('artist-credit', [{}])[0].get('artist', {}).get('name', '')
        album = release.get('title', '')
        year = release.get('date', '')[:4]
        genre = release_genre(release)
        disc_count = len({track.disc_number for track in tracks})

        new_paths: List[Optional[Path]] = []
        for index, flac_file in enumerate(flac_files):
            track = matched_tracks[index] if matched_tracks and index < len(matched_tracks) else None
            self.tag_flac(flac_file, {
                'artist': artist,
                'albumartist': artist,
                'album': album,
                'date': year,
                'genre': genre,
                'title': track.title if track else None,
                'tracknumber': track.track_number if track else None,
                'discnumber': track.disc_number if track else None,
            })

            if track:
                filename = create_track_filename(
                    track.track_number,
                    track.title,
                    flac_file.suffix.lstrip('.'),
                    disc_number=track.disc_number if disc_count > 1 else None,
                )
                new_paths.append(flac_file.parent / filename)
            else:
                new_paths.append(None)

        renamed_files = self._rename_files(flac_files, new_paths)
        click.echo("✅ Metadata corrected from MusicBrainz")

        # Return the files in the order of the release, unmatched files last
        if matched_tracks:
            release_position = {track: position for position, track in enumerate(tracks)}

            def position_in_release(index: int) -> int:
                if index < len(matched_tracks):
                    return release_position[matched_tracks[index]]
                return len(tracks) + index

            order = sorted(range(len(renamed_files)), key=position_in_release)
            renamed_files = [renamed_files[index] for index in order]
        return CorrectionResult(release['id'], renamed_files)

    @staticmethod
    def _rename_files(flac_files: List[Path], new_paths: List[Optional[Path]]) -> List[Path]:
        """Rename files in two steps, so that swapping two names does not overwrite a file."""
        temporary_paths = []
        for flac_file, new_path in zip(flac_files, new_paths):
            if new_path is None or new_path == flac_file:
                temporary_paths.append(flac_file)
                continue
            temporary_path = flac_file.with_name(f".renaming_{flac_file.name}")
            flac_file.rename(temporary_path)
            temporary_paths.append(temporary_path)

        renamed_files = []
        for temporary_path, flac_file, new_path in zip(temporary_paths, flac_files, new_paths):
            if temporary_path == flac_file:
                renamed_files.append(flac_file)
                continue
            if new_path.exists():
                # Another file already has this name: keep the original name
                new_path = flac_file
            temporary_path.rename(new_path)
            renamed_files.append(new_path)
        return renamed_files

    @staticmethod
    def _show_matches(titles: List[str], file_lengths: List[float], tracks: List[ReleaseTrack]):
        """Show which release track each file was matched to."""
        width = max(len(title) for title in titles)
        for title, length, track in zip(titles, file_lengths, tracks):
            click.echo(
                f"  {title:<{width}} ({format_length(length)})  →  "
                f"{track.disc_number}-{track.track_number:02d}. {track.title} ({format_length(track.length_seconds)})"
            )

    @staticmethod
    def _show_side_by_side(titles: List[str], file_lengths: List[float], tracks: List[ReleaseTrack]):
        """Show the downloaded files and the release's tracks in two columns."""
        left_column = [f"{index:02d}. {title} ({format_length(length)})"
                       for index, (title, length) in enumerate(zip(titles, file_lengths), 1)]
        right_column = [f"{track.disc_number}-{track.track_number:02d}. {track.title} ({format_length(track.length_seconds)})"
                        for track in tracks]
        width = max(len(line) for line in left_column + ["Downloaded files"])
        click.echo(f"  {'Downloaded files':<{width}}  |  MusicBrainz release")
        for row in range(max(len(left_column), len(right_column))):
            left = left_column[row] if row < len(left_column) else ''
            right = right_column[row] if row < len(right_column) else ''
            click.echo(f"  {left:<{width}}  |  {right}")

    def _ask_how_to_apply_mismatched(self, flac_files: List[Path], tracks: List[ReleaseTrack]):
        """Ask what to do with a release whose tracks do not match the files.

        Returns:
            The tracks to apply in file order, None to apply only the album-level
            tags and keep the YouTube titles, or False to skip the release
        """
        apply_in_order = "Apply the release's titles in playlist order anyway"
        keep_titles = "Keep the YouTube titles, apply only artist, album and year"
        skip = "Skip - Keep current metadata"
        answer = questionary.select(
            "What should be done?",
            choices=[keep_titles, apply_in_order, skip],
            style=self.selection_style
        ).ask()
        if answer == apply_in_order:
            return tracks[:len(flac_files)]
        if answer == keep_titles:
            return None
        return False

    def _apply_recording_metadata(self, flac_file: Path, recording: Dict):
        """Apply recording metadata to a single FLAC file."""
        audio = FLAC(flac_file)

        artist = recording.get('artist-credit', [{}])[0].get('artist', {}).get('name', '')
        title = recording.get('title', '')

        if artist:
            audio['artist'] = artist
        if title:
            audio['title'] = title

        audio.save()

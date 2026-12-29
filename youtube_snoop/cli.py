"""CLI interface for YoutubeSnoop."""

import shutil
import sys
import click
from pathlib import Path
from yt_dlp.utils import DownloadError
from youtube_snoop.downloader import YouTubeDownloader
from youtube_snoop.metadata import MetadataManager, format_length
from youtube_snoop.parser import MetadataParser
from youtube_snoop.coverart import CoverArtManager
from youtube_snoop.splitter import split_audio, tracks_from_chapters, tracks_from_description
from youtube_snoop.utils import create_album_path, create_track_filename, sanitize_filename


def is_youtube_forbidden_error(error: Exception) -> bool:
    """Check whether an exception looks like YouTube's yt-dlp extraction breaking (HTTP 403)."""
    return isinstance(error, DownloadError) and '403' in str(error)


def print_upgrade_instructions():
    """Tell the user how to upgrade yt-dlp, using whichever tool installed YoutubeSnoop."""
    click.echo(
        "\n💡 YouTube periodically changes its API, which breaks yt-dlp until it's updated.\n"
        "   Try upgrading yt-dlp:",
        err=True,
    )
    if shutil.which('pipx'):
        click.echo("     pipx runpip youtubesnoop install --upgrade yt-dlp", err=True)
    else:
        click.echo(f"     {sys.executable} -m pip install --upgrade yt-dlp", err=True)
    click.echo(
        "   If the error persists, yt-dlp may not have a fix yet — check "
        "https://github.com/yt-dlp/yt-dlp/issues for a known issue.",
        err=True,
    )


@click.command()
@click.argument('url')
@click.option('--video', is_flag=True, help='Download as video (mp4) instead of audio (flac)')
def main(url, video):
    """Download YouTube videos/playlists with metadata tagging.

    URL: YouTube video or playlist URL
    """
    click.echo(f"🎵 YoutubeSnoop - Analyzing URL...")

    current_dir = Path.cwd()
    downloader = YouTubeDownloader(current_dir, video_mode=video)
    metadata_mgr = MetadataManager(interactive=True)
    parser = MetadataParser()
    coverart_mgr = CoverArtManager()

    download_path = None
    try:
        # Get video/playlist info
        info = downloader.get_info(url)
        is_playlist = downloader.is_playlist(info)

        if is_playlist:
            click.echo(f"📀 Detected playlist: {info.get('title', 'Unknown')}")
            download_path = process_playlist(info, downloader, metadata_mgr, parser, coverart_mgr, current_dir)
        else:
            click.echo(f"🎵 Detected single video: {info.get('title', 'Unknown')}")
            download_path = process_single_video(info, downloader, metadata_mgr, parser, coverart_mgr, current_dir)

    except Exception as e:
        click.echo(f"❌ Error: {e}", err=True)
        if is_youtube_forbidden_error(e):
            print_upgrade_instructions()
        raise
    finally:
        downloader.cleanup()

    click.echo("✅ Download complete!")


def uploader_name(info, parser):
    """The channel that uploaded a video, without the " - Topic" of an artist channel."""
    return parser.clean_artist_name(info.get('uploader') or info.get('channel') or '')


def process_single_video(info, downloader, metadata_mgr, parser, coverart_mgr, output_dir):
    """Process a single video download."""
    if downloader.video_mode:
        return process_single_video_as_video(info, downloader, metadata_mgr, parser, output_dir)
    return process_single_video_as_album(info, downloader, metadata_mgr, parser, coverart_mgr, output_dir)


def process_single_video_as_video(info, downloader, metadata_mgr, parser, output_dir):
    """Download a single video as an mp4 file named after its title."""
    video_title = info.get('title', 'Unknown')
    parsed = parser.parse_video_title(video_title)
    suggestions = {
        'artist': parsed.get('artist') or uploader_name(info, parser),
        'title': parsed.get('title', video_title),
        'year': parser.extract_year_from_date(info.get('upload_date', '')) or '',
    }

    click.echo("\n📝 Detected metadata:")
    click.echo(f"  Artist: {suggestions['artist']}")
    click.echo(f"  Title: {suggestions['title']}")
    click.echo(f"  Year: {suggestions['year']}")
    click.echo()

    metadata = metadata_mgr.prompt_single_video_info(suggestions, ask_album=False)

    click.echo("\n⬇️  Downloading...")
    downloaded_files = downloader.download(info['id'], info['webpage_url'])
    if not downloaded_files:
        click.echo("❌ No files were downloaded", err=True)
        return

    final_path = output_dir / f"{sanitize_filename(metadata['title'])}.{downloader.file_ext}"
    downloaded_files[0].rename(final_path)
    click.echo(f"💾 Saved: {final_path}")
    return final_path


def find_tracks_in_video(info, metadata_mgr):
    """Find the tracks of a video that holds a whole album and ask whether to split it.

    Returns:
        The tracks to split the video into, or an empty list to keep one file
    """
    duration = info.get('duration')
    tracks = tracks_from_chapters(info.get('chapters'), duration)
    source = "chapters"
    if not tracks:
        tracks = tracks_from_description(info.get('description'), duration)
        source = "description's tracklist"
    if not tracks:
        return []

    click.echo(f"\n📑 The video's {source} list {len(tracks)} tracks:")
    for number, track in enumerate(tracks, 1):
        length = track.length if track.length is not None else (duration - track.start if duration else None)
        click.echo(f"  {number:02d}. {track.title} ({format_length(length)})")
    if metadata_mgr.confirm("Split the video into one file per track?", default=True):
        return tracks
    return []


def process_single_video_as_album(info, downloader, metadata_mgr, parser, coverart_mgr, output_dir):
    """Download a single video as an album.

    A video with chapters or a tracklist in its description can be split into one
    track per chapter. Otherwise it becomes an album of one track. Either way it is
    saved in an Artist/Year - Album folder with a cover, like a playlist.
    """
    video_title = info.get('title', 'Unknown')
    parsed = parser.parse_video_title(video_title)
    artist_suggestion = parsed.get('artist') or uploader_name(info, parser)
    title_suggestion = parsed.get('title', video_title)
    year_suggestion, year_note = parser.suggest_year(
        [video_title], [info.get('description')], info.get('upload_date')
    )

    tracks = find_tracks_in_video(info, metadata_mgr)

    if tracks:
        suggestions = {
            'artist': artist_suggestion,
            'album': parsed.get('album') or title_suggestion,
            'year': year_suggestion,
            'year_note': year_note,
        }
        click.echo("\n📝 Detected album metadata:")
        click.echo(f"  Artist: {suggestions['artist']}")
        click.echo(f"  Album: {suggestions['album']}")
        click.echo(f"  Year: {format_year(suggestions)}")
        click.echo()
        album_metadata = metadata_mgr.prompt_album_info(suggestions)
        track_titles = [track.title for track in tracks]
    else:
        suggestions = {
            'artist': artist_suggestion,
            'title': title_suggestion,
            'album': parsed.get('album') or title_suggestion,
            'year': year_suggestion,
            'year_note': year_note,
        }
        click.echo("\n📝 Detected metadata:")
        click.echo(f"  Artist: {suggestions['artist']}")
        click.echo(f"  Title: {suggestions['title']}")
        click.echo(f"  Album: {suggestions['album']}")
        click.echo(f"  Year: {format_year(suggestions)}")
        click.echo()
        album_metadata = metadata_mgr.prompt_single_video_info(suggestions)
        track_titles = [album_metadata['title']]

    click.echo("\n⬇️  Downloading...")
    downloaded_files = downloader.download(info['id'], info['webpage_url'])
    if not downloaded_files:
        click.echo("❌ No files were downloaded", err=True)
        return

    track_files = downloaded_files[:1]
    if tracks:
        click.echo(f"✂️  Splitting into {len(tracks)} tracks...")
        track_files = split_audio(downloaded_files[0], tracks, downloader.temp_dir)

    album_dir = create_album_path(
        output_dir,
        album_metadata['artist'],
        album_metadata['year'],
        album_metadata['album']
    )
    click.echo(f"\n📁 Album folder: {album_dir.relative_to(output_dir)}")

    audio_files = []
    for number, (track_file, track_title) in enumerate(zip(track_files, track_titles), 1):
        metadata_mgr.tag_flac(track_file, {
            'artist': album_metadata['artist'],
            'albumartist': album_metadata['artist'],
            'album': album_metadata['album'],
            'title': track_title,
            'tracknumber': number,
            'date': album_metadata['year'],
        })
        final_path = album_dir / create_track_filename(number, track_title, downloader.file_ext)
        track_file.rename(final_path)
        click.echo(f"💾 Saved: {final_path.relative_to(output_dir)}")
        audio_files.append(final_path)

    click.echo()
    correction = metadata_mgr.correct_metadata_interactive(album_dir, audio_files)

    click.echo()
    coverart_mgr.process_album_cover(
        album_dir,
        correction.files,
        release_id=correction.release_id,
        thumbnail_urls=coverart_mgr.youtube_thumbnail_urls(info)
    )

    return album_dir


def format_year(suggestions):
    """Show the suggested year with its note, such as "2021 (upload year, check it)"."""
    if suggestions.get('year_note'):
        return f"{suggestions['year']} ({suggestions['year_note']})"
    return suggestions['year']


def suggest_playlist_year(info, first_video, downloader, parser):
    """Suggest a playlist's release year from its title and descriptions.

    A playlist listing does not include the videos' descriptions, but the first
    video's description often has the release date ("Released on: 1980-03-01" in
    YouTube's auto-generated "Topic" uploads). It is only fetched when the playlist
    itself gives no release year, since it costs one more request.
    """
    titles = [info.get('title')]
    year, note = parser.suggest_year(titles, [info.get('description')], None)
    if year and note is None:
        return year, note

    # The full information of the first video also has its upload date, which a
    # playlist listing usually leaves out
    first_video_info = first_video
    if first_video.get('url'):
        try:
            first_video_info = downloader.get_info(first_video['url'])
        except Exception:
            pass
    return parser.suggest_year(
        titles,
        [info.get('description'), first_video_info.get('description')],
        first_video_info.get('upload_date')
    )


def process_playlist(info, downloader, metadata_mgr, parser, coverart_mgr, output_dir):
    """Process a playlist download."""
    playlist_title = info.get('title', 'Unknown Playlist')
    entries = info.get('entries', [])

    if not entries:
        click.echo("❌ No videos found in playlist", err=True)
        return

    # Parse playlist metadata
    parsed_playlist = parser.parse_playlist_title(playlist_title)
    first_video = entries[0]

    # Prepare album-level suggestions
    suggestions = {
        'artist': parsed_playlist.get('artist') or uploader_name(first_video, parser),
        'album': parsed_playlist.get('album', playlist_title),
    }
    suggestions['year'], suggestions['year_note'] = suggest_playlist_year(info, first_video, downloader, parser)

    # Show detected info and confirm
    click.echo("\n📝 Detected album metadata:")
    click.echo(f"  Artist: {suggestions['artist']}")
    click.echo(f"  Album: {suggestions['album']}")
    click.echo(f"  Year: {format_year(suggestions)}")
    click.echo(f"  Tracks: {len(entries)}")
    click.echo()

    # Prompt for album info
    album_metadata = metadata_mgr.prompt_album_info(suggestions)

    # Create album directory
    album_dir = create_album_path(
        output_dir,
        album_metadata['artist'],
        album_metadata['year'],
        album_metadata['album']
    )

    click.echo(f"\n📁 Album folder: {album_dir.relative_to(output_dir)}")

    # Download and process each track
    audio_files = []
    for idx, entry in enumerate(entries, 1):
        video_title = entry.get('title', f'Track {idx}')
        parsed_track = parser.parse_video_title(video_title)
        track_title_suggestion = parsed_track.get('title', video_title)

        # Confirm track title
        track_title = metadata_mgr.prompt_track_info(idx, track_title_suggestion)

        # Download
        click.echo(f"⬇️  Downloading track {idx}/{len(entries)}...")
        downloaded_files = downloader.download(entry['id'], entry['url'])

        if not downloaded_files:
            click.echo(f"⚠️  Failed to download track {idx}", err=True)
            continue

        # Tag the file (only for FLAC)
        source_file = downloaded_files[0]
        if not downloader.video_mode:
            metadata_mgr.tag_flac(source_file, {
                'artist': album_metadata['artist'],
                'albumartist': album_metadata['artist'],
                'album': album_metadata['album'],
                'title': track_title,
                'tracknumber': idx,
                'date': album_metadata['year'],
            })

        # Rename and move
        final_filename = create_track_filename(idx, track_title, downloader.file_ext)
        final_path = album_dir / final_filename
        source_file.rename(final_path)
        click.echo(f"💾 Saved: {final_path.relative_to(output_dir)}")

        # Track audio files for cover art embedding
        if not downloader.video_mode:
            audio_files.append(final_path)

    # Offer MusicBrainz metadata correction and give the album a cover (audio only)
    if not downloader.video_mode and audio_files:
        click.echo()
        # Pass the files in playlist order, so a failed download leaves a gap
        # instead of shifting the titles of every later track
        correction = metadata_mgr.correct_metadata_interactive(album_dir, audio_files)

        # Look for a cover even when the release is not on MusicBrainz or was skipped
        click.echo()
        coverart_mgr.process_album_cover(
            album_dir,
            correction.files,
            release_id=correction.release_id,
            thumbnail_urls=coverart_mgr.youtube_thumbnail_urls(info, first_video)
        )

    return album_dir


if __name__ == '__main__':
    main()

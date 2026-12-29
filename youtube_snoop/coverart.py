"""Cover art lookup, download and embedding.

A cover is taken from, in this order: a Cover.jpg or Cover.png already in the album
folder, the front cover of the MusicBrainz release the user selected, or the YouTube
thumbnail cropped to a centred square.
"""
import io
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import musicbrainzngs
import requests
from mutagen.flac import FLAC, Picture
import filetype
from PIL import Image
from youtube_snoop.utils import configure_musicbrainz

# A Cover Art Archive image smaller than this on its shortest side is replaced by the
# YouTube thumbnail when the thumbnail is larger
MINIMUM_COVER_SIDE = 500

# The Cover Art Archive thumbnail sizes to try before the original image, so that a
# scan of several thousand pixels is not embedded in every track
COVER_ART_ARCHIVE_PREFERRED_SIZES = ['1200', 'large']


class CoverArtManager:
    """Handles cover art search, download and embedding."""

    def __init__(self):
        configure_musicbrainz()

    def release_front_cover_url(self, release_id: str) -> Optional[str]:
        """Find the URL of the front cover of a MusicBrainz release.

        Only an image marked as front is used, never a back cover or booklet page.

        Args:
            release_id: MusicBrainz release ID

        Returns:
            URL to the front cover image, or None if the release has none
        """
        try:
            artwork = musicbrainzngs.get_image_list(release_id)
        except musicbrainzngs.WebServiceError:
            # The Cover Art Archive answers 404 when a release has no images
            return None

        for image in artwork.get('images', []):
            if not image.get('front'):
                continue
            thumbnails = image.get('thumbnails', {})
            for size in COVER_ART_ARCHIVE_PREFERRED_SIZES:
                if thumbnails.get(size):
                    return thumbnails[size]
            return image.get('image')

        return None

    @staticmethod
    def youtube_thumbnail_urls(*infos: Dict) -> List[str]:
        """List the YouTube thumbnails of videos or playlists, the largest square first.

        A playlist listing from yt-dlp only gives small thumbnails of each video, so the
        standard large thumbnails of a video (maxresdefault 1280 × 720 and sddefault
        640 × 480) are added as well. Not every video has them; try the URLs in order.

        Args:
            infos: yt-dlp info dictionaries of videos, playlists or playlist entries

        Returns:
            Thumbnail URLs ordered by the side of the square cropped from them
        """
        candidates: List[Tuple[int, str]] = []
        for info in infos:
            if not info:
                continue
            for thumbnail in info.get('thumbnails') or []:
                if thumbnail.get('url'):
                    side = min(thumbnail.get('width') or 0, thumbnail.get('height') or 0)
                    candidates.append((side, thumbnail['url']))
            if info.get('thumbnail'):
                candidates.append((0, info['thumbnail']))
            if info.get('ie_key', info.get('extractor_key')) == 'Youtube' and info.get('id'):
                video_id = info['id']
                candidates.append((720, f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"))
                candidates.append((480, f"https://i.ytimg.com/vi/{video_id}/sddefault.jpg"))

        # sorted is stable, so URLs of the same size keep the order they were listed in
        urls: List[str] = []
        for _, url in sorted(candidates, key=lambda candidate: -candidate[0]):
            if url not in urls:
                urls.append(url)
        return urls

    @staticmethod
    def download_image(url: str, quiet: bool = False) -> Optional[Tuple[bytes, Image.Image]]:
        """Download an image.

        Args:
            url: URL of the image
            quiet: Do not print an error if the download fails

        Returns:
            The image file's bytes and the opened image, or None if it failed
        """
        try:
            response = requests.get(url, timeout=30)
            response.raise_for_status()
            image = Image.open(io.BytesIO(response.content))
            image.load()
            return response.content, image
        except Exception as error:
            if not quiet:
                print(f"Error downloading image {url}: {error}")
            return None

    @staticmethod
    def crop_to_centred_square(image: Image.Image) -> Image.Image:
        """Crop an image to the largest square in its centre.

        A YouTube thumbnail is usually 16:9 with the square album cover in the middle.
        """
        width, height = image.size
        side = min(width, height)
        left = (width - side) // 2
        top = (height - side) // 2
        return image.crop((left, top, left + side, top + side))

    @staticmethod
    def save_image_bytes(image_bytes: bytes, album_folder: Path) -> Path:
        """Save a downloaded image unchanged as Cover.<extension>."""
        kind = filetype.guess(image_bytes)
        if kind and kind.extension in ('jpg', 'png'):
            cover_path = album_folder / f"Cover.{kind.extension}"
            cover_path.write_bytes(image_bytes)
            return cover_path
        # Another format (WebP, for example): convert it so every player can show it
        return CoverArtManager.save_image_as_jpeg(Image.open(io.BytesIO(image_bytes)), album_folder)

    @staticmethod
    def save_image_as_jpeg(image: Image.Image, album_folder: Path) -> Path:
        """Save an image as Cover.jpg."""
        cover_path = album_folder / "Cover.jpg"
        image.convert('RGB').save(cover_path, 'JPEG', quality=95)
        return cover_path

    @staticmethod
    def draw_in_terminal(cover_path: Path):
        """Show the cover in the terminal. Any error is ignored, the cover is already saved."""
        try:
            import term_image
            from term_image.image import from_file
            # term-image asks the terminal which image protocols it supports with escape
            # sequences. A terminal that does not understand the Kitty graphics query
            # prints it as text ("Ga=q,t=d,...") and the image is pushed out of line.
            # Without queries iTerm2, WezTerm and Konsole are still recognised by their
            # environment variables; only Kitty needs the query.
            if not os.environ.get('KITTY_WINDOW_ID'):
                term_image.disable_queries()
            from_file(str(cover_path)).draw()
        except Exception:
            pass

    def find_cover_in_folder(self, folder: Path) -> Optional[Path]:
        """Look for Cover.jpg or Cover.png in folder.

        Args:
            folder: Folder to search

        Returns:
            Path to cover image if found, None otherwise
        """
        for extension in ['jpg', 'jpeg', 'png']:
            cover_path = folder / f"Cover.{extension}"
            if cover_path.exists():
                return cover_path
        return None

    def fetch_cover(
        self,
        album_folder: Path,
        release_id: Optional[str],
        thumbnail_urls: List[str]
    ) -> Optional[Path]:
        """Download the best available cover into the album folder.

        Args:
            album_folder: Folder to save Cover.jpg or Cover.png in
            release_id: MusicBrainz release the user selected, if any
            thumbnail_urls: YouTube thumbnail URLs, the preferred first

        Returns:
            Path to the saved cover, or None if no cover was found
        """
        release_cover: Optional[Tuple[bytes, Image.Image]] = None
        if release_id:
            print("Looking for the front cover of the selected MusicBrainz release...")
            cover_url = self.release_front_cover_url(release_id)
            if cover_url:
                release_cover = self.download_image(cover_url)
            else:
                print("The release has no front cover in the Cover Art Archive")

        if release_cover and min(release_cover[1].size) >= MINIMUM_COVER_SIDE:
            return self.save_image_bytes(release_cover[0], album_folder)

        thumbnail: Optional[Image.Image] = None
        if thumbnail_urls:
            print("Downloading the YouTube thumbnail...")
        for thumbnail_url in thumbnail_urls:
            downloaded_thumbnail = self.download_image(thumbnail_url, quiet=True)
            if downloaded_thumbnail:
                thumbnail = self.crop_to_centred_square(downloaded_thumbnail[1])
                break

        if release_cover and (not thumbnail or min(release_cover[1].size) >= min(thumbnail.size)):
            return self.save_image_bytes(release_cover[0], album_folder)
        if thumbnail:
            print("Using the YouTube thumbnail, cropped to a square, as cover")
            return self.save_image_as_jpeg(thumbnail, album_folder)
        return None

    def embed_cover_art(self, audio_file: Path, cover_image: Path) -> bool:
        """Embed cover art into FLAC file.

        Args:
            audio_file: Path to FLAC file
            cover_image: Path to cover image

        Returns:
            True if successful, False otherwise
        """
        try:
            audio = FLAC(audio_file)
            image_data = cover_image.read_bytes()

            kind = filetype.guess(cover_image)
            mime = kind.mime if kind else 'image/jpeg'

            with Image.open(cover_image) as image:
                width, height = image.size

            picture = Picture()
            picture.type = 3  # Cover (front)
            picture.mime = mime
            picture.desc = 'Cover'
            picture.width = width
            picture.height = height
            picture.depth = 24
            picture.data = image_data

            audio.clear_pictures()
            audio.add_picture(picture)
            audio.save()

            return True

        except Exception as error:
            print(f"Error embedding cover art: {error}")
            return False

    def process_album_cover(
        self,
        album_folder: Path,
        audio_files: List[Path],
        release_id: Optional[str] = None,
        thumbnail_urls: Optional[List[str]] = None
    ) -> bool:
        """Find, save and embed a cover for an album.

        Args:
            album_folder: Folder containing the album
            audio_files: List of audio files to embed cover into
            release_id: MusicBrainz release the user selected, if any
            thumbnail_urls: YouTube thumbnail URLs to fall back on, the preferred first

        Returns:
            True if a cover was embedded
        """
        cover_path = self.find_cover_in_folder(album_folder)
        if cover_path:
            print(f"Using the existing cover {cover_path}")
        else:
            cover_path = self.fetch_cover(album_folder, release_id, thumbnail_urls or [])
            if not cover_path:
                print("✗ No cover art found")
                return False
            print(f"✓ Cover art saved to {cover_path}")
            self.draw_in_terminal(cover_path)

        print(f"Embedding cover art into {len(audio_files)} file(s)...")
        for audio_file in audio_files:
            self.embed_cover_art(audio_file, cover_path)
        print("✓ Cover art embedded")
        return True

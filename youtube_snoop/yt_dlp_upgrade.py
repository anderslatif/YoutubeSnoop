"""Recognise errors caused by an outdated yt-dlp and help the user upgrade it.

YouTube changes its site often and yt-dlp releases a fix soon after. A YoutubeSnoop
installation keeps the yt-dlp it was installed with, so it needs upgrading now and then.
How to upgrade depends on how YoutubeSnoop was installed: pipx, uv tool, the uv project
during development, or pip in a virtual environment.
"""

import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, NamedTuple, Optional
import click
from yt_dlp.utils import DownloadError, ExtractorError

PACKAGE_NAME = 'youtubesnoop'
YT_DLP_REQUIREMENT = 'yt-dlp[default]'

# Parts of yt-dlp error messages that mean YouTube changed and yt-dlp has to catch up.
# "Sign in to confirm you're not a bot" is left out: it is about the network, not the version.
OUTDATED_ERROR_MARKERS = [
    '403',
    'forbidden',
    'page needs to be reloaded',
    'nsig',
    'signature',
    'challenge',
    'unable to extract',
    'failed to extract any player response',
    'requested format is not available',
    'only images are available',
]

# yt-dlp needs one of these to solve YouTube's JavaScript challenges
JAVASCRIPT_RUNTIMES = ['deno', 'node', 'bun', 'qjs']


class UpgradeCommand(NamedTuple):
    """How to upgrade yt-dlp for the way YoutubeSnoop was installed."""
    installation: str
    command: List[str]


def is_outdated_yt_dlp_error(error: BaseException) -> bool:
    """Check whether an error looks like yt-dlp no longer understanding YouTube."""
    if not isinstance(error, (DownloadError, ExtractorError)):
        return False
    message = str(error).lower()
    return any(marker in message for marker in OUTDATED_ERROR_MARKERS)


def installed_yt_dlp_version() -> str:
    try:
        from yt_dlp.version import __version__
        return __version__
    except ImportError:
        return 'unknown'


def detect_upgrade_command() -> UpgradeCommand:
    """Work out how YoutubeSnoop was installed from where its Python environment is."""
    environment = Path(sys.prefix).resolve()
    environment_parts = [part.lower() for part in environment.parts]

    if 'pipx' in environment_parts and shutil.which('pipx'):
        return UpgradeCommand('pipx', ['pipx', 'runpip', PACKAGE_NAME, 'install', '--upgrade', YT_DLP_REQUIREMENT])

    if 'uv' in environment_parts and 'tools' in environment_parts and shutil.which('uv'):
        # Upgrades YoutubeSnoop and all its dependencies, yt-dlp among them
        return UpgradeCommand('uv tool', ['uv', 'tool', 'upgrade', PACKAGE_NAME])

    project_folder = environment.parent
    if (project_folder / 'uv.lock').exists() and shutil.which('uv'):
        return UpgradeCommand(
            'the uv project in ' + str(project_folder),
            ['uv', 'sync', '--upgrade-package', 'yt-dlp', '--directory', str(project_folder)]
        )

    if has_pip():
        return UpgradeCommand('pip', [sys.executable, '-m', 'pip', 'install', '--upgrade', YT_DLP_REQUIREMENT])

    if shutil.which('uv'):
        # An environment made by uv has no pip of its own
        return UpgradeCommand(
            'a virtual environment made by uv',
            ['uv', 'pip', 'install', '--python', sys.executable, '--upgrade', YT_DLP_REQUIREMENT]
        )

    return UpgradeCommand('pip', [sys.executable, '-m', 'pip', 'install', '--upgrade', YT_DLP_REQUIREMENT])


def has_pip() -> bool:
    try:
        import pip  # noqa: F401
        return True
    except ImportError:
        return False


def format_command(command: List[str]) -> str:
    return ' '.join(f'"{part}"' if any(character in part for character in ' []') else part for part in command)


def missing_javascript_runtime() -> bool:
    return not any(shutil.which(runtime) for runtime in JAVASCRIPT_RUNTIMES)


def offer_upgrade(interactive: Optional[bool] = None):
    """Explain that yt-dlp is probably outdated and offer to upgrade it.

    Args:
        interactive: Ask before running the upgrade. By default only when the
            input is a terminal; otherwise the command is only shown.
    """
    if interactive is None:
        interactive = sys.stdin.isatty()

    upgrade = detect_upgrade_command()
    command_text = format_command(upgrade.command)
    click.echo(
        f"\n💡 YouTube periodically changes its site, which breaks yt-dlp until it is updated.\n"
        f"   The installed yt-dlp is version {installed_yt_dlp_version()}.\n"
        f"   YoutubeSnoop was installed with {upgrade.installation}. Upgrade yt-dlp with:\n"
        f"     {command_text}",
        err=True,
    )
    if missing_javascript_runtime():
        click.echo(
            "   yt-dlp also needs a JavaScript runtime for YouTube and none was found.\n"
            "   Install Deno (https://deno.com), Node.js or Bun.",
            err=True,
        )

    if interactive and click.confirm("   Upgrade yt-dlp now?", default=True, err=True):
        result = subprocess.run(upgrade.command)
        if result.returncode == 0:
            click.echo("✅ yt-dlp was upgraded. Run the same YoutubeSnoop command again.", err=True)
            return
        click.echo("❌ The upgrade failed. Try running the command above yourself.", err=True)

    click.echo(
        "   If the error persists after upgrading, yt-dlp may not have a fix yet. Check\n"
        "   https://github.com/yt-dlp/yt-dlp/issues for a known issue.",
        err=True,
    )

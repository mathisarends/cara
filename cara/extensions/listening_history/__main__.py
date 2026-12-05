"""Sign Cara in to Spotify: ``python -m cara.extensions.listening_history login``.

Cara reads the recently played tracks with this grant. It needs
SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET and an HTTP loopback
SPOTIFY_REDIRECT_URI such as http://127.0.0.1:8888/callback, registered in
the Spotify developer dashboard, in the environment or a .env file.
"""

import argparse
import asyncio
import secrets
import webbrowser

from spotifyify import SpotifyCredentials
from spotifyify.cache_handler import CacheFileHandler
from spotifyify.oauth2 import SpotifyOAuth
from spotifyify.oauth2.callback import capture_local_code

from .listening import SPOTIFY_CACHE_PROFILE, SPOTIFY_SCOPES


def _main() -> None:
    parser = argparse.ArgumentParser(description="Manage Cara's listening history.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="Let Cara read your recently played tracks.")
    parser.parse_args()
    asyncio.run(_login())


async def _login() -> None:
    credentials = SpotifyCredentials()
    if not credentials.client_id or not credentials.redirect_uri:
        raise SystemExit("Set SPOTIFY_CLIENT_ID and SPOTIFY_REDIRECT_URI first.")
    cache = CacheFileHandler(
        client_id=credentials.client_id, profile=SPOTIFY_CACHE_PROFILE
    )
    oauth = SpotifyOAuth(credentials, cache)
    scopes = [str(scope) for scope in SPOTIFY_SCOPES]
    state = secrets.token_urlsafe(32)
    url = oauth.authorization_url(state=state, scope=scopes)

    def open_browser() -> None:
        webbrowser.open(url)

    try:
        print(f"Opening Spotify to sign in. If no browser opens, visit:\n{url}")
        code = await capture_local_code(
            credentials.redirect_uri, state=state, on_ready=open_browser
        )
        await oauth.exchange_code(code, scope=scopes)
    finally:
        await oauth.close()
    print("Signed in. Cara archives your Spotify plays while she runs.")


if __name__ == "__main__":
    _main()

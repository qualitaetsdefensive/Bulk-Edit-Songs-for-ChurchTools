# Copyright (c) 2026 qualitaetsdefensive
# Licensed under the EUPL, version 1.2
# SPDX-License-Identifier: EUPL-1.2
#
# Independent project, not affiliated with ChurchTools Innovations GmbH.
# Provided as is, without any warranty; use it at your own risk (see the license).
"""Selects ChurchTools songs by category, tag and title, and exports, tags, moves or deletes them in bulk.

Selection (every condition given must hold; upper and lower case do not matter):
    --category NAME       in this song category; repeat it for "in any of these"
    --not-category NAME   not in this song category; repeatable
    --tag NAME            has this tag; repeat it for "has all of these"
    --not-tag NAME        does not have this tag; repeatable
    --name TEXT           the song title contains this text
    --all                 every song, when no other condition is given

Export:
    --export FILE         saves the list of songs as a spreadsheet, FILE.csv or FILE.ods (LibreOffice)
    --export-files FOLDER saves the .sng and .txt files of the songs in this folder
    --file-type TYPE      saves only one of the two: sng or txt

Changes (any combination; without any, the selected songs are only listed):
    --add-tag NAME        repeatable; ChurchTools creates a tag that does not exist yet
    --remove-tag NAME     repeatable
    --move-to CATEGORY    moves the songs into this song category

Deletion (not together with other changes):
    --delete              deletes the songs with their arrangements and files, for good

Examples:
    python bulk_edit_songs.py --category Hymns --not-tag Christmas
    python bulk_edit_songs.py --all --export songs.ods
    python bulk_edit_songs.py --category Hymns --export-files lyrics
    python bulk_edit_songs.py --category Hymns --add-tag Classic
    python bulk_edit_songs.py --tag English --not-category English --move-to English --dry-run
    python bulk_edit_songs.py --category Archive --not-tag Keep --delete

It counts the songs it would change and asks before changing them; --dry-run lists every change instead.
Before a deletion it always lists the songs and has you type the confirmation.

It asks for the ChurchTools domain and a login token. The token's account must be allowed to edit the
songs; moving a song needs that right for both its old and its new category.

The login token is only kept in memory while the script runs. It is never written to a file or shown, and
only sent to <name>.church.tools, after a check that there is a ChurchTools at this address. There is
deliberately no option to pass it on the command line, where the shell would save it in its history.
"""

import argparse
import csv
import getpass
import http.client
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import warnings
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape

TIMEOUT_SECONDS = 30
MAX_REDIRECTS = 5
# The most songs ChurchTools returns in one list request.
SONGS_PER_PAGE = 200
# Every ChurchTools runs at https://<name>.church.tools. The login token is not sent anywhere else.
INSTANCE_DOMAIN = ".church.tools"
# The files --export-files saves: SongBeamer files and plain text.
LYRICS_FILE_TYPES = ("sng", "txt")
# What goes wrong when there is no connection, or it breaks off.
CONNECTION_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError)


class ChurchToolsError(Exception):
    """A request to ChurchTools failed. The message is meant to be shown to the user."""


class NotAllowedError(ChurchToolsError):
    """The account does not have the right to do this."""


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Does not follow redirects, because urllib would send the login token on to the new address."""

    def redirect_request(self, *args: Any) -> None:
        return None


class ChurchTools:
    def __init__(self, base_url: str, login_token: str):
        self.base_url = base_url
        self._opener = urllib.request.build_opener(NoRedirects)
        self._headers = {"Authorization": f"Login {login_token}", "Accept": "application/json"}

    def user_name(self) -> str:
        """Returns the name of the signed-in person, which also proves that the token works."""
        person = self._request("GET", "/whoami?only_allow_authenticated=true")["data"]
        return f"{person.get('firstName', '')} {person.get('lastName', '')}".strip()

    def song_categories(self) -> list:
        return self._request("GET", "/song/categories")["data"]

    def song_tag_names(self) -> list:
        """Returns the names of all song tags, also those no song uses."""
        return [tag.get("name", "") for tag in self._request("GET", "/tags/song")["data"]]

    def songs(self, category_ids: list, details: list) -> list:
        """Returns all songs, or those of these categories.

        Details are what ChurchTools adds to each song: "tags", "arrangements" (with their files) and "usage" (where
        the song was used in the last 12 months; that needs an extra right).
        """
        filters = "".join(f"&song_category_ids[]={category_id}" for category_id in category_ids)
        filters += "".join(f"&include[]={detail}" for detail in details)
        songs: list = []
        page = 1
        while True:
            answer = self._request("GET", f"/songs?limit={SONGS_PER_PAGE}&page={page}{filters}")
            songs += answer["data"]
            if page >= answer.get("meta", {}).get("pagination", {}).get("lastPage", page):
                return songs
            page += 1

    def add_tag(self, song_id: int, tag_name: str) -> None:
        """Attaches the tag to the song. ChurchTools creates the tag if it does not exist yet."""
        self._request("POST", f"/tags/song/{song_id}", {"name": tag_name})

    def remove_tag(self, song_id: int, tag_id: int) -> None:
        self._request("DELETE", f"/tags/song/{song_id}/{tag_id}")

    def move_song(self, song: dict, category_id: int) -> None:
        """Puts the song into another category.

        ChurchTools replaces all of a song's main details on update, so the others are sent back unchanged.
        Tags are left out, which leaves them as they are.
        """
        details = {
            "name": song["name"],
            "categoryId": category_id,
            "author": song.get("author"),
            "ccli": song.get("ccli"),
            "copyright": song.get("copyright"),
            "shouldPractice": bool(song.get("shouldPractice")),
        }
        self._request("PUT", f"/songs/{song['id']}", details)

    def delete_song(self, song_id: int) -> None:
        """Deletes the song with its arrangements and their files. Agendas that use it lose the link to it."""
        self._request("DELETE", f"/songs/{song_id}")

    def download_file(self, url: str) -> bytes:
        """Downloads a file attached to an arrangement.

        ChurchTools first answers with a redirect and a session cookie, and delivers the file once the cookie comes
        back. The login token is only sent to ChurchTools itself, wherever a redirect leads.
        """
        opener = urllib.request.build_opener(NoRedirects, urllib.request.HTTPCookieProcessor())
        for _ in range(MAX_REDIRECTS):
            headers = {"Authorization": self._headers["Authorization"]} if self._is_own_address(url) else {}
            try:
                with opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_SECONDS) as response:
                    # A web page instead of the file, for example the login page.
                    if response.headers.get_content_type() == "text/html":
                        raise ChurchToolsError("ChurchTools did not deliver the file.")
                    return response.read()
            except urllib.error.HTTPError as answer:
                location = answer.headers.get("Location")
                if not (300 <= answer.code < 400 and location):
                    raise ChurchToolsError(f"ChurchTools refused the download ({answer.code}).") from None
                url = urllib.parse.urljoin(url, location)
            except CONNECTION_ERRORS as error:
                raise ChurchToolsError(f"the file could not be downloaded ({error}).") from None
        raise ChurchToolsError("ChurchTools kept redirecting the download.")

    def _is_own_address(self, url: str) -> bool:
        address, own = urllib.parse.urlsplit(url), urllib.parse.urlsplit(self.base_url)
        return (address.scheme, address.hostname, address.port) == (own.scheme, own.hostname, own.port)

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        headers = dict(self._headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(f"{self.base_url}/api{path}", data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            error_type = NotAllowedError if error.code == 403 else ChurchToolsError
            raise error_type(_error_message(error)) from None
        except CONNECTION_ERRORS as error:
            raise ChurchToolsError(f"ChurchTools could not be reached at {self.base_url} ({error}).") from None


def _error_message(error: urllib.error.HTTPError) -> str:
    if error.code == 401:
        return "ChurchTools did not accept the login token."
    if 300 <= error.code < 400:
        return f"this address leads on to {error.headers.get('Location')}. Enter the domain ChurchTools itself runs on."
    try:
        answer = json.loads(error.read().decode("utf-8"))
        message = answer.get("translatedMessage") or answer.get("message")
    except (ValueError, AttributeError):
        message = None
    details = f": {message}" if message else ""
    if error.code == 403:
        return f"not allowed (403){details}. The account needs the right to edit songs in this category (for a move, in both categories)."
    return f"ChurchTools reported an error ({error.code}){details}."


def base_url(entered: str) -> str:
    """Returns the address of the ChurchTools the user typed: "mychurch", "mychurch.church.tools" or a full address.

    Anything outside church.tools is an error, and the address always starts with https. So the login token can
    neither reach a foreign server nor be sent unencrypted.
    """
    name = entered.strip().lower().split("://")[-1].split("/")[0].removesuffix(INSTANCE_DOMAIN)
    if not re.fullmatch(r"[a-z0-9-]+", name):
        raise ChurchToolsError(f'"{entered.strip()}" is not a ChurchTools address. For mychurch.church.tools, enter: mychurch')
    return f"https://{name}{INSTANCE_DOMAIN}"


def church_name(url: str) -> str:
    """Returns the name of the church whose ChurchTools runs at this address, which also proves that there is one.

    ChurchTools tells this without a login, so the login token is not needed yet.
    """
    try:
        with urllib.request.build_opener(NoRedirects).open(f"{url}/api/info", timeout=TIMEOUT_SECONDS) as response:
            info = json.loads(response.read().decode("utf-8"))
        if not isinstance(info, dict) or "siteName" not in info:
            raise ValueError("unexpected answer")
    except CONNECTION_ERRORS as error:
        raise ChurchToolsError(f"no ChurchTools answered at {url}. Check the name and your internet connection ({error}).") from None
    return info["siteName"]


def ask_for_token() -> str:
    """Asks for the login token without showing it."""
    # Where the input cannot be hidden, getpass only warns and shows it. The token must not end up on the screen, so stop.
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        token = getpass.getpass("Login token (not shown): ").strip()
    except getpass.GetPassWarning:
        raise ChurchToolsError("the login token cannot be typed hidden here. Run the script in a normal terminal.") from None
    # Also keeps the token out of error messages: Python quotes a header it cannot send.
    if not token or not token.isascii() or not token.isprintable():
        raise ChurchToolsError("that is not a login token. If pasting with Ctrl+V does not work, try a right-click.")
    return token


def songs_count(count: int) -> str:
    return "1 song" if count == 1 else f"{count} songs"


def same_name(first: str, second: str) -> bool:
    """Tag and category names count as the same regardless of case and surrounding spaces."""
    return first.strip().casefold() == second.strip().casefold()


def tag_names(song: dict) -> list:
    return [str(tag.get("name", "")) for tag in song.get("tags") or []]


def has_tag(song: dict, name: str) -> bool:
    return any(same_name(tag_name, name) for tag_name in tag_names(song))


@dataclass
class Selection:
    """Which songs to work on. Every condition that is given must hold."""

    category_ids: list = field(default_factory=list)  # in any of these
    not_category_ids: list = field(default_factory=list)
    tags: list = field(default_factory=list)  # has all of these
    not_tags: list = field(default_factory=list)
    title_part: str = ""

    def matches(self, song: dict) -> bool:
        category_id = (song.get("category") or {}).get("id")
        return (
            (not self.category_ids or category_id in self.category_ids)
            and category_id not in self.not_category_ids
            and all(has_tag(song, tag) for tag in self.tags)
            and not any(has_tag(song, tag) for tag in self.not_tags)
            and self.title_part.casefold() in str(song.get("name", "")).casefold()
        )


@dataclass
class SongChange:
    """What happens to one selected song."""

    song: dict
    tags_to_add: list = field(default_factory=list)  # names
    tags_to_remove: list = field(default_factory=list)  # the song's tags, with their ids
    move_to: Optional[dict] = None  # a category
    delete: bool = False

    @property
    def changes_anything(self) -> bool:
        return bool(self.tags_to_add or self.tags_to_remove or self.move_to or self.delete)

    def describe(self) -> str:
        if self.delete:
            return "delete"
        parts = [f'+ "{name}"' for name in self.tags_to_add] + [f'- "{tag["name"]}"' for tag in self.tags_to_remove]
        if self.move_to:
            parts.append(f'move {self.song["category"]["name"]} > {self.move_to["name"]}')
        return ", ".join(parts)


def plan_change(song: dict, add_tags: list, remove_tags: list, move_to: Optional[dict], delete: bool) -> SongChange:
    """Works out what has to happen to the song; whatever is already as wanted is left out."""
    if delete:
        return SongChange(song, delete=True)
    return SongChange(
        song=song,
        tags_to_add=[name for name in add_tags if not has_tag(song, name)],
        tags_to_remove=[tag for tag in song.get("tags") or [] if any(same_name(tag.get("name", ""), name) for name in remove_tags)],
        move_to=move_to if move_to and (song.get("category") or {}).get("id") != move_to["id"] else None,
    )


def apply_change(churchtools: ChurchTools, change: SongChange) -> None:
    """Makes the change in the order that does the least harm if a step fails.

    Moving needs the most rights, so it comes first: if it is refused, the song is still as it was.
    Tags are removed last, so a song never loses a tag without getting the one that replaces it.
    """
    if change.delete:
        churchtools.delete_song(change.song["id"])
        return
    if change.move_to:
        churchtools.move_song(change.song, change.move_to["id"])
    for name in change.tags_to_add:
        churchtools.add_tag(change.song["id"], name)
    for tag in change.tags_to_remove:
        churchtools.remove_tag(change.song["id"], tag["id"])


def find_category(categories: list, name: str) -> dict:
    for category in categories:
        if same_name(str(category.get("name", "")), name) or same_name(str(category.get("nameTranslated", "")), name):
            return category
    existing = ", ".join(str(category.get("name")) for category in categories)
    raise ChurchToolsError(f'There is no song category "{name}". Categories: {existing}')


def describe_selection(args: argparse.Namespace) -> str:
    conditions = []
    if args.category:
        conditions.append("in " + " or ".join(f'"{name}"' for name in args.category))
    conditions += [f'not in "{name}"' for name in args.not_category]
    conditions += [f'tagged "{name}"' for name in args.tag]
    conditions += [f'not tagged "{name}"' for name in args.not_tag]
    if args.name:
        conditions.append(f'title contains "{args.name}"')
    return ", ".join(conditions) or "all songs"


def check_tag_names(args: argparse.Namespace, existing_tags: list) -> None:
    """Points out tag names that do not exist in ChurchTools, which are most likely typos.

    Before a deletion this is an error: with a typo in --not-tag, the songs to keep would be deleted.
    """
    for name in args.tag + args.not_tag + args.remove_tag:
        if not any(same_name(existing, name) for existing in existing_tags):
            if args.delete:
                raise ChurchToolsError(f'there is no song tag "{name}" in ChurchTools. Nothing was deleted.')
            print(f'  Note: there is no song tag "{name}" in ChurchTools.')
    for name in args.add_tag:
        if not any(same_name(existing, name) for existing in existing_tags):
            print(f'  Note: the tag "{name}" does not exist yet; ChurchTools will create it.')


def list_songs(songs: list) -> None:
    for song in songs:
        tags = ", ".join(tag_names(song)) or "no tags"
        print(f"  {song['name']}  [{song['category']['name']}]  ({tags})")


def fetch_songs(churchtools: ChurchTools, category_ids: list, args: argparse.Namespace) -> list:
    """Returns the songs with the details the exports need; without the usage if the account may not see it."""
    details = ["tags", "arrangements"] if args.export_files else ["tags"]
    if args.export:
        try:
            return churchtools.songs(category_ids, details + ["usage"])
        except NotAllowedError:
            print('  Note: the usage column stays empty, because the account lacks the right "view song statistics".')
    return churchtools.songs(category_ids, details)


def usage_count(song: dict) -> Optional[int]:
    """Returns the number of events the song was used in; None if ChurchTools did not say.

    ChurchTools lists each use of an arrangement, so an event with two arrangements of the song is there twice.
    """
    uses = song.get("usage")
    return None if uses is None else len({use["eventId"] for use in uses})


def song_table(songs: list) -> list:
    """Returns the songs as rows of texts and numbers for an export, the column names first."""
    rows = [["ID", "Title", "Category", "Tags", "Author", "Copyright", "CCLI number", "Events in 12 months"]]
    for song in songs:
        details = [song["id"], song["name"], song["category"]["name"], ", ".join(tag_names(song))]
        details += [song.get("author"), song.get("copyright"), song.get("ccli"), usage_count(song)]
        rows.append(["" if detail is None else detail for detail in details])
    return rows


def write_csv(rows: list, path: Path) -> None:
    """Writes a CSV file that Excel opens directly: it needs the mark "utf-8-sig" adds, and in German a semicolon."""
    with path.open("x", newline="", encoding="utf-8-sig") as file:
        csv.writer(file, delimiter=";", quoting=csv.QUOTE_ALL).writerows(rows)


ODS_TYPE = "application/vnd.oasis.opendocument.spreadsheet"
ODS_MANIFEST = f"""<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">
<manifest:file-entry manifest:full-path="/" manifest:version="1.2" manifest:media-type="{ODS_TYPE}"/>
<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
</manifest:manifest>"""
ODS_CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content office:version="1.2"
    xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
    xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
    xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
    xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
<office:automatic-styles>
<style:style style:name="wide" style:family="table-column"><style:table-column-properties style:column-width="5cm"/></style:style>
</office:automatic-styles>
<office:body><office:spreadsheet><table:table table:name="Songs">
<table:table-column table:style-name="wide" table:number-columns-repeated="{column_count}"/>
{rows}
</table:table></office:spreadsheet></office:body>
</office:document-content>"""


def write_ods(rows: list, path: Path) -> None:
    """Writes an OpenDocument spreadsheet, the format of LibreOffice: a zip file with the table as XML."""

    def cell(value: Any) -> str:
        # Numbers are stored as such, so that sorting by them works.
        if isinstance(value, int):
            return f'<table:table-cell office:value-type="float" office:value="{value}"><text:p>{value}</text:p></table:table-cell>'
        # XML does not allow control characters, and a line break only shows as a paragraph of its own.
        lines = [re.sub(r"[\x00-\x1f]", " ", line) for line in value.splitlines()]
        paragraphs = "".join(f"<text:p>{escape(line)}</text:p>" for line in lines)
        return f'<table:table-cell office:value-type="string">{paragraphs}</table:table-cell>'

    table = "\n".join(f"<table:table-row>{''.join(map(cell, row))}</table:table-row>" for row in rows)
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as file:
        # The format wants its type first and uncompressed, so that programs can recognise the file.
        file.writestr("mimetype", ODS_TYPE, zipfile.ZIP_STORED)
        file.writestr("META-INF/manifest.xml", ODS_MANIFEST)
        file.writestr("content.xml", ODS_CONTENT.format(column_count=len(rows[0]), rows=table))


# The file formats of --export, by file ending.
EXPORT_WRITERS = {".csv": write_csv, ".ods": write_ods}


def lyrics_files(song: dict, file_types: tuple) -> list:
    """Returns the files of these types from all arrangements of the song."""
    files = [file for arrangement in song.get("arrangements") or [] for file in arrangement.get("files") or []]
    endings = tuple(f".{file_type}" for file_type in file_types)
    return [file for file in files if str(file.get("name", "")).lower().endswith(endings)]


def free_file_name(name: str, taken: set) -> str:
    """Returns the name for a new file, as "name (2)" if another file has it already, and adds it to the taken ones.

    Characters a file name must not contain are replaced; without slashes, no file can end up outside the folder.
    """
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name)
    free_name, number = name, 2
    # On Windows and macOS, names that only differ in upper and lower case are the same file.
    while free_name.casefold() in taken:
        free_name = f"{Path(name).stem} ({number}){Path(name).suffix}"
        number += 1
    taken.add(free_name.casefold())
    return free_name


def save_lyrics_files(churchtools: ChurchTools, songs: list, folder: Path, file_types: tuple) -> int:
    """Saves the files of these types of the songs in the folder. Returns how many could not be saved."""
    folder.mkdir(parents=True, exist_ok=True)
    taken: set = set()
    failed = 0
    print(f"\nSaving the {' and '.join(file_types)} files to {folder}:")
    for song in songs:
        files = lyrics_files(song, file_types)
        if not files:
            print(f"  {song['name']}: no {' or '.join(file_types)} file")
        for file in files:
            name = free_file_name(file["name"], taken)
            try:
                content = churchtools.download_file(file["fileUrl"])
                (folder / name).write_bytes(content)
                print(f"  {song['name']}: {name}")
            except (ChurchToolsError, OSError) as error:
                print(f"  {song['name']}: {name}: FAILED, {error}")
                failed += 1
    saved = len(taken) - failed
    print(f"Saved {saved} {'file' if saved == 1 else 'files'}, {failed} failed.")
    return failed


def run_exports(churchtools: ChurchTools, songs: list, args: argparse.Namespace) -> bool:
    """Saves the list and the files, as far as asked for. Returns whether everything could be saved."""
    try:
        if args.export:
            EXPORT_WRITERS[args.export.suffix.lower()](song_table(songs), args.export)
            print(f"Saved the list to {args.export}.")
        if args.export_files:
            file_types = (args.file_type,) if args.file_type else LYRICS_FILE_TYPES
            return save_lyrics_files(churchtools, songs, args.export_files, file_types) == 0
        return True
    except OSError as error:
        print(f'"{error.filename}" could not be written ({error.strerror}).')
        return False


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Selects ChurchTools songs by category, tag and title, and exports, tags, moves or deletes them in bulk.",
        epilog="Without an export or a change, the selected songs are only listed.",
    )
    selection = parser.add_argument_group("selection (every condition given must hold)")
    selection.add_argument("--category", action="append", default=[], metavar="NAME", help='in this song category; repeat for "in any of these"')
    selection.add_argument("--not-category", action="append", default=[], metavar="NAME", help="not in this song category")
    selection.add_argument("--tag", action="append", default=[], metavar="NAME", help='has this tag; repeat for "has all of these"')
    selection.add_argument("--not-tag", action="append", default=[], metavar="NAME", help="does not have this tag")
    selection.add_argument("--name", default="", metavar="TEXT", help="the song title contains this text")
    selection.add_argument("--all", action="store_true", help="every song, when no other condition is given")
    export = parser.add_argument_group("export")
    export.add_argument("--export", type=Path, metavar="FILE", help="save the list of songs as a spreadsheet, FILE.csv or FILE.ods (LibreOffice)")
    export.add_argument("--export-files", type=Path, metavar="FOLDER", help="save the .sng and .txt files of the songs in this new or empty folder")
    export.add_argument("--file-type", choices=LYRICS_FILE_TYPES, help="with --export-files, save only files of this type")
    changes = parser.add_argument_group("changes")
    changes.add_argument("--add-tag", action="append", default=[], metavar="NAME", help="add this tag")
    changes.add_argument("--remove-tag", action="append", default=[], metavar="NAME", help="remove this tag")
    changes.add_argument("--move-to", metavar="CATEGORY", help="move the songs into this song category")
    changes.add_argument("--delete", action="store_true", help="delete the songs with their arrangements and files, for good")
    parser.add_argument("--dry-run", action="store_true", help="only show what would change")
    parser.add_argument("--yes", action="store_true", help="do not ask before making the changes")

    args = parser.parse_args()
    has_condition = args.category or args.not_category or args.tag or args.not_tag or args.name
    if not has_condition and not args.all:
        parser.error("choose songs with --category, --not-category, --tag, --not-tag or --name, or use --all for every song")
    if args.export and args.export.suffix.lower() not in EXPORT_WRITERS:
        parser.error(f"the file name for --export must end in {' or '.join(EXPORT_WRITERS)}")
    if args.export and args.export.exists():
        parser.error(f'"{args.export}" already exists. Choose another file name for --export')
    if args.file_type and not args.export_files:
        parser.error("--file-type only works together with --export-files")
    folder = args.export_files
    if folder and folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        parser.error(f'"{folder}" is not an empty folder. Choose another folder for --export-files')
    for name in args.add_tag:
        if any(same_name(name, removed) for removed in args.remove_tag):
            parser.error(f'"{name}" is given with both --add-tag and --remove-tag')
    if args.delete and (args.add_tag or args.remove_tag or args.move_to):
        parser.error("--delete cannot be combined with --add-tag, --remove-tag or --move-to")
    if args.delete and args.yes:
        parser.error("--delete always asks first, so it cannot be combined with --yes")
    return args


def confirmed(args: argparse.Namespace, count: int) -> bool:
    """Asks before anything is changed. A deletion is for good, so a quick "y" is not enough for it."""
    if args.delete:
        return input(f'\nType "delete {count}" to delete {songs_count(count)} for good: ').strip().lower() == f"delete {count}"
    return args.yes or input(f"\nChange {songs_count(count)}? [y/N] ").strip().lower() in ("y", "yes", "j", "ja")


def main() -> int:
    args = parse_arguments()

    try:
        url = base_url(input("ChurchTools domain (for example mychurch.church.tools): "))
        print(f'Found the ChurchTools of "{church_name(url)}".')
        churchtools = ChurchTools(url, ask_for_token())
        print(f"\nSigned in to {url} as {churchtools.user_name()}.")
        categories = churchtools.song_categories()
        selection = Selection(
            category_ids=[find_category(categories, name)["id"] for name in args.category],
            not_category_ids=[find_category(categories, name)["id"] for name in args.not_category],
            tags=args.tag,
            not_tags=args.not_tag,
            title_part=args.name,
        )
        move_to = find_category(categories, args.move_to) if args.move_to else None
        check_tag_names(args, churchtools.song_tag_names())
        selected = [song for song in fetch_songs(churchtools, selection.category_ids, args) if selection.matches(song)]
    except ChurchToolsError as error:
        print(f"Stopped: {error}")
        return 1

    print(f"Selected {songs_count(len(selected))}: {describe_selection(args)}.")
    # Before any change, so the exports show the songs as they were and nothing is deleted that could not be saved.
    if not run_exports(churchtools, selected, args):
        print("Stopped: not everything could be saved. Nothing was changed in ChurchTools.")
        return 1

    if not (args.add_tag or args.remove_tag or move_to or args.delete):
        if not (args.export or args.export_files):
            list_songs(selected)
        return 0

    changes = [plan_change(song, args.add_tag, args.remove_tag, move_to, args.delete) for song in selected]
    to_change = [change for change in changes if change.changes_anything]
    unchanged_count = len(changes) - len(to_change)

    if not args.delete:
        print(f"  {len(to_change):4} to change")
        print(f"  {unchanged_count:4} already as wanted")
    if not to_change:
        print("\nNothing to do.")
        return 0

    if args.delete:
        print("\nTo be deleted, with all their arrangements and files:")
        list_songs(selected)
    elif args.dry_run:
        print("\nWould change:")
        for change in to_change:
            print(f"  {change.song['name']}: {change.describe()}")
    if args.dry_run:
        print("\nDry run: nothing was changed.")
        return 0

    if not confirmed(args, len(to_change)):
        print("Nothing was changed.")
        return 0

    changed = "deleted" if args.delete else "changed"
    failed = 0
    width = len(str(len(to_change)))
    for number, change in enumerate(to_change, start=1):
        prefix = f"  [{number:{width}}/{len(to_change)}] {change.song['name']}: {change.describe()}"
        try:
            apply_change(churchtools, change)
            print(f"{prefix}: done")
        except ChurchToolsError as error:
            print(f"{prefix}: FAILED, {error}")
            failed += 1
        except KeyboardInterrupt:
            print(f"\nStopped by you after {number - 1 - failed} songs were {changed}.")
            return 130

    unchanged = f", {unchanged_count} already as wanted" if not args.delete else ""
    print(f"\nDone: {len(to_change) - failed} {changed}, {failed} failed{unchanged}.")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped. Nothing more was changed.")
        sys.exit(130)

# Bulk Edit Songs in ChurchTools

A command line script that selects songs in [ChurchTools](https://church.tools) by category, tag and title, and then exports the list or the lyrics files, adds tags, removes tags, moves the songs to another category or deletes them, all in one go.

**Disclaimer:** This is an independent project. It is not affiliated with, endorsed by or supported by ChurchTools Innovations GmbH. The name "ChurchTools" is only used to say what the script works with. Please report problems here, not to the ChurchTools support.
The script changes and deletes songs in your ChurchTools and cannot undo it. It is provided as is, without any warranty that it works or fits your purpose. You use it at your own risk; the author's liability, for example for lost or changed data, is excluded as far as the [license](LICENSE) and the law allow.

## What you need

- **Python 3.9 or newer.** No other packages are needed.
- **A ChurchTools login token.** In ChurchTools: Persons > your profile > Permissions > Login-Token. The account must be allowed to edit the songs, also to delete them. To move songs, it needs that right in both the old and the new category. For security reasons it is recommended to use an account with permission restricted to only the needed rights. Never use the login token of an admin.

## Usage

Download `bulk_edit_songs.py`, open a terminal in its folder and run it with your conditions. On macOS and Linux, type `python3` instead of `python`.

```bash
python bulk_edit_songs.py --category Hymns
```

The script asks for your ChurchTools domain (`mychurch` is enough for `mychurch.church.tools`) and the login token. Without a change option, as here, it only lists the selected songs.

### Select songs

Every condition you give must hold. Upper and lower case do not matter.

| Option | Selects songs that | Given several times |
|---|---|---|
| `--category NAME` | are in this category | in any of them |
| `--not-category NAME` | are not in this category | in none of them |
| `--tag NAME` | have this tag | have all of them |
| `--not-tag NAME` | do not have this tag | have none of them |
| `--name TEXT` | have this text in their title | (only once) |
| `--all` | exist: every song | |

### Export the list

`--export FILE` saves the selected songs as a spreadsheet with ID, title, category, tags, author, copyright, CCLI number and the number of events each song was used in. The file ending decides the format:

- `.ods` is the open format of LibreOffice. Every value stays exactly as it is in ChurchTools.
- `.csv` works with Excel and most other programs (columns separated by semicolons). They may turn some values into numbers, for example `0012345` into `12345`.

ChurchTools counts the events of the last 12 months: the current month, including events still to come, and the 11 months before. The account needs the right "view song statistics" for this; without it, the column stays empty.

Together with a change or `--delete`, the file shows the songs as they were before.

### Export the lyrics files

`--export-files FOLDER` saves the `.sng` and `.txt` files of the selected songs, from all their arrangements, in a new or empty folder. Add `--file-type sng` or `--file-type txt` to save only one of the two. The files keep their names; if two have the same name, the second one becomes `name (2)`. Other files, such as PDFs, are not saved.

Together with a change or `--delete`, the files are saved first. If one cannot be saved, the script stops before it changes or deletes anything.

Lyrics are usually protected by copyright. Make sure that you are allowed to copy them, for example through a CCLI license.

### Change or delete them

| Option | What it does |
|---|---|
| `--add-tag NAME` | Adds a tag. ChurchTools creates it if it does not exist yet. Can be given several times. |
| `--remove-tag NAME` | Removes a tag. Can be given several times. |
| `--move-to CATEGORY` | Moves the songs to this category, which must already exist. |
| `--delete` | Deletes the songs for good. Cannot be combined with the options above. |
| `--dry-run` | Only lists what would change or be deleted. |
| `--yes` | Makes the changes without asking first. Not possible with `--delete`. |

The script says how many songs it would change and asks before it starts. There is no undo, so use `--dry-run` first and try a new kind of change on a single song with `--name`.

**Deleting** a song also deletes its arrangements and their files. Agendas that use the song, including past ones, keep their entry but lose the link to it. The script therefore always lists the songs first, and you have to type the confirmation, for example `delete 12`. It also stops if a tag you named does not exist, so a typo in `--not-tag` cannot delete the songs you want to keep.

### Examples

Save a list of all songs and how often they were used:

```bash
python bulk_edit_songs.py --all --export songs.ods
```

Save the `.sng` files of all songs in "Hymns" in the folder "lyrics":

```bash
python bulk_edit_songs.py --category Hymns --export-files lyrics --file-type sng
```

Tag all songs in "Hymns" that are not tagged "Modern":

```bash
python bulk_edit_songs.py --category Hymns --not-tag Modern --add-tag Classic
```

Move all songs tagged "English" to the category "English", but only show what would happen:

```bash
python bulk_edit_songs.py --tag English --move-to English --dry-run
```

Replace the tag "Xmas" with "Christmas songs" (names with spaces need quotes):

```bash
python bulk_edit_songs.py --tag Xmas --add-tag "Christmas songs" --remove-tag Xmas
```

Delete all songs in "Archive", except those tagged "Keep":

```bash
python bulk_edit_songs.py --category Archive --not-tag Keep --delete
```

### If a song fails

The script reports the song as `FAILED` with the reason and goes on with the next one. If several changes were planned for that song, some of them may already be made, so check it in ChurchTools.

## Your login token

The token gives access to everything your account may do, so treat it like a password.

- The script asks for it on every run and keeps it in memory only until it ends. It is never saved to a file or shown.
- It is only sent to `<name>.church.tools`, always encrypted (https). Before the script asks for the token, it checks that there is a ChurchTools at this address and shows the name of the church. A ChurchTools at any other domain is not supported.
- There is no option to pass it on the command line, because the terminal would save it in its history.

## License

Copyright (c) 2026 qualitaetsdefensive. Licensed under the [EUPL, version 1.2](LICENSE).

The [German text](https://interoperable-europe.ec.europa.eu/sites/default/files/custom-page/attachment/eupl_v1.2_de.pdf) is equally valid. In short: if you pass on a changed version, you must share its source code under the same terms.

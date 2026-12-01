# TakeoutReader

![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue?style=flat-square)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square)

**Convert your Gmail Takeout exports into a searchable, offline HTML archive.**

This is a fork of [Dr. Diabels Bafian's TakeoutReader](https://github.com/DrDiabelsBafian/TakeoutReader). It keeps the local archive workflow and adds richer email and chat views, smaller output files, and faster attachment extraction.

## What's different in this fork

- **HTML email bodies.** View tables, colors, and links in a separate HTML page. The archive uses plain text for search. Email scripts and automatic loading of remote images are blocked.
- **Chat view.** Conversations open with their messages expanded. You can collapse or reopen all messages at once. Plain-text chat links are clickable, and HTML entities and line breaks display as intended. Older HTML chat messages use compact, scrollable frames.
- **Archive navigation.** Jump to a page by number, go straight to the first or last page, or choose 50, 100, 200, or 500 messages per page. The archive opens with a white background and has a dark mode toggle.
- **Encoding and merging.** The archive stores non-ASCII text directly in UTF-8. The parser can recover UTF-8 bodies when the declared charset fails, and merged labels stay attached to the correct message when several sources contain it.
- **Attachments and progress.** Identical attachments share one stored file. Attachment filenames start with the archive number of the first message from which TR extracted that file. For MBOX inputs, extraction uses saved file offsets to read just the messages with attachments. Progress is reported in 5% steps.

The archive also includes sender and label filters, automatic categories, a command palette (Ctrl+K), keyboard navigation, and export of selected messages to a standalone HTML file.

## Get started

The [upstream Windows installer](https://github.com/DrDiabelsBafian/TakeoutReader/releases/latest) installs the original project. Run this fork from source to use the features above.

1. Export **Mail** from [Google Takeout](https://takeout.google.com/).
2. Clone this fork. The command line works with Python 3.10 or later and uses the standard library.

```powershell
git clone https://github.com/anemochore/TakeoutReader.git
cd TakeoutReader
python -m takeoutreader 'C:\backup\mail.mbox'
```

The CLI also accepts ZIP archives and folders containing EML files. Pass several paths to merge them into one archive. Add `--no-open` to skip opening the output automatically.

For an MBOX input, the output is saved in `Gmail_Archive` beside the first input file. Open `INDEX_GMAIL.html` or the archive's `index.html` in your browser. Keep the archive files and folders together when moving it.

To run the Windows GUI, install its dependencies first.

```powershell
python -m pip install -e .
python takeoutreader_gui.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for packaging and build instructions.

## Measured results

| Change | Before | After | Difference |
|---|---:|---:|---:|
| UTF-8 storage for `mails.js` and `bodies.js` | 672.9 MB | 457.8 MB | 215.1 MB smaller (32%) |
| Conversion after switching attachment extraction to saved MBOX offsets | 61 min 16 s | 40 min 16 s | 21 min faster (34%) |

The JS size comparison used the same archive data before and after conversion to UTF-8. The timing comparison used the same 24.4 GB MBOX, with 199,219 messages in both outputs. The timing compares two versions of this fork. Actual performance depends on the archive and hardware.

## Optional HTML size optimization

The [HTML optimizer](tools/optimize_email_html.py) removes unused classes from bodies without stylesheets and replaces repeated inline styles with short shared CSS rules when the existing CSS is simple enough. It skips files with complex CSS. Regular archive generation creates the HTML without running the optimizer.

In a dry run on one archive, the tool found that it could reduce **66,666 of 85,131 HTML files**, saving **117.9 MB** in the HTML folder. Savings vary by archive. This estimate covers the HTML bodies and excludes attachments and JS files.

Preview the savings from the project directory.

```powershell
python .\tools\optimize_email_html.py 'C:\backup\Gmail_Archive\html'
```

Add `--apply` to replace the files that can be reduced.

```powershell
python .\tools\optimize_email_html.py 'C:\backup\Gmail_Archive\html' --apply
```

Changed files are backed up in a new `html-backup-*` folder next to `html/`. While you keep the backup, it also takes up disk space. You can specify a new backup directory with `--backup-dir`.

## Text limits

Plain-text bodies are capped at 50,000 characters per message, including the text used for search and HTML export. Subjects and the To/Cc fields are capped at 200 characters each. When a separate HTML body is available, its display is independent of the plain-text body limit.

## Privacy

Conversion runs on your machine, and the archive can be browsed offline. Opening a web link intentionally takes you to that site in your browser.

## Project structure

- `takeoutreader/__main__.py` — CLI entry point.
- `takeoutreader/core/` — input detection, MIME parsing, attachment extraction, HTML generation, and archive validation.
- `takeoutreader/gui/` and `takeoutreader_gui.py` — Windows GUI.
- `tools/optimize_email_html.py` — optional post-processing for saved HTML bodies.

## License

[MIT](LICENSE.txt). Original project by [Dr. Diabels Bafian](https://github.com/DrDiabelsBafian).

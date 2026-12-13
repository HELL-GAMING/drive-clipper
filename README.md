

https://github.com/user-attachments/assets/d5e59dcc-7e5d-4af6-b005-54e9114592a5

# Drive Clipper

Cut just a segment out of a huge shared Google Drive video **without downloading the whole file**.
Paste the link, set a start and end time, and Drive Clipper fetches only the part you need and saves
it as a video file.

> Not affiliated with, endorsed by or sponsored by Google. "Google Drive" is a trademark of Google LLC.

## Features
- Queue several cuts from one video, rename them, pause and resume
- Fast parallel downloads, with a resume cache that survives closing the app
- Water-fill progress per cut, live speed chart, size estimates
- Dark and light themes, pin mode, and a mini orb that shows progress while minimized


## How to use

<p>
<img src="docs/step1.svg" width="49%"> <img src="docs/step2.svg" width="49%">
<img src="docs/step3.svg" width="49%"> <img src="docs/step4.svg" width="49%">
</p>

## Use it
1. Download `Drive-Clipper-win64.zip` from the **Releases** page and extract it anywhere.
2. Run `Drive Clipper.exe`.
3. Press **Sign in** once (opens your Chromium browser: Chrome, Edge, Opera...) so Drive treats the
   download as you. Large files often fail without it ("Quota exceeded").
4. Paste the Drive link, set start and end, **Add cut**, then **Download all**.

Windows may show a SmartScreen warning because the app is not code-signed: choose
**More info, then Run anyway**.

Your settings, sign-in and cache are stored in `%APPDATA%\Drive Clipper`. Put an empty file named
`portable.txt` next to the exe to keep everything in the app folder instead.

## Run from source
```
pip install -r requirements.txt
python drive_clip.py
```
Put `ffmpeg.exe` next to the script (or install ffmpeg and add it to PATH).

## Build the exe
Run `build.bat` (Windows, Python 3.9+). It builds the app, downloads ffmpeg and makes the zip.

## Privacy
Sign-in cookies stay on your computer in the folder above. Never share that folder or your
`cookies` files. Use **Clear** in the app to delete them.

## Licences
- Code: MIT (see `LICENSE`)
- Font: Kumbh Sans, SIL Open Font License 1.1 (`assets/fonts/OFL-KumbhSans.txt`)
- ffmpeg is downloaded separately and is under its own licence (https://ffmpeg.org/legal.html)

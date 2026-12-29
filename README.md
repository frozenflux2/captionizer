# Captionizer

Live captions for whatever your PC is playing. Everything runs locally on Windows; audio never leaves the machine.

## Use

Double-click `Captionizer.bat`. The caption window appears near the bottom of the screen, and an icon appears in the system tray.

- Click the copy button (two squares) to copy every caption from this session.
- Drag over the captions to select text. Double-click the text, or click the window and press Ctrl+A, to select everything. Copy with Ctrl+C or the right-click menu. New captions keep appearing while you select. If the selection includes the newest word, it grows as more words arrive. Shift + Left or Right adjusts it by a word, and Shift + Up or Down by a line. The highlight stays until you click the text or press Esc.
- Scroll with the mouse wheel, the scrollbar, or Page Up, Page Down, Home and End to see earlier captions from this session. The view stays where you scrolled; the blue arrow or End returns to the newest caption.
- Use the buttons at the top right to make the text smaller or larger, and the pin to keep the window on top of others. The pin is blue while on. When it is off, the window gets a taskbar button.
- Drag the strip at the top, or any empty space around the text, to move the window without losing the selection. Drag the bottom-right corner to resize it.
- Right-click the window or the tray icon for pause, language, text size, saving and quitting.
- Click the ✕ or press Alt+F4 to close the app. It offers to save the transcript first.
- Left-click the tray icon to hide or show the captions.
- White text is final. Grey text may still change.
- Transcripts save as plain text or SRT subtitles. Nothing is saved unless you ask.

If you know the language being spoken, choose it in the menu. Short phrases are easy to misdetect.

The speech model (1.6 GB) is downloaded automatically if it is missing when the app starts. An interrupted download continues where it stopped. After that, no internet connection is needed for captions.

The packaged app checks GitHub for a newer release when it starts. It downloads only the files that changed, verifies them, and installs them when you close the app. To install sooner, right-click and choose "Restart to update". To stop the automatic check, turn off "Update automatically" in the same menu. Updating needs an app folder that you can write to, so not Program Files.

## Set up on another PC

Install [Chocolatey](https://chocolatey.org/install), then run `powershell -ExecutionPolicy Bypass -File setup.ps1`. It installs Python 3.12 and the Visual C++ runtime with Chocolatey, then the libraries and the speech model (about 3 GB of downloads). An NVIDIA GPU is strongly recommended; without one the app falls back to the CPU, which may not keep up.

## Build the standalone app

Run `powershell -ExecutionPolicy Bypass -File build.ps1`. It creates `dist\Captionizer`, a self-contained folder with Python, the GPU libraries and the speech model inside. Copy the whole folder anywhere and start `Captionizer.exe`; nothing needs installing. To make a smaller copy, leave out its `models` folder; the app then downloads the model on first start, into its own folder or, if that is read-only, into `%LOCALAPPDATA%\Captionizer`. `Captionizer.exe` does not work without the files beside it.

- The packaged app keeps its settings in `%LOCALAPPDATA%\Captionizer`.
- The app is not code-signed, so Windows SmartScreen may warn when it is opened on another PC.

## Publish a release

1. Raise `__version__` in `captionizer/__init__.py`.
2. Run `build.ps1`, then `.venv\Scripts\python.exe tools\make_release.py`.
3. Create a GitHub release tagged `v` plus the version, with the zip and `update.json` from `dist` attached. Attach both before publishing it. Installed apps look for `update.json` in the latest release.

## How it works

| File | Role |
| --- | --- |
| `captionizer/audio.py` | Records the default speakers through WASAPI loopback and follows device changes |
| `captionizer/engine.py` | Finds speech, runs Whisper repeatedly on the current utterance, and commits words once two passes agree |
| `captionizer/transcript.py` | Stores finished captions and exports TXT and SRT |
| `captionizer/overlay.py` | Draws the caption window |
| `captionizer/app.py` | Connects the parts and provides the tray menu |
| `captionizer/model_files.py` | Finds the speech model, or downloads and verifies it |
| `captionizer/updater.py` | Finds, downloads and installs new releases of the packaged app |
| `captionizer/paths.py` | Locates the app, GPU libraries and settings, from source or packaged |

`tools/simulate_live.py` replays a WAV through the engine at live pace and reports delay and word error rate. Use it after changing the timing constants at the top of `engine.py`.

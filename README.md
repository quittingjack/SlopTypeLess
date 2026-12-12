<div align="center">

# SlopTypeLess

**A scrappy, practical, zero-bloat Windows background voice dictation tool powered by Google Gemini API**

**English** | [繁體中文](README.zh-TW.md)

</div>

---

SlopTypeLess is a lightweight, no-frills Windows tray dictation app that connects directly to the **Google Gemini API** (default: `gemini-transcribe-1`). Press a hotkey to speak, press again to stop, and SlopTypeLess automatically pastes polished text straight into your active text input — or pops up an always-on-top preview box when no text field is focused.

## Features

* **Toggle or Push-to-Talk Global Hotkey**:
  * Defaults to **Right `Alt` (`Right Alt`)** in **Toggle mode** (press once to start, press again to stop). Uses a low-level Windows `WH_KEYBOARD_LL` hook to swallow both press and release events so it **never activates window menu bars** or steals focus from your active input box, while automatically filtering OS key repeats and accidental taps shorter than `0.4s`.
  * Prefer hold-to-speak? Switch `trigger_mode` to `"hold"` in the dashboard or `config.json`.
* **Non-Focus-Stealing Floating Capsule Overlay**:
  * Displays a minimal monochrome capsule above the Windows taskbar (`bottom` by default, configurable to `top`) with a live 10-bar audio waveform, a cancel (`×`) button, and a confirm (`✓`) button.
  * Styled with `WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW` so showing or clicking the capsule never steals keyboard focus.
* **Smart Output Routing (Scenario A / Scenario B)**:
  * **Scenario A (Editable text field)**: Detects inputs across browsers, VS Code, terminals, Word, Discord, Slack, LINE, etc. via Windows UI Automation, Win32 caret signals, and delayed-rendering clipboard probing. Pastes the result directly, **restores your previous clipboard losslessly** (text, images, files), and excludes temporary pastes from Windows `Win+V` Clipboard History and Cloud Clipboard.
  * **Scenario B (Desktop, read-only web page, or games)**: Opens an always-on-top editable popup — hit `Enter` (or click **Copy**) to copy and close (`Shift+Enter` for newline), or `Esc` to dismiss without touching your clipboard.
* **Smart Transcription & Multilingual Support**:
  * Uses `gemini-transcribe-1` Smart Mode (`mode: "smart"`) by default to remove filler words, handle self-corrections, add natural punctuation, and preserve technical terms/acronyms via Custom Vocabulary.
  * Supports custom `language_codes` (default `["zh-TW", "en-US"]`) and switching to general multimodal Gemini models (`gemini-2.5-flash`, `gemini-3.5-flash`, etc.) with a customizable polishing system prompt.
* **Local Dark-Mode Dashboard & System Tray**:
  * Manage hotkeys, trigger mode, microphone selection with a **live volume level meter**, API key & model with a **one-click API connection test**, local usage stats (`%APPDATA%\SlopTypeLess\history.json`), recent dictation history, and custom vocabulary dictionary.
  * Closing the window minimizes it to the Windows system tray (blue = idle, red = recording, amber = transcribing, dark red = error) with subtle synthesized audio chimes and optional Windows startup (`--minimized`).

---

## Quick Start (Run from Source)

### 1. Requirements
* Windows 10 / 11 (64-bit)
* Python 3.10+ (Python 3.13 recommended)

### 2. Install Dependencies
```cmd
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Configure Your Gemini API Key (Choose One)

#### Option A: Environment Variable (Recommended)
Set `GEMINI_API_KEY` in PowerShell (or Windows Environment Variables):
```powershell
setx GEMINI_API_KEY "YOUR_GEMINI_API_KEY"
```
> Restart your terminal or relaunch the app after setting the environment variable.

#### Option B: `config.json` (or Dashboard UI)
1. Launch the app and enter your key in the Dashboard, or right-click the tray icon -> **Open config (`config.json`)**.
2. Set `"gemini_api_key"` and save.
3. Right-click the tray icon -> **Reload config** to apply immediately without restarting.

> **Config path priority**: `SLOPTYPELESS_CONFIG` env var -> portable `config.json` next to the executable / project root (if present) -> `%APPDATA%\SlopTypeLess\config.json`.

### 4. Launch
* **Windowless background launch (recommended)**: Double-click `run.pyw`, or run:
  ```cmd
  .venv\Scripts\pythonw.exe run.pyw
  ```
* **Debug mode (with console logging)**:
  ```cmd
  .venv\Scripts\python.exe run.py --debug
  ```

---

## Build Standalone Windows Executable (`.exe`)

PyInstaller build scripts are included to produce a single windowless executable at `dist\SlopTypeLess.exe`:

* **Option 1 (Batch)**:
  ```cmd
  build.bat
  ```
* **Option 2 (PowerShell)**:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\build.ps1
  ```

Run `dist\SlopTypeLess.exe` to keep SlopTypeLess running in the tray. Enable **Launch at startup** from the dashboard or tray menu if desired.

---

## Configuration (`config.json`)

See [config.example.json](config.example.json) for a full template:

| Key | Default | Description |
| :--- | :--- | :--- |
| `gemini_api_key` | `""` | Gemini API key (falls back to `GEMINI_API_KEY` / `GOOGLE_API_KEY` env vars when empty) |
| `model` | `"gemini-transcribe-1"` | Gemini model ID (e.g., `"gemini-3.5-transcribe"`, `"gemini-2.5-flash"`, `"gemini-3.5-flash"`) |
| `api_mode` | `"auto"` | `"auto"` (uses Interactions API for `transcribe` models, `generateContent` for others), `"interactions"`, or `"generate_content"` |
| `hotkey` | `"right_alt"` | Trigger key name or hex Windows Virtual-Key code (see below) |
| `trigger_mode` | `"toggle"` | `"toggle"` (press to start/stop) or `"hold"` (push-to-talk) |
| `min_hold_seconds` | `0.4` | Minimum recording duration in seconds; shorter taps are discarded |
| `max_record_seconds` | `180.0` | Maximum single recording duration in seconds |
| `language_codes` | `["zh-TW", "en-US"]` | BCP-47 language hints |
| `custom_vocabulary` | `[]` | Custom proper nouns / jargon list to bias transcription accuracy |
| `show_status_hud` | `true` | Show the floating recording/transcribing capsule overlay |
| `overlay_position` | `"bottom"` | Capsule position: `"bottom"` (above taskbar) or `"top"` (top center) |
| `sound_feedback` | `true` | Play subtle synthesized chimes on start/stop/error |
| `paste_restore_delay_ms` | `200` | Delay (ms) before restoring the user's prior clipboard after pasting |
| `force_popup_window` | `false` | Always open the floating preview popup instead of auto-pasting (force Scenario B) |

### Common `hotkey` Values
* Modifiers: `right_alt` (default), `left_alt`, `right_ctrl`, `left_ctrl`, `right_shift`, `left_shift`
* Function / Special keys: `f1`–`f24`, `caps_lock`, `scroll_lock`, `pause`, `insert`, `apps`, `tilde`
* Custom Virtual-Key code: Any hex Windows VK code (e.g., `"0xA5"`)

After editing `config.json`, right-click the tray icon -> **Reload config** to apply changes live.

---

## Running Tests

```cmd
.venv\Scripts\python.exe -m pytest -v
```

---

## Privacy & Security

* **Local-only, zero telemetry**: Audio is sent only when you record and finish speaking, strictly over HTTPS (`x-goog-api-key` header with system TLS certificate verification) to Google's official Gemini API (`generativelanguage.googleapis.com`), with `"store": false` on Interactions API requests.
* **No audio written to disk**: Microphone capture and WAV encoding happen entirely in memory.
* **Single-hotkey hook only**: The Windows `WH_KEYBOARD_LL` hook checks only your configured trigger key (`vkCode`) and never logs or captures any other keystrokes.
* **Clipboard protection**: Auto-pasted text is flagged to stay out of Windows `Win+V` Clipboard History and Cloud Clipboard, and your original clipboard is restored immediately afterward.
* **Local data & API key hygiene**:
  * `config.json`, `history.json` (up to 200 recent entries), and `sloptypeless.log` are stored locally under `%APPDATA%\SlopTypeLess\` (logs never record your API key value).
  * Prefer using the `GEMINI_API_KEY` environment variable. If you store your key in `config.json` (especially in portable mode), never commit or share that file.
  * You can clear local transcription history at any time from the Dashboard's **History** tab.

---

## License

Released under the [MIT License](LICENSE).
